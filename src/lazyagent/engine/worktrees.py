"""Worktree service: the worktree list, git status, diff and PR caches.

The service owns what lazyagent knows about the repo's worktrees and the
pollers that keep it fresh. Clients declare an *interest set* (the worktrees
they show) with :meth:`WorktreeService.set_interest`; the git status and PR
pollers only ever touch the union of those sets, so a worktree nobody looks
at costs nothing between full rescans.

The list itself needs no client: :meth:`WorktreeService.watch` reads git's
own files every couple of seconds (worktree_watch.py) and lists the
worktrees again only when something changed there, and
:meth:`WorktreeService.recheck` reads one worktree's as an agent's turn
ends. A worktree that switched branch loses what was cached for the old one
(its PR info, its diff) and is read again at once.

Changes are pushed to subscribers as :class:`WorktreeEvent`, named after the
protocol events they become:

- ``worktrees.changed``: ``data`` is the new ``list[WorktreeInfo]``. Every
  rescan emits it, since a rescan is an explicit request for the list; the
  watch only when the list differs, and for heads that moved on the same
  branch at most every :data:`~.worktree_watch.HEADS_EVERY` seconds.
- ``git_status.updated``: ``data`` maps path to :class:`GitStatus`, only for
  the worktrees whose status actually changed.
- ``pr_info.updated``: ``data`` is ``{"path": str, "pr_info": PrInfo | None}``,
  only when a worktree's PR info changed (or was fetched for the first time).

A PR round that ``gh`` cannot answer (offline, logged out) changes nothing:
the last PR info stays, and :attr:`WorktreeService.github` spaces the next
attempts out (engine/github_health.py).

All git/gh subprocesses run in ``asyncio.to_thread``; the caches and the
subscriber calls stay on the loop that drives the service.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import time
from collections.abc import Callable, Collection, Coroutine, Iterable
from dataclasses import dataclass, replace
from functools import partial
from typing import Any

from lazyagent import diagnostics as diag
from lazyagent import git_files
from lazyagent.engine.base_merges import BaseMerges
from lazyagent.engine.github_health import GithubHealth
from lazyagent.engine.worktree_watch import (
    HEADS_EVERY,
    RETRY_FIRST,
    RETRY_MAX,
    WATCH_INTERVAL,
    Look,
    WorktreeWatch,
)
from lazyagent.models import GitStatus, PrInfo, WorktreeInfo
from lazyagent.worktree_manager import (
    GhCallError,
    GithubRepo,
    WorktreeManager,
    WorktreeManagerError,
    find_repo_root,
)

log = logging.getLogger(__name__)

WORKTREES_CHANGED = "worktrees.changed"
GIT_STATUS_UPDATED = "git_status.updated"
PR_INFO_UPDATED = "pr_info.updated"

# Only the worktrees in the interest set are polled, and only once a minute:
# `git status` walks the whole working tree, so sweeping every worktree on a
# timer costs seconds on a repo with many of them. The other worktrees
# refresh on the full rescan (`r`, create, remove, MCP), and a client can ask
# for one on demand (Alt+G in the TUI).
GIT_STATUS_INTERVAL = 60.0
PR_INFO_INTERVAL = 60.0

# GitHub answers mergeable UNKNOWN for a while after a push (it computes
# the merge in the background): the last known value stands for this long,
# so a row does not flip between "not mergeable" and "CI green".
MERGEABLE_KEEP = 600.0

# How long a diff waits for a PR lookup already running before it falls
# back to the default base.
_PR_WAIT = 15.0

# Concurrency gauge for PR fetches (diagnostics only).
_PR_STATUS_GAUGE = diag.Gauge()

_UNRESOLVED = object()

ManagerFactory = Callable[[str], WorktreeManager]


@dataclass(frozen=True)
class WorktreeEvent:
    """One change notification; see the module docstring for ``data``."""

    event: str
    data: Any


Subscriber = Callable[[WorktreeEvent], None]


class WorktreeService:
    """Worktree list, git status, diff and PR caches with interest-scoped pollers."""

    def __init__(
        self,
        manager_factory: ManagerFactory = WorktreeManager,
        *,
        find_root: Callable[[], Any] = find_repo_root,
        git_status_interval: float = GIT_STATUS_INTERVAL,
        pr_info_interval: float = PR_INFO_INTERVAL,
    ) -> None:
        self._manager = manager_factory
        self._find_root = find_root
        self._git_status_interval = git_status_interval
        self._pr_info_interval = pr_info_interval
        self.watch_interval = WATCH_INTERVAL

        self.repo_root: str = ""
        self.worktrees: list[WorktreeInfo] = []
        self.git_statuses: dict[str, GitStatus] = {}
        self._pr_infos: dict[str, PrInfo | None] = {}
        # path → (PR number, last known mergeable, when it was read).
        self._mergeable: dict[str, tuple[int, str, float]] = {}
        self.clock: Callable[[], float] = time.time
        # path → (PR number, ready_at, the head first seen after it): see
        # _ready_head.
        self._ready_heads: dict[str, tuple[int, str, str]] = {}
        # Taken in the poll's thread too (_after_ready).
        self._ready_lock = threading.Lock()
        # Clean merges of the base, left out of pr.commits_after_ready.
        self.base_merges = BaseMerges()
        # Whether a rule reads the review facts (pr.labels …): the batch then
        # makes its second query. The engine sets it.
        self.wants_review: Callable[[], bool] = lambda: False
        self._diffs: dict[str, str] = {}

        self._interests: dict[str, frozenset[str]] = {}
        # Interest in PR info only (no git status polling): the engine's own.
        self._pr_interests: dict[str, frozenset[str]] = {}
        self._subscribers: list[Subscriber] = []
        self._pollers: list[asyncio.Task] = []
        self._ticks: set[asyncio.Task] = set()
        self._pr_in_flight: set[str] = set()
        # Set when the fetch a path is in flight with ends.
        self._pr_done: dict[str, asyncio.Event] = {}
        # Whether GitHub answers (shared with the Actions and review
        # requests polls): a failed round keeps the last PR data.
        self.github = GithubHealth(clock=lambda: self.clock())
        self._github_repo: Any = _UNRESOLVED
        # Switched worktrees whose new branch's PR was not read yet.
        self._pr_unread: set[str] = set()

        self._watch = WorktreeWatch()
        # The look the list stands for; None: none yet.
        self._settled: Look | None = None
        # Worktrees the last look found detached while the list has their
        # branch: believed the second time.
        self._detached: set[str] = set()
        self._watching = self._watch_again = self._heads_now = False
        self._heads_after = 0.0
        self._retry_at = self._retry_wait = 0.0
        # Counts the lists taken, so an older answer never replaces one.
        self._listed = 0

    # --- Subscriptions ---

    def subscribe(self, callback: Subscriber) -> Callable[[], None]:
        """Call ``callback`` with every :class:`WorktreeEvent`; returns an
        unsubscribe function."""
        self._subscribers.append(callback)

        def unsubscribe() -> None:
            if callback in self._subscribers:
                self._subscribers.remove(callback)

        return unsubscribe

    def _emit(self, event: str, data: Any) -> None:
        notice = WorktreeEvent(event, data)
        for callback in list(self._subscribers):
            try:
                callback(notice)
            except Exception:
                log.exception("worktree subscriber failed on %s", event)

    # --- Interest ---

    def set_interest(self, paths: Iterable[str], client: str = "default") -> None:
        """Replace ``client``'s interest set. Pollers read it on their next tick."""
        interest = frozenset(paths)
        if interest:
            self._interests[client] = interest
        else:
            self._interests.pop(client, None)

    def set_pr_interest(self, paths: Iterable[str], client: str) -> None:
        """Replace ``client``'s PR-only interest set: the PR poller covers
        it, the git status poller does not."""
        interest = frozenset(paths)
        if interest:
            self._pr_interests[client] = interest
        else:
            self._pr_interests.pop(client, None)

    @property
    def interest(self) -> frozenset[str]:
        """Union of every client's interest set."""
        return frozenset().union(*self._interests.values())

    @property
    def pr_interest(self) -> frozenset[str]:
        """What the PR poller covers: :attr:`interest` and the PR-only sets."""
        return self.interest.union(*self._pr_interests.values())

    # --- Worktree list ---

    def rescan(self, repo_path: str | None = None) -> list[WorktreeInfo]:
        """Re-list the worktrees and emit ``worktrees.changed``.

        Runs ``git worktree list`` inline: callers rely on the new list being
        in place when this returns (a create selects the new worktree right
        away). Caches of worktrees that are gone are dropped. Raises
        :class:`WorktreeManagerError` and leaves the list as it was if the
        repo cannot be listed.
        """
        if repo_path:
            root = self._manager(repo_path).repo_path
        else:
            root = self._find_root()
        self.repo_root = str(root)
        worktrees = self._manager(self.repo_root).list()
        # The GitHub repo is looked up again after a rescan, so a failed
        # lookup (offline at startup) does not disable batching for good.
        self._github_repo = _UNRESOLVED
        self._take(worktrees)
        return self.worktrees

    def _take(self, worktrees: Iterable[WorktreeInfo]) -> None:
        """``worktrees`` is the list now: drop what was cached for the
        worktrees that are gone and for the branches switched away from,
        emit ``worktrees.changed``, and read the new branches."""
        before = {wt.path: wt for wt in self.worktrees}
        self.worktrees = list(worktrees)
        self._listed += 1
        self._prune()
        switched = [wt.path for wt in self.worktrees
                    if wt.path in before and before[wt.path].branch != wt.branch]
        shown = []
        for path in switched:
            if self._pr_infos.pop(path, None) is not None:
                shown.append(path)
            self._diffs.pop(path, None)
            self._mergeable.pop(path, None)
            with self._ready_lock:
                self._ready_heads.pop(path, None)
        if self._pollers:
            self._pr_unread.update(switched)
        self._emit(WORKTREES_CHANGED, list(self.worktrees))
        for path in shown:
            self._emit(PR_INFO_UPDATED, {"path": path, "pr_info": None})
        if self._pollers:
            added = [wt.path for wt in self.worktrees if wt.path not in before]
            if switched or added:
                self._spawn(self.refresh_git_status([*switched, *added]))
            if switched:
                self._spawn(self.refresh_pr_info(switched))

    # --- Watching git's files ---

    async def watch(self, *, heads: bool = False) -> None:
        """Look at the worktrees (worktree_watch.py) and list them again if
        something changed. ``heads``: report heads that moved now, whenever
        the last ones were. One at a time; a call during another makes it
        look once more."""
        self._heads_now |= heads
        self._watch_again = True
        if self._watching:
            return
        self._watching = True
        try:
            while self._watch_again:
                self._watch_again = False
                await self._watch_once()
        finally:
            self._watching = False

    async def _watch_once(self) -> None:
        root = self.repo_root
        if not root:
            return
        look = await asyncio.to_thread(self._watch.look, root)
        heads, self._heads_now = self._heads_now, False
        if look is None or root != self.repo_root:
            return
        now = time.monotonic()
        branches = {wt.path: wt.branch for wt in self.worktrees}
        detached = {p.path for p in look.places.values()
                    if isinstance(p.head, git_files.Head) and p.head.branch is None
                    and branches.get(p.path)}
        busy = {p.path for p in look.places.values()
                if p.path in detached and p.head.busy}
        # Between two commands of a script, or a rebase starting: not yet.
        unsure = detached - self._detached | busy
        self._detached = detached
        settled = self._settled
        if settled is None:
            moved = True
        else:
            def sure(places: dict[str, Any]) -> dict[str, Any]:
                return {k: p for k, p in places.items() if p.path not in unsure}

            moved = sure(look.places) != sure(settled.places)
        logged = settled is not None and look.logs != settled.logs
        if not moved and not (logged and (heads or now >= self._heads_after)):
            return
        if now < self._retry_at:
            self._heads_now |= heads
            return
        listed = self._listed
        try:
            worktrees = await asyncio.to_thread(self._manager(root).list)
            if not worktrees:
                raise WorktreeManagerError("git listed no worktree")
        except (WorktreeManagerError, OSError) as e:
            # The list stays; again on a later look.
            self._retry_wait = min(max(self._retry_wait * 2, RETRY_FIRST), RETRY_MAX)
            self._retry_at = now + self._retry_wait
            self._heads_now |= heads
            log.log(logging.WARNING if self._retry_wait == RETRY_FIRST else logging.DEBUG,
                    "could not list the worktrees: %s", e)
            return
        self._retry_at = self._retry_wait = 0.0
        if root != self.repo_root or listed != self._listed:
            # Listed by someone else meanwhile: theirs may be newer.
            self._heads_now |= heads
            self._watch_again = True
            return
        if not moved:
            self._heads_after = now + HEADS_EVERY
        self._settled = look if not unsure else Look(
            {k: p for k, p in look.places.items() if p.path not in unsure}, look.logs)
        worktrees = self._steady(worktrees, unsure)
        if worktrees != self.worktrees:
            self._take(worktrees)

    def _steady(self, worktrees: list[WorktreeInfo], unsure: set[str]) -> list[WorktreeInfo]:
        """``worktrees`` without what is only halfway: one git is still
        adding is not there yet, one whose HEAD cannot be read now or is
        detached for a moment (``unsure``) stays as it was."""
        before = {wt.path: wt for wt in self.worktrees}
        out = []
        for wt in worktrees:
            unread = not wt.is_bare and not wt.branch and not wt.head.strip("0")
            if unread or (not wt.branch and wt.path in unsure):
                if wt.path not in before:
                    continue
                wt = before[wt.path]
            out.append(wt)
        return out

    def recheck(self, path: str) -> None:
        """Read ``path``'s branch now, inline (a couple of small files), and
        take it if it changed: for what is about to be derived from it (an
        agent's turn ended). Heads that moved follow in the background."""
        wt = self.worktree(path)
        if wt is None or wt.is_bare:
            return
        gitdir = git_files.git_dir(path)
        head = git_files.read_head(gitdir) if gitdir is not None else None
        if gitdir is None or head is None or head.busy:
            pass
        elif head.branch != wt.branch or (head.branch is None and head.sha != wt.head):
            sha = head.sha or git_files.branch_sha(gitdir, head.branch or "") or wt.head
            now = replace(wt, branch=head.branch, head=sha)
            self._take([now if w.path == path else w for w in self.worktrees])
        if self._pollers:
            self._spawn(self.watch(heads=True))

    def worktree(self, path: str) -> WorktreeInfo | None:
        for wt in self.worktrees:
            if wt.path == path:
                return wt
        return None

    def _known(self, paths: Collection[str]) -> list[WorktreeInfo]:
        return [wt for wt in self.worktrees if wt.path in paths]

    def _prune(self) -> None:
        live = {wt.path for wt in self.worktrees}
        with self._ready_lock:
            self._pr_unread &= live
            for cache in (self.git_statuses, self._pr_infos, self._diffs, self._ready_heads):
                for path in [p for p in cache if p not in live]:
                    del cache[path]

    # --- Git status ---

    async def refresh_git_status(self, paths: Collection[str] | None = None) -> None:
        """Fetch git status for ``paths``, or for every worktree when ``None``.

        ``git status`` walks the whole working tree; on a repo with a couple
        of dozen worktrees the full sweep takes seconds, which is why only
        the rescan paths ask for it.
        """
        repo_root = self.repo_root
        if not repo_root:
            return
        asked = {wt.path: wt.branch for wt in self.worktrees}
        if paths is None:
            worktrees = list(self.worktrees)
            if not worktrees:
                return
            with diag.timed(log, "worker.git_status_all", worktrees=len(worktrees)):
                try:
                    statuses = await asyncio.to_thread(
                        lambda: self._manager(repo_root).get_all_git_statuses(worktrees)
                    )
                except WorktreeManagerError:
                    return
        else:
            statuses = {}
            for wt in self._known(paths):
                if wt.is_bare:
                    continue
                with diag.timed(log, "worker.git_status_selected", worktree=wt.path):
                    try:
                        statuses[wt.path] = await asyncio.to_thread(
                            self._fetch_git_status, repo_root, wt.path
                        )
                    except WorktreeManagerError:
                        continue
        # Not the old branch's, in a worktree that switched meanwhile.
        self._store_git_statuses({
            wt.path: statuses[wt.path] for wt in self.worktrees
            if wt.path in statuses and asked.get(wt.path, wt.branch) == wt.branch
        })

    def _fetch_git_status(self, repo_root: str, path: str) -> GitStatus:
        manager = self._manager(repo_root)
        status = manager.get_git_status(path)
        status.last_commit_subject = manager.get_last_commit_subject(path)
        return status

    def _store_git_statuses(self, statuses: dict[str, GitStatus]) -> None:
        """Merge into the cache (a partial refresh must not drop the others)
        and emit what changed."""
        live = {wt.path for wt in self.worktrees}
        changed = {
            path: status for path, status in statuses.items()
            if path in live and self.git_statuses.get(path) != status
        }
        if not changed:
            return
        self.git_statuses.update(changed)
        self._emit(GIT_STATUS_UPDATED, changed)

    # --- Diff ---

    async def get_diff(
        self, path: str, *, base: str | None = None, max_bytes: int | None = None
    ) -> str:
        """Fetch a worktree's diff (capped, see ``WorktreeManager.get_diff``).
        Only the default one (no ``base``, default cap) is kept as
        :meth:`diff`."""
        manager = self._manager_cls()
        with diag.timed(log, "worker.diff", worktree=path) as span:
            if base is None and max_bytes is None:
                text = await asyncio.to_thread(manager.get_diff, path)
            else:
                text = await asyncio.to_thread(
                    partial(manager.get_diff, path, base=base, max_bytes=max_bytes)
                )
            span["bytes"] = len(text)
        if base is None and max_bytes is None and self.worktree(path) is not None:
            self._diffs[path] = text
        return text

    async def get_pr_diff(
        self,
        path: str,
        *,
        base: str | None = None,
        default_branch: str | None = None,
        max_bytes: int | None = None,
        fetch: bool = False,
    ) -> dict[str, Any]:
        """The diff the branch's pull request shows, and its uncommitted
        changes apart (``WorktreeManager.get_pr_diff``), as ``get_diff``
        returns it with ``pr``.

        Without ``base`` it is resolved: the open PR's base branch (from the
        PR cache; fetched once when not cached yet), else ``default_branch``,
        else the main worktree's branch, else ``main``; each as
        ``origin/<name>`` when that exists, else the local branch (but never
        the worktree's own branch). ``base`` is used as given. ``fetch`` runs ``git fetch origin <branch>`` in the
        worktree first (refreshing the PR info too). Raises ``ValueError``
        only for a ``base`` with no merge-base.
        """
        manager = self._manager_cls()
        fetch_error: str | None = None
        info = None
        candidates: list[tuple[str, str]] = []
        if base is not None:
            ref, branch, source = base, None, "override"
            if fetch and base.startswith("origin/"):
                fetch_error = await asyncio.to_thread(manager.fetch_branch, path, base[len("origin/"):])
        else:
            info = await self.ensure_pr_info(path, refresh=fetch)
            if info is not None and info.state == "OPEN" and info.base_ref:
                candidates.append((info.base_ref, "pr"))
            main = next((wt.branch for wt in self.worktrees if wt.is_main and wt.branch), None)
            for name in (default_branch, main, "main"):
                if name and all(name != c for c, _ in candidates):
                    candidates.append((name, "default"))
            if fetch:
                fetch_error = await asyncio.to_thread(manager.fetch_branch, path, candidates[0][0])
            ref = branch = source = None
            wt = self.worktree(path)
            own = wt.branch if wt is not None else None
            for name, kind in candidates:
                found = await asyncio.to_thread(manager.resolve_base_ref, path, name)
                # The worktree's own local branch: always an empty diff.
                if found is not None and found != own:
                    ref, branch, source = found, name, kind
                    break
        base_error: str | None = None
        with diag.timed(log, "worker.pr_diff", worktree=path) as span:
            try:
                result = await asyncio.to_thread(
                    partial(manager.get_pr_diff, path, ref, max_bytes=max_bytes)
                )
            except ValueError as e:
                if source == "override":
                    raise
                base_error = str(e)
                ref = None
                result = await asyncio.to_thread(
                    partial(manager.get_pr_diff, path, None, max_bytes=max_bytes)
                )
            span["bytes"] = len(result.committed) + len(result.uncommitted)
        reply: dict[str, Any] = {
            "worktree_path": path,
            "diff": result.committed,
            "uncommitted": result.uncommitted,
            "base": None if ref is None else {
                "ref": ref,
                "branch": branch,
                "source": source,
                "merge_base": result.merge_base,
                "pr_number": info.number if source == "pr" and info is not None else None,
            },
        }
        if ref is None:
            reply["base_error"] = base_error or "No base branch found (none of: " + ", ".join(
                c for c, _ in candidates
            ) + ")"
        if fetch_error:
            reply["fetch_error"] = fetch_error
        return reply

    def diff(self, path: str) -> str | None:
        """The last diff fetched for ``path``, if any."""
        return self._diffs.get(path)

    def _manager_cls(self) -> Any:
        """Something to call ``WorktreeManager``'s static helpers on."""
        if isinstance(self._manager, type):
            return self._manager
        return self._manager(self.repo_root)

    # --- PR info ---

    def has_pr_info(self, path: str) -> bool:
        return path in self._pr_infos

    def pr_info(self, path: str) -> PrInfo | None:
        return self._pr_infos.get(path)

    def pr_known(self, path: str) -> bool:
        """Whether ``path``'s PR info (or its absence) can be read: not while
        GitHub fails and the poller never answered for it (a startup
        outage), nor right after a switch, before the new branch's answer,
        when "no info" is not "no PR". Without gh at all, absent info reads
        as no PR, as it always did."""
        return path in self._pr_infos or not (
            self.github.failures or path in self._pr_unread)

    async def ensure_pr_info(self, path: str, *, refresh: bool = False) -> PrInfo | None:
        """``path``'s PR info, fetched when not cached yet (or ``refresh``).
        A fetch already in flight is waited for, not doubled."""
        done = self._pr_done.get(path)
        if done is not None:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(done.wait(), _PR_WAIT)
        elif refresh or not self.has_pr_info(path):
            await self.refresh_pr_info([path])
        return self.pr_info(path)

    async def refresh_pr_info(self, paths: Collection[str]) -> None:
        """Fetch PR info for ``paths``, batched into as few ``gh`` calls as possible.

        A worktree whose fetch is already in flight is skipped; its answer is
        on the way.
        """
        repo_root = self.repo_root
        targets = [wt for wt in self._known(paths) if wt.path not in self._pr_in_flight]
        if not repo_root or not targets:
            return

        asked = {wt.path: wt.branch for wt in targets}
        # Claimed before the first await, so a concurrent caller sees them.
        claimed = {wt.path for wt in targets}
        self._pr_in_flight |= claimed
        done = asyncio.Event()
        for path in claimed:
            self._pr_done[path] = done
        health = self.github
        started = self.clock()
        error: GhCallError | None = None
        try:
            if health.installed_flag is None:
                health.set_installed(await asyncio.to_thread(self._manager_cls().is_gh_installed))
            if health.installed_flag is False:
                self._pr_unread -= claimed
            if not health.due(started):
                # Gh missing, or an outage's next retry has not come: the
                # last PR data stays.
                return

            fields: dict[str, Any] = {"worktrees": len(targets)}
            if len(targets) == 1:
                fields["worktree"] = targets[0].path
            with diag.timed(log, "worker.pr_status", **fields) as span:
                with _PR_STATUS_GAUGE as in_flight:
                    span["in_flight"] = in_flight
                    span["peak_in_flight"] = _PR_STATUS_GAUGE.peak
                    infos, batched, error = await asyncio.to_thread(
                        self._fetch_pr_infos, repo_root, targets, self.wants_review()
                    )
                    infos = await asyncio.to_thread(self._after_ready, repo_root, infos)
                span["batched"] = batched
                span["found"] = sum(info is not None for info in infos.values())
                if error is not None:
                    span["error"] = str(error)
        finally:
            self._pr_in_flight -= claimed
            # Waiters run at the next await, after the cache is updated below.
            done.set()
            for path in claimed:
                if self._pr_done.get(path) is done:
                    del self._pr_done[path]

        if error is None:
            health.pr_round_ok(self.clock())
        elif error.missing:
            health.set_installed(False)
            self._pr_unread -= claimed
        else:
            # What did not answer keeps its last info (and its age shows).
            health.failed(str(error), started)
        live = {wt.path: wt.branch for wt in self.worktrees}
        for path, info in infos.items():
            if path not in live or live[path] != asked[path]:
                continue
            self._pr_unread.discard(path)
            info = self._keep_mergeable(path, info)
            if path in self._pr_infos and self._pr_infos[path] == info:
                continue
            self._pr_infos[path] = info
            self._emit(PR_INFO_UPDATED, {"path": path, "pr_info": info})
        # Switched while it was in flight: the answer was the old branch's.
        switched = [p for p, branch in asked.items() if p in live and live[p] != branch]
        if switched:
            await self.refresh_pr_info(switched)

    def _keep_mergeable(self, path: str, info: PrInfo | None) -> PrInfo | None:
        """``info`` with its last known mergeable while GitHub says UNKNOWN,
        for :data:`MERGEABLE_KEEP` seconds after it was last known (same
        PR); then UNKNOWN shows."""
        if info is None:
            self._mergeable.pop(path, None)
            return info
        now = self.clock()
        if info.mergeable.upper() not in ("", "UNKNOWN"):
            self._mergeable[path] = (info.number, info.mergeable, now)
            return info
        known = self._mergeable.get(path)
        if known is None or known[0] != info.number or now - known[2] > MERGEABLE_KEEP:
            return info
        return replace(info, mergeable=known[1])

    def _after_ready(self, repo_root: str, infos: dict[str, PrInfo | None]
                     ) -> dict[str, PrInfo | None]:
        """The poll's infos with the clean base merges taken out of
        ``commits_after_ready``, then the head check. Local git only; runs
        in the poll's thread."""
        return {path: self._ready_head(path, self.base_merges.adjust(repo_root, info), repo_root)
                for path, info in infos.items()}

    def _ready_head(self, path: str, info: PrInfo | None, repo_root: str = "") -> PrInfo | None:
        """``info`` with at least one commit after ready when its head moved
        since the first poll after its ready event, unless it moved only by
        clean merges of the base. The timeline orders commits by committer
        date, so a commit made before the event and pushed after it reads as
        before it; this catches it whenever the engine saw the PR between
        the two (a restart forgets)."""
        with self._ready_lock:
            if info is None or info.commits_after_ready is None or not info.ready_at:
                self._ready_heads.pop(path, None)
                return info
            seen = self._ready_heads.get(path)
            if seen is None or seen[:2] != (info.number, info.ready_at):
                self._ready_heads[path] = (info.number, info.ready_at, info.head_sha)
                return info
        if seen[2] == info.head_sha or info.commits_after_ready != 0:
            return info
        merges = self.base_merges.moved_only_by_base_merges(
            repo_root, seen[2], info.head_sha, info.base_ref)
        if merges is None:
            return replace(info, commits_after_ready=1)
        if merges > (info.base_merges_after_ready or 0):
            return replace(info, base_merges_after_ready=merges)
        return info

    def _fetch_pr_infos(
        self, repo_root: str, targets: list[WorktreeInfo], review: bool = False,
    ) -> tuple[dict[str, PrInfo | None], int, GhCallError | None]:
        """Batched lookup first, then ``gh pr view`` for whatever it did not
        answer. Returns the infos, how many came from the batch, and the
        error that stopped the round when gh could not answer (the infos
        then hold only what was answered before it)."""
        manager = self._manager(repo_root)
        results: dict[str, PrInfo | None] = {}
        try:
            repo = self._resolve_github_repo(manager)
        except GhCallError as e:
            return results, 0, e
        if repo is not None:
            try:
                results = manager.get_pr_infos(targets, repo, review=review)
            except WorktreeManagerError as e:
                diag.event(log, "worker.pr_batch_failed", error=str(e))
                results = {}
        batched = len(results)
        for wt in targets:
            if wt.path not in results:
                try:
                    results[wt.path] = manager.get_pr_info(wt.path, strict=True)
                except GhCallError as e:
                    return results, batched, e
        return results, batched, None

    @property
    def github_repo(self) -> GithubRepo | None:
        """The repository the PR poller resolved (None until it did, or
        when ``gh`` could not tell)."""
        repo = self._github_repo
        return repo if isinstance(repo, GithubRepo) else None

    def _resolve_github_repo(self, manager: WorktreeManager) -> GithubRepo | None:
        if self._github_repo is _UNRESOLVED:
            # A GhCallError leaves it unresolved: the next round asks again.
            self._github_repo = manager.get_github_repo(strict=True)
        return self._github_repo

    # --- Pollers ---

    def start(self) -> None:
        """Start the watch and the git status and PR pollers on the running
        loop."""
        if self._pollers:
            return
        loop = asyncio.get_running_loop()
        self._pollers = [
            loop.create_task(self._every(
                self.watch_interval,
                diag.wrap_timer("timer.watch_worktrees", lambda: self._spawn(self.watch())),
            )),
            loop.create_task(self._every(
                self._git_status_interval,
                diag.wrap_timer("timer.git_status", lambda: self._spawn(self.poll_git_status())),
            )),
            # The first PR tick right away, not an interval after start:
            # the rows (and the Actions and review requests polls, which
            # wait for it) would show no GitHub data for that long.
            loop.create_task(self._every(
                self._pr_info_interval,
                diag.wrap_timer("timer.pr_status", lambda: self._spawn(self.poll_pr_info())),
                first=0.0,
            )),
        ]

    def stop(self) -> None:
        """Cancel the pollers and any tick still running."""
        for task in (*self._pollers, *self._ticks):
            task.cancel()
        self._pollers = []
        self._ticks.clear()

    async def wait_idle(self) -> None:
        """Wait for every tick spawned so far to finish."""
        # Only the unfinished ones: a finished task leaves the set in a
        # done callback, and gathering finished tasks completes without
        # yielding to the loop that would run it.
        while pending := [t for t in self._ticks if not t.done()]:
            await asyncio.gather(*pending, return_exceptions=True)

    async def poll_git_status(self) -> None:
        """One git status tick: the current interest set, nothing else."""
        interest = self.interest
        if interest:
            await self.refresh_git_status(interest)

    async def poll_pr_info(self) -> None:
        """One PR info tick: the current interest sets, nothing else."""
        interest = self.pr_interest
        if interest:
            await self.refresh_pr_info(interest)

    @staticmethod
    async def _every(seconds: float, callback: Callable[[], None],
                     first: float | None = None) -> None:
        """``callback`` every ``seconds``; the first time after ``first``
        (default: ``seconds``)."""
        await asyncio.sleep(seconds if first is None else first)
        while True:
            callback()
            await asyncio.sleep(seconds)

    def _spawn(self, coro: Coroutine[Any, Any, None]) -> None:
        # Ticks run as their own tasks, like timer callbacks that start a
        # worker: a slow `gh` call does not push the next tick back.
        task = asyncio.get_running_loop().create_task(coro)
        self._ticks.add(task)
        task.add_done_callback(self._tick_done)

    def _tick_done(self, task: asyncio.Task) -> None:
        self._ticks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            log.error("worktree poller tick failed", exc_info=task.exception())
