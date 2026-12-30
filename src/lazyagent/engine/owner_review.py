"""Risk-based owner review: a reviewer agent reads a PR before its owner
does, and says how closely the owner has to look.

A worker finishes, opens its PR as a draft and reports a **summary**
(``status_report summary``). With ``[review.reviewer] enabled``, the engine
then starts a **reviewer**: a second agent in the same worktree (kind
``reviewer``), with the user's own instruction. It ends with one call,
``review_verdict_report``: ``AUTO_OK``, ``FOCUSED``, ``FULL`` or
``NOT_READY``, about one head commit.

- **When** (:meth:`OwnerReview._why_not`, then :meth:`OwnerReview._launch`,
  which reads the PR, the HEAD and the git status again): the PR is an open
  draft of the user's, or an open ready one with commits of its own after the
  head the user approved; the worker reported a summary; the head has no
  verdict and no approval of the user's; no worker is mid-turn, holds the
  ball for its background work, or is being typed a letter; the worktree is
  clean and at the PR's head. One attempt per head, and one retry when it
  ended without a verdict. A reviewer the user stopped is not started again
  on that head. Attempts are kept, so an engine restart is one that ended.
- **Delta** (:meth:`OwnerReview._since`): what was looked at already is not
  read again. A run has ``since`` and ``since_kind``. ``approval``, on a ready
  PR: the head the user approved. Commits after it are counted as in
  ``pr.commits_after_owner_approval``, so clean merges of the base alone start
  nothing; nor does a force push that dropped that head. ``verdict``, on a
  draft: the newest verdict of any kind on an ancestor of the head; with none
  (the first review, a force push, a commit not in the local repo) the whole
  PR is reviewed. The engine appends :func:`delta_text` to the reviewer's
  system prompt, and gives it the newest verdict on an ancestor as a JSON file
  (0600, in a directory of the run's own under ``state_dir/reviews``), removed
  when the run ends, or by the next engine. The verdict keeps both fields.
- **What it is.** A new session with notes of its own; the worker's are left
  alone. It takes a slot from the limits on running agents, the project's
  share included; a full one uses up no attempt, and the row says which. The
  limits on spawns a day neither stop it nor count it. It is not restorable, is
  not one of the row's ``agents`` (rules, Delegate and approvals are about
  the worker), and its token may only read, keep its own notes and report its
  verdict (:data:`REVIEWER_METHODS`).
- **While it runs** the mailbox holds the workers' letters (:meth:`holds`),
  so the tree it reads stays still. It is stopped once its verdict is in,
  after ``timeout_min``, when the PR's head (or the worktree's) moves, when
  the PR no longer waits for the user (closed, merged, marked ready with
  nothing new since an approval), or when the user approves, or takes back the
  approval a delta counts from.
- **Resume last** of the worker (:meth:`worker_conversation`): the CLI's last
  conversation in that directory may be the reviewer's, so once one ran there
  the worker's own is resumed by its id; when that is unknown, it is refused.
- **Verdicts** are kept apart from the overlay, which forgets an item a day
  after its worktree goes: ``state_dir/verdicts/<repo hash>.json``, by work
  item and head, for :data:`KEEP`. Each also records what the user did on
  that head (:meth:`did`): ``seen``, ``approved``, ``changes`` (review
  comments sent to the agent), ``revoked``; and the head that replaced it.
- **Seen** (:meth:`seen`): the user takes an ``AUTO_OK`` without a review of
  their own. It is an owner approval of that head, marked ``seen_auto_ok``
  with the verdict's id, and reaches the agent as any other. On a ready PR it
  is their re-approval. A delta since an approval says nothing of what that
  approval covered: once it is taken back, the verdict cannot be taken as seen.
- **What the user made of it**, kept with the verdict, with no click of
  theirs. ``feedback``: each change they asked for, as the branch's agent
  reports it (``review_feedback``: the critical paths and questions it is
  about, and what it touches outside them). ``owner_outcome``, from the first
  approval after it: ``approved_as_is`` (the same head, or only clean merges
  of the base since) or ``approved_after_changes``. ``changed_files``: what
  the branch's own commits changed between the verdict and the
  ``approved_sha``, by local git; each feedback entry is ``consistent`` when
  they include something it names, or it asked for no change. No outcome when
  the approved head is not in the local repo.

A verdict is about one commit. Any new head makes it stale, a clean merge of
the base included: the reviewer looks again.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from lazyagent.config import DEFAULT_REVIEWER_MODEL
from lazyagent.engine import artifact_pages
from lazyagent.engine import hierarchy as hierarchy_mod
from lazyagent.engine.artifact_pages import KEEP
from lazyagent.engine.base_merges import BaseMerges
from lazyagent.engine.events import AGENT_EXITED
from lazyagent.engine.notes import _atomic_write
from lazyagent.engine.overlay import one_line
from lazyagent.engine.runtime import repo_digest, state_dir
from lazyagent.engine.types import AGENT_KIND, REVIEWER_KIND

if TYPE_CHECKING:
    from lazyagent.engine.engine import Engine
    from lazyagent.engine.events import EngineEvent
    from lazyagent.models import PrInfo

log = logging.getLogger(__name__)

AUTO_OK = "AUTO_OK"
VERDICTS = (AUTO_OK, "FOCUSED", "FULL", "NOT_READY")
CEILINGS = ("AUTO_OK_POSSIBLE", "FOCUSED", "FULL")
# How close a look each asks for: a verdict is never lighter than its ceiling.
_RANK = {AUTO_OK: 0, "AUTO_OK_POSSIBLE": 0, "FOCUSED": 1, "FULL": 2}

MAX_ATTEMPTS = 2
# A launch refused by what it read again (a dirty tree, another HEAD) is not
# tried before this long, or a new head.
RETRY_AFTER = 60.0
VERSION = 1

REASON_CHARS = 300
TEXT_CHARS = 500
LIST_MAX = 50
SHA_MIN = 7

# What a reviewer's token may call: reads, its own notes (_notes_target
# refuses another agent's) and its verdict.
REVIEWER_METHODS = frozenset({
    "review_verdict_report", "notes_get", "notes_append", "notes_put", "notes_replace_section",
    "notes_list", "list_worktrees", "list_agents", "list_events", "get_agent_status",
    "read_agent_output", "status_list", "status_timeline", "actionables_list",
    "actionables_get", "decision_get", "decisions_list", "decision_evidence", "ci_log_summary",
    "rules_catalog", "rules_explain", "review_replies", "orchestrator_list",
})

SYSTEM_PROMPT = """\
You were started by lazyagent as the reviewer of a pull request, in the \
worktree of the agent that wrote it. The user reads your verdict to decide how \
closely to look at the PR.
- Read only: do not edit, commit, push, comment or message anyone. The \
worktree is another agent's, and a new commit ends your review.
- End by calling review_verdict_report (lazyagent_app MCP tools) once, for the \
head commit you were given. lazyagent stops you after it. Ending without it is \
a failed review.
- You cannot approve, and status_report and request_decision are not yours: \
what the user must know goes in the verdict (reason, critical_paths, questions).
- With critical paths, you may add page_path: one self-contained .html file you \
write outside the worktree, with each path's diff hunk (removed and added \
lines, with context) next to its question.
"""


def verdicts_path(repo_root: str) -> Path:
    return state_dir() / "verdicts" / f"{repo_digest(repo_root)}.json"


def previous_dir(repo_root: str) -> Path:
    """Where the running reviewers' previous verdicts are, a directory each."""
    return state_dir() / "reviews" / repo_digest(repo_root)


def delta_text(since: str, kind: str, previous: str) -> str:
    """What the system prompt of a delta review adds."""
    what = "the owner's approval" if kind == "approval" else "the previous verdict"
    text = (f"Delta review: review only the commits after {since[:12]} ({what}); "
            f"pass --since {since} to owner-review-gate.")
    if previous:
        text += (f" The previous verdict is in {previous} (JSON): keep its open questions and "
                 "critical paths that the delta does not settle, and say which ones it settles.")
    return text + "\n"


def delta_label(record: dict[str, Any]) -> str:
    """`` · delta since <sha12> (<kind>)``; "" for a review of the whole PR."""
    since = record.get("since")
    return f" · delta since {since[:12]} ({record['since_kind']})" if since else ""


def fill(template: str, pr: PrInfo, branch: str | None, since: str = "",
         previous: str = "") -> str:
    """The instruction with its placeholders; any other brace is the user's."""
    for name, value in (("{pr.number}", pr.number), ("{pr.url}", pr.url),
                        ("{pr.head_sha}", pr.head_sha), ("{pr.base}", pr.base_ref),
                        ("{item.branch}", branch), ("{review.since}", since),
                        ("{review.previous}", previous)):
        template = template.replace(name, str(value or ""))
    return template


@dataclass(frozen=True)
class RiskFact:
    """What a row knows of its PR's verdict (rules/facts.py)."""

    # Of the current head; "" when there is none.
    verdict: str = ""
    # The newest verdict's commit; "" when the PR never had one.
    sha: str = ""
    # There is a verdict, but not of the current head.
    stale: bool = False
    base_is_project: bool = False
    # The critical paths of the current head's verdict.
    paths: int = 0


@dataclass
class Run:
    """A reviewer running now."""

    key: str
    path: str
    agent_id: str
    session_id: str
    pr: int
    head: str
    # The worktree's head as the last scan had it, which may trail ``head``.
    listed: str | None
    started_at: float
    attempt: int
    # A delta review's start and what it is (approval, verdict); "": whole.
    since: str = ""
    since_kind: str = ""
    # The previous verdict's file, in a directory of its own; "": none.
    previous: str = ""
    reported: bool = False


# --- The verdict's payload ---


def _text(value: Any, name: str, limit: int, *, required: bool = False) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str) or (required and not value.strip()):
        raise ValueError(f"{name} must be a {'non-empty ' if required else ''}string")
    return one_line(value, limit)


def _list(value: Any, name: str) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f"{name} must be a list")
    if len(value) > LIST_MAX:
        raise ValueError(f"{name} has {len(value)} entries (at most {LIST_MAX})")
    return value


def _objects(value: Any, name: str, required: tuple[str, ...],
             optional: tuple[str, ...]) -> list[dict[str, Any]]:
    out = []
    for i, entry in enumerate(_list(value, name)):
        if not isinstance(entry, dict):
            raise ValueError(f"{name}[{i}] must be an object")
        out.append({k: _text(entry.get(k), f"{name}[{i}].{k}", TEXT_CHARS, required=k in required)
                    for k in (*required, *optional)})
    return out


def _overrides(value: Any) -> list[dict[str, Any]]:
    """The team's checks this stage judged by a value of its own. A reviewer
    may give the values as JSON booleans or numbers: kept as text."""
    plain = [{k: v if isinstance(v, str) or v is None else json.dumps(v) for k, v in o.items()}
             if isinstance(o, dict) else o for o in _list(value, "overrides")]
    return _objects(plain, "overrides", ("check",), ("team_value", "stage_value"))


def check_feedback(params: dict[str, Any], record: dict[str, Any]) -> dict[str, Any]:
    """The payload of ``review_feedback``, checked against the verdict it is
    about: every path and question id must be one of its own."""
    text = _text(params.get("text"), "text", TEXT_CHARS, required=True)
    paths, outside = ([_text(p, f"{name}[{i}]", TEXT_CHARS, required=True)
                       for i, p in enumerate(_list(params.get(name), name))]
                      for name in ("paths", "outside"))
    raw = _list(params.get("questions"), "questions")
    questions = _objects(raw, "questions", ("id",), ())
    for i, question in enumerate(questions):
        question["changed"] = raw[i].get("changed")
        if type(question["changed"]) is not bool:
            raise ValueError(f"questions[{i}].changed must be a boolean")
    wrong = []
    for what, given, known in (
            ("critical path", paths, [p["path"] for p in record["critical_paths"]]),
            ("question", [q["id"] for q in questions], [q["id"] for q in record["questions"]])):
        unknown = [g for g in given if g not in known]
        if unknown:
            wrong.append(f"no {what} {', '.join(unknown)} (it has: {', '.join(known) or 'none'})")
    if wrong:
        raise ValueError(f"The verdict of {record['sha'][:7]} has {'; '.join(wrong)}. "
                         "What no critical path covers goes in outside.")
    if not (paths or questions or outside):
        raise ValueError("Say what the request touches: paths, questions or outside")
    return {"text": text, "paths": paths, "questions": questions, "outside": outside}


def _consistent(entry: dict[str, Any], files: list[str]) -> bool:
    """Whether the commits that followed ``entry`` changed something it
    names, or it asked for no change."""
    named = [re.sub(r":\d[\d,:-]*$", "", p).removeprefix("./").rstrip("/")
             for p in (*entry["paths"], *entry["outside"])]
    if any(f == n or f.startswith(f"{n}/") for n in named for f in files):
        return True
    return bool(entry["questions"]) and not any(q["changed"] for q in entry["questions"])


def check_verdict(params: dict[str, Any]) -> dict[str, Any]:
    """The payload of ``review_verdict_report``, checked and clipped."""
    verdict = params.get("verdict")
    if verdict not in VERDICTS:
        raise ValueError(f"verdict must be one of {', '.join(VERDICTS)}")
    ceiling = params.get("ceiling")
    if ceiling not in CEILINGS and not (ceiling is None and verdict != AUTO_OK):
        raise ValueError(f"ceiling must be one of {', '.join(CEILINGS)}")
    gates = _objects(params.get("gates"), "gates", ("gate",), ("reason", "ceiling"))
    for i, gate in enumerate(gates):
        if gate["ceiling"] and gate["ceiling"] not in CEILINGS:
            raise ValueError(f"gates[{i}].ceiling must be one of {', '.join(CEILINGS)}")
    if verdict in _RANK:
        for what, limit in (("ceiling", ceiling),
                            *((f"gate {g['gate']}'s ceiling", g["ceiling"]) for g in gates)):
            if limit and _RANK[verdict] < _RANK[limit]:
                raise ValueError(f"verdict {verdict} is lighter than the {what} ({limit})")
    questions = _objects(params.get("questions"), "questions", ("id", "text"), ("file_line",))
    for i, question in enumerate(questions):
        clearable = params["questions"][i].get("author_clearable", False)
        if type(clearable) is not bool:
            raise ValueError(f"questions[{i}].author_clearable must be a boolean")
        question["author_clearable"] = clearable
    return {
        "verdict": verdict,
        "reason": _text(params.get("reason"), "reason", REASON_CHARS, required=True),
        "ceiling": ceiling,
        "gates": gates,
        "critical_paths": _objects(params.get("critical_paths"), "critical_paths",
                                   ("path", "check"), ("lines", "gate")),
        "questions": questions,
        "missing": [_text(m, f"missing[{i}]", TEXT_CHARS, required=True)
                    for i, m in enumerate(_list(params.get("missing"), "missing"))],
        "overrides": _overrides(params.get("overrides")),
        "audit_path": _text(params.get("audit_path"), "audit_path", TEXT_CHARS),
        "model": _text(params.get("model"), "model", 100),
    }


# --- The store ---


class VerdictStore:
    """The verdicts and the attempts, on disk for the engine that owns the
    repo. Written on each change: there are a few a day."""

    def __init__(self) -> None:
        # work item → head sha → the verdict's record.
        self.records: dict[str, dict[str, dict[str, Any]]] = {}
        # work item → {sha, count, ended}: the reviewers started on its head.
        self.attempts: dict[str, dict[str, Any]] = {}
        # worktree path → {provider, conversation, fresh, at}, where a reviewer
        # ran: the worker's conversation (None: unknown), and whether a worker
        # started there since.
        self.workers: dict[str, dict[str, Any]] = {}
        self.next_id = 1
        self._path: Path | None = None

    def open(self, path: Path | str, now: float) -> None:
        self._path = Path(path)
        try:
            data = json.loads(self._path.read_text())
        except FileNotFoundError:
            return
        except (OSError, ValueError) as e:
            log.warning("could not read the verdicts from %s: %s", self._path, e)
            return
        if not isinstance(data, dict) or data.get("version") != VERSION:
            return
        verdicts = data.get("verdicts")
        for key, by_sha in (verdicts.items() if isinstance(verdicts, dict) else ()):
            kept = {sha: r for sha, r in by_sha.items() if _is_record(r)
                    and now - r["at"] < KEEP} if isinstance(by_sha, dict) else {}
            if kept:
                self.records[key] = kept
        attempts = data.get("attempts")
        for key, a in (attempts.items() if isinstance(attempts, dict) else ()):
            if isinstance(a, dict) and isinstance(a.get("sha"), str) \
                    and type(a.get("count")) is int and isinstance(a.get("at"), (int, float)) \
                    and now - a["at"] < KEEP:
                self.attempts[key] = a
        workers = data.get("workers")
        for path, w in (workers.items() if isinstance(workers, dict) else ()):
            if isinstance(w, dict) and isinstance(w.get("provider"), str) \
                    and isinstance(w.get("conversation"), (str, type(None))) \
                    and isinstance(w.get("at"), (int, float)) and now - w["at"] < KEEP:
                self.workers[path] = w
        if type(data.get("next_id")) is int:
            self.next_id = data["next_id"]

    def save(self) -> None:
        if self._path is None:
            return
        data = {"version": VERSION, "next_id": self.next_id, "verdicts": self.records,
                "attempts": self.attempts, "workers": self.workers}
        try:
            self._path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(self._path.parent, 0o700)
            _atomic_write(self._path, json.dumps(data, indent=1, sort_keys=True).encode())
        except OSError as e:
            log.warning("could not write the verdicts to %s: %s", self._path, e)

    def pages(self) -> list[str | None]:
        """The page each verdict links to (artifact_pages.prune)."""
        return [r.get("page_url") for by_sha in self.records.values() for r in by_sha.values()]

    def of_head(self, key: str, pr: PrInfo | None) -> dict[str, Any] | None:
        if pr is None or not pr.head_sha:
            return None
        record = self.records.get(key, {}).get(pr.head_sha)
        return record if record is not None and record["pr"] == pr.number else None

    def latest(self, key: str, pr: PrInfo | None) -> dict[str, Any] | None:
        """The verdict of ``pr``'s head, else its newest one."""
        current = self.of_head(key, pr)
        if current is not None or pr is None:
            return current
        found = [r for r in self.records.get(key, {}).values() if r["pr"] == pr.number]
        return max(found, key=lambda r: r["at"], default=None)


def _is_record(r: Any) -> bool:
    return isinstance(r, dict) and r.get("verdict") in VERDICTS and isinstance(r.get("sha"), str) \
        and isinstance(r.get("at"), (int, float)) and type(r.get("pr")) is int \
        and isinstance(r.get("id"), str) and isinstance(r.get("owner"), dict)


class OwnerReview:
    """See the module docstring."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self.store = VerdictStore()
        self.runs: dict[str, Run] = {}
        # Work items whose launch is under way (it awaits git and GitHub).
        self._launching: set[str] = set()
        # key → (head, why its last launch did not happen, when to try again).
        self._refused: dict[str, tuple[str, str, float]] = {}
        # Every reviewer session of this engine: their exits are no one's news.
        self.sessions: set[str] = set()
        # Each worker's conversation as last noted, and each worktree's last
        # one (an ended agent's notes, which have it too, go when empty).
        self._noted: dict[tuple[str, str], str] = {}
        self._last: dict[str, str] = {}
        # What an approved head changed since a verdict: local git only.
        self._merges = BaseMerges(fetch=False)
        self._merges.paths_of = lambda: engine.worktree_service.base_merges.generated_paths
        engine.events.subscribe(self._on_exit, (AGENT_EXITED,))

    @property
    def config(self) -> Any:
        return self._engine.config.review.reviewer

    @property
    def enabled(self) -> bool:
        return self.config.enabled

    def _add(self, key: str, kind: str, text: str, ref: str, actor: str = "engine") -> None:
        self._engine.overlay.add(key, kind, actor, text, ref=ref)
        self._engine.status.mark_dirty()

    # --- When ---

    def _waits_for_owner(self, key: str, pr: PrInfo | None) -> bool:
        """An open PR of the user's: a draft, or a ready one with commits of
        its own after the head they approved."""
        from lazyagent.engine.rules.facts import _mine

        if pr is None or pr.state != "OPEN" or not pr.head_sha \
                or _mine(pr, self._engine.review_requests.viewer) is not True:
            return False
        if pr.is_draft is not False:
            return pr.is_draft is True
        fact = self._engine.owner_approvals.fact(key, pr)
        return fact is not None and fact.state == "counted" and bool(fact.after)

    async def _since(self, key: str, pr: PrInfo) -> tuple[str, str, dict[str, Any] | None]:
        """``(since, since_kind, previous verdict)`` of a review of ``pr``
        that waits for the user (see the module docstring)."""
        fact = self._engine.owner_approvals.fact(key, pr)
        older = sorted((r for r in self.store.records.get(key, {}).values()
                        if r["pr"] == pr.number), key=lambda r: r["at"], reverse=True)
        root = self._engine.repo_root or ""
        previous = await asyncio.to_thread(lambda: next(
            (r for r in older if self._merges.is_ancestor(root, r["sha"], pr.head_sha)), None))
        if not pr.is_draft and fact is not None:
            return fact.sha, "approval", previous
        return (previous["sha"], "verdict", previous) if previous else ("", "", None)

    def _approved(self, key: str, pr: PrInfo) -> bool:
        fact = self._engine.owner_approvals.fact(key, pr)
        return fact is not None and fact.state == "head"

    def _busy_worker(self, key: str, path: str, now: float) -> str:
        """Why the workers of ``path`` are not done yet, or ""."""
        from lazyagent.engine.status import TURN_OVER

        engine = self._engine
        states = engine.agent_states(path)
        for agent_id in engine.worker_ids(path):
            state = states.get(agent_id)
            # Its last turn ended badly (failed): over too.
            if state is None or state.status.value not in TURN_OVER | {"failed"}:
                return f"agent {agent_id} is working"
        if engine.first_responder.mailbox.typing(path):
            return "its agent is being sent a message"
        held = engine.overlay.holding(key, now)
        if held is not None and held.get("ball") == "agent":
            return f"agent {held['agent']} works on in the background"
        return ""

    def _why_not(self, key: str, path: str, pr: PrInfo, now: float) -> str:
        """Why no reviewer starts now on a PR that waits for the user, from
        what the engine knows; "" when one should."""
        engine = self._engine
        if not self.config.instruction:
            return "[review.reviewer] instruction is not set"
        if self._approved(key, pr):
            return "you approved this head"
        if key not in engine.overlay.summaries:
            return "the agent has not reported a summary"
        tries = self.store.attempts.get(key)
        if tries is not None and tries["sha"] == pr.head_sha and tries["count"] >= MAX_ATTEMPTS:
            return tries.get("ended") or "it ended twice without a verdict"
        if engine._restoring:
            return "the engine is restoring agents"
        return self._busy_worker(key, path, now)

    def check(self, now: float) -> None:
        """On each status pass: end the runs that are over, start those that
        are due."""
        engine = self._engine
        status = engine.status
        for run in list(self.runs.values()):
            self._check_run(run, now)
        for wt in status._members():
            key = status.key_of(wt.path)
            pr = engine.get_pr_info(wt.path)
            if key is None or pr is None:
                continue
            self._note_stale(key, pr)
            if not self.enabled or key in self.runs or key in self._launching \
                    or not self._waits_for_owner(key, pr) \
                    or self.store.of_head(key, pr) is not None \
                    or self._why_not(key, wt.path, pr, now):
                continue
            refused = self._refused.get(key)
            if refused is not None and refused[0] == pr.head_sha and now < refused[2]:
                continue
            full = engine.spawn_caps.full(engine, engine.autodelegate.share(key), daily=False)
            if full is not None:
                self._capped(key, pr.head_sha, full, now)
                continue
            try:
                asyncio.get_running_loop()
            except RuntimeError:  # a sync test: on the next pass
                continue
            self._launching.add(key)
            engine._spawn(self._launch(key, wt.path))

    def _note_stale(self, key: str, pr: PrInfo) -> None:
        record = self.store.latest(key, pr)
        if record is None or not pr.head_sha or record["sha"] == pr.head_sha \
                or record.get("superseded_by"):
            return
        record["superseded_by"] = pr.head_sha
        self.store.save()
        if pr.state == "OPEN":
            self._add(key, "verdict", f"verdict stale: new head {pr.head_sha[:7]}", pr.head_sha)

    # --- Starting one ---

    def _capped(self, key: str, head: str, refused: str, now: float) -> None:
        from lazyagent.engine.approval_delivery import _cap_reason

        why = f"no free agent slot: {_cap_reason(refused)}"
        before = self._refused.get(key)
        self._refused[key] = (head, why, now)  # a slot may free any time
        if before is None or before[:2] != (head, why):
            self._add(key, "reviewer", f"reviewer waits: {why}", head)

    async def _launch(self, key: str, path: str) -> None:
        engine = self._engine
        head = ""
        try:
            pr = await engine.worktree_service.ensure_pr_info(path, refresh=True)
            if engine.status.path_of(key) != path or not self._waits_for_owner(key, pr) \
                    or self.store.of_head(key, pr) is not None:
                return
            head = pr.head_sha
            since = await self._since(key, pr)
            why = await self._tree(path, head)
            now = engine.status.clock()
            # Again: git and GitHub took their time.
            if not self._waits_for_owner(key, pr):
                return
            why = self._why_not(key, path, pr, now) or why
            if why:
                self._refused[key] = (head, why, now + RETRY_AFTER)
                return
            await self._start(key, path, pr, now, *since)
        except ValueError as e:
            log.warning("no reviewer started on %s: %s", key, e)
            self._failed(key, head, str(e))
        except OSError as e:
            log.warning("no reviewer started on %s: %s", key, e)
            self._failed(key, head, e.strerror or type(e).__name__)
        finally:
            self._launching.discard(key)
            engine.status.mark_dirty()

    async def _tree(self, path: str, head: str) -> str:
        """Why the worktree is not what the PR shows, or ""."""
        engine = self._engine
        local = await engine.head_sha(path)
        if local != head:
            return (f"the worktree is at {local[:7] if local else 'no commit'}, "
                    f"the PR's head is {head[:7]}")
        manager = engine._manager(engine.repo_root)
        status = await asyncio.to_thread(manager.get_git_status, path)
        if status.dirty_count:
            n = status.dirty_count
            return f"the worktree has {n} uncommitted file{'s' if n != 1 else ''}"
        return ""

    def _write_previous(self, record: dict[str, Any] | None) -> str:
        """``record`` in a file of the run's own; "" with none."""
        if record is None:
            return ""
        root = previous_dir(self._engine.repo_root or "")
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = Path(tempfile.mkdtemp(dir=root)) / "previous-verdict.json"
        _atomic_write(path, json.dumps(record, indent=1, sort_keys=True).encode())
        return str(path)

    @staticmethod
    def _drop_previous(path: str) -> None:
        if path:
            shutil.rmtree(Path(path).parent, ignore_errors=True)

    def clean(self) -> None:
        """The engine starts: what an earlier one's runs left."""
        shutil.rmtree(previous_dir(self._engine.repo_root or ""), ignore_errors=True)

    async def _start(self, key: str, path: str, pr: PrInfo, now: float, since: str,
                     kind: str, previous: dict[str, Any] | None) -> None:
        from lazyagent.engine.methods import SpawnCapRefused

        engine = self._engine
        wt = engine.worktree(path)
        caps = engine.spawn_caps
        try:
            reserved = caps.reserve(engine, engine.autodelegate.share(key), daily=False)
        except SpawnCapRefused as e:
            self._capped(key, pr.head_sha, str(e), now)
            return
        tries = self._attempt(key, pr.head_sha, now)
        self._keep_worker(path, now)
        file = ""
        try:
            file = self._write_previous(previous)
            info = await engine.spawn_agent(
                path, fill(self.config.instruction, pr, wt.branch if wt is not None else None,
                           since, file),
                kind=REVIEWER_KIND, permission_mode=engine.autodelegate.permissions(path),
                model=self._model(),
                reviewer_note=delta_text(since, kind, file) if since else "",
                # It is outside the worktree: read with no permission asked.
                add_dirs=(str(Path(file).parent),) if file else ())
        except BaseException:
            self._drop_previous(file)
            caps.release(reserved)
            raise
        caps.done(reserved)
        self.sessions.add(info.session_id)
        self._refused.pop(key, None)
        self.runs[key] = Run(key, path, info.agent_id, info.session_id, pr.number, pr.head_sha,
                             getattr(wt, "head", None), now, tries["count"], since, kind, file)
        again = " again" if tries["count"] > 1 else ""
        delta = delta_label({"since": since, "since_kind": kind})
        self._add(key, "reviewer",
                  f"reviewer started{again}: agent {info.agent_id} on {pr.head_sha[:7]}{delta}",
                  pr.head_sha)

    def _model(self) -> str | None:
        """The configured model; the default one is Claude's, so another
        provider starts on its CLI's own."""
        model = self.config.model
        if model == DEFAULT_REVIEWER_MODEL and self._engine.config.agent.provider != "claude":
            return None
        return model

    def _attempt(self, key: str, head: str, now: float) -> dict[str, Any]:
        """Count an attempt on ``head``, before it starts: an engine that
        dies meanwhile has used it up."""
        tries = self.store.attempts.get(key)
        if tries is None or tries["sha"] != head:
            tries = self.store.attempts[key] = {"sha": head, "count": 0, "at": now}
        tries["count"] += 1
        tries["at"] = now
        self.store.save()
        return tries

    def _failed(self, key: str, head: str, why: str) -> None:
        now = self._engine.status.clock()
        self._refused[key] = (head, one_line(why, 200), now + RETRY_AFTER)
        tries = self.store.attempts.get(key)
        if tries is not None and tries["sha"] == head:
            tries["ended"] = f"it could not start: {one_line(why, 200)}"
            self.store.save()
        if head:
            self._add(key, "reviewer", f"reviewer not started: {why}", head)

    # --- While it runs ---

    def running(self, path: str) -> Run | None:
        return next((r for r in self.runs.values() if r.path == path), None)

    def holds(self, slot: tuple[str, str]) -> bool:
        """Whether ``slot``'s letters wait for a reviewer in its worktree."""
        if not self.runs and not self._launching:
            return False
        run = self.running(slot[0])
        if run is not None:
            return slot[1] != run.agent_id
        return self._engine.status.key_of(slot[0]) in self._launching

    def _check_run(self, run: Run, now: float) -> None:
        engine = self._engine
        if run.reported:
            self._end(run)
            return
        pr = engine.get_pr_info(run.path)
        wt = engine.worktree(run.path)
        minutes = self.config.timeout_min
        if engine.status.key_of(run.path) != run.key:
            self._end(run, "the worktree is on another branch", "stopped")
        elif pr is not None and pr.head_sha and pr.head_sha != run.head:
            self._end(run, f"new head {pr.head_sha[:7]}", "stopped")
        elif wt is not None and wt.head and wt.head not in (run.head, run.listed):
            self._end(run, f"new commit {wt.head[:7]} in the worktree", "stopped")
        elif pr is not None and self._approved(run.key, pr):
            self._end(run, "you approved this head", "stopped")
        elif run.since_kind == "approval" and not self._stands(run.key, run.since):
            self._end(run, f"you took back your approval of {run.since[:7]}", "stopped")
        elif pr is not None and (pr.state != "OPEN" if run.since_kind == "approval"
                                 else not self._waits_for_owner(run.key, pr)):
            self._end(run, "the PR no longer waits for you", "stopped")
        elif now - run.started_at >= minutes * 60:
            self._end(run, f"no verdict in {minutes} min", "stopped")
            self._no_verdict(run, f"it gave no verdict in {minutes} min")

    def _stands(self, key: str, sha: str) -> bool:
        """Whether the user's approval is of ``sha``."""
        return (self._engine.overlay.owner_approvals.get(key) or {}).get("sha") == sha

    def _end(self, run: Run, why: str = "", what: str = "") -> None:
        """Stop ``run``'s agent; its verdict is not accepted any more."""
        engine = self._engine
        # First: the exit that follows is the engine's doing.
        self.runs.pop(run.key, None)
        if engine.get_agent(run.path, run.agent_id) is not None:
            engine._stop_agent(run.path, run.agent_id)
        self._drop_previous(run.previous)
        if why:
            self._add(run.key, "reviewer", f"reviewer {what}: {why}", run.head)
        engine.status.mark_dirty()
        # What waited for it.
        engine.first_responder.mailbox.flush()

    def _no_verdict(self, run: Run, why: str) -> None:
        tries = self.store.attempts.get(run.key)
        if tries is not None and tries["sha"] == run.head:
            tries["ended"] = why
            self.store.save()

    def _on_exit(self, event: EngineEvent) -> None:
        """The reviewer ended by itself, or someone stopped it."""
        data = event.data if isinstance(event.data, dict) else {}
        run = next((r for r in self.runs.values() if r.session_id == data.get("session_id")), None)
        if run is None:
            return
        del self.runs[run.key]
        self._drop_previous(run.previous)
        if run.reported:
            return
        if data.get("stopped"):
            tries = self.store.attempts.get(run.key)
            if tries is not None and tries["sha"] == run.head:
                tries["count"] = MAX_ATTEMPTS
            self._no_verdict(run, "it was stopped by hand")
            self._add(run.key, "reviewer", "reviewer stopped by hand, with no verdict", run.head)
        else:
            again = "" if run.attempt >= MAX_ATTEMPTS else ": one more try"
            self._no_verdict(run, "it ended without a verdict")
            self._add(run.key, "reviewer", f"reviewer ended without a verdict{again}", run.head)

    # --- The worker's conversation, for its "resume last" ---

    def _keep_worker(self, path: str, now: float) -> None:
        """A reviewer starts in ``path``: keep which conversation is the
        worker's (the live one's, else the last to end there)."""
        engine = self._engine
        provider = engine.config.agent.provider
        for agent_id in engine.worker_ids(path):
            conversation = getattr(engine.get_session(path, agent_id), "conversation_id", None)
            if conversation:
                self.note_worker(path, agent_id, conversation)
        found = self._last.get(path)
        if found is None and engine.manifest is not None:
            ended = [e for e in engine.manifest.restorable.values()
                     if e.worktree_path == path and e.kind == AGENT_KIND
                     and e.provider == provider and e.conversation_id]
            if ended:
                found = max(ended, key=lambda e: e.started_at).conversation_id
        if found is None and engine.notes is not None:
            metas = [m for m in engine.notes.list()
                     if m.worktree_path == path and m.kind == AGENT_KIND and m.conversation_id]
            if metas:
                found = max(metas, key=lambda m: m.ended_at or m.updated_at).conversation_id
        before = self.store.workers.get(path) or {}
        if found is None and before.get("provider") == provider:
            found = before["conversation"]
        self.store.workers[path] = {"provider": provider, "conversation": found,
                                    "fresh": False, "at": now}
        self.store.save()

    def worker_started(self, path: str, agent_id: str, conversation: str | None) -> None:
        """A worker started in ``path``; ``conversation``: the one it
        resumed, when known."""
        self._noted.pop((path, agent_id), None)
        self._last.pop(path, None)
        if conversation:
            self._last[path] = conversation
        kept = self.store.workers.get(path)
        if kept is not None:
            kept.update(conversation=conversation, fresh=True)
            self.store.save()

    def note_worker(self, path: str, agent_id: str, conversation: str) -> None:
        """A live worker of ``path`` is on ``conversation`` (on each poll)."""
        if self._noted.get((path, agent_id)) == conversation:
            return
        self._noted[(path, agent_id)] = self._last[path] = conversation
        kept = self.store.workers.get(path)
        if kept is not None and kept["conversation"] != conversation:
            kept["conversation"] = conversation
            self.store.save()

    def worker_conversation(self, path: str, provider: str) -> str | None:
        """The conversation a worker's "resume last" in ``path`` resumes; None:
        the provider's last one there, which is no reviewer's. ValueError when
        that one may be a reviewer's and the worker's is not known."""
        kept = self.store.workers.get(path)
        if kept is None or kept["provider"] != provider:
            return None
        if kept["conversation"]:
            return kept["conversation"]
        if kept.get("fresh") and provider != "claude":
            # Only Claude says which conversation it is on. A worker that
            # started after the reviewer has the last one.
            return None
        raise ValueError(
            "The last conversation in this worktree may be its reviewer's, and the agent's own "
            "is not known. Pick it (resume_mode=pick), or start a new one (resume_mode=new)")

    # --- Its verdict ---

    async def report(self, slot: tuple[str, str], params: dict[str, Any]) -> dict[str, Any]:
        """``review_verdict_report`` from the agent in ``slot``."""
        engine = self._engine
        info = engine.get_agent(*slot)
        if info is None or info.kind != REVIEWER_KIND:
            raise ValueError("review_verdict_report is for a reviewer the engine started: "
                             "an agent does not review its own work")
        sha, number = params.get("head_sha"), params.get("pr")
        if not isinstance(sha, str) or len(sha.strip()) < SHA_MIN:
            raise ValueError("head_sha is required: the commit you reviewed")
        if type(number) is not int:
            raise ValueError("pr is required: the PR's number")
        checked = check_verdict(params)
        page = params.get("page_path")
        if page is not None:
            page = artifact_pages.check_path(page, "page_path")
        self._running(slot)
        pr = await engine.worktree_service.ensure_pr_info(slot[0], refresh=True)
        # Again: it may have been stopped, or have reported, meanwhile.
        run = self._running(slot)
        if number != run.pr:
            raise ValueError(f"You review PR #{run.pr}, not #{number}")
        head = pr.head_sha if pr is not None else ""
        given = sha.strip().lower()
        if not run.head.lower().startswith(given):
            raise ValueError(f"You review {run.head[:7]}, not {given[:7]}: no verdict recorded")
        if head != run.head:
            raise ValueError(f"The PR's head is {head[:7] or 'unknown'} now, not {run.head[:7]}: "
                             "this verdict is stale and was not recorded. Stop here.")
        now, page_url = engine.status.clock(), None
        if page is not None:
            # Before anything is kept: a page that cannot be taken refuses it all.
            page_url = await asyncio.to_thread(
                artifact_pages.keep, engine.repo_root or "", run.key, page, now, "page_path")
            # The review may have been cancelled meanwhile, or its head moved.
            run = self._running(slot)
            pr = engine.get_pr_info(slot[0])
            if pr is None or pr.head_sha != run.head:
                raise ValueError(f"The PR's head is no longer {run.head[:7]}: this verdict is "
                                 "stale and was not recorded. Stop here.")
        run.reported = True
        wt = engine.worktree(slot[0])
        session = engine.get_session(*slot)
        record = {
            "id": f"v{self.store.next_id}", "key": run.key,
            "branch": wt.branch if wt is not None else None, "pr": run.pr, "sha": run.head,
            "at": now, **checked, "page_url": page_url,
            # What it ran on, else what it says it ran on.
            "model": info.model or checked["model"] or None,
            "reviewer": {"agent_id": info.agent_id, "session_id": info.session_id,
                         "session_name": info.session_name,
                         "conversation_id": getattr(session, "conversation_id", None)},
            "started_at": run.started_at, "attempt": run.attempt, "owner": {},
        }
        if run.since:
            record.update(since=run.since, since_kind=run.since_kind)
        self.store.next_id += 1
        self.store.records.setdefault(run.key, {})[run.head] = record
        self.store.save()
        self._add(run.key, "verdict", f"verdict {record['verdict']} ({record['reason']})",
                  run.head, f"agent:{info.agent_id}")
        return dict(record)

    def _running(self, slot: tuple[str, str]) -> Run:
        run = next((r for r in self.runs.values() if (r.path, r.agent_id) == slot), None)
        if run is None:
            raise ValueError("This review was cancelled (the PR's head moved, or it no longer "
                             "waits for the user): no verdict is accepted. Stop here.")
        if run.reported:
            raise ValueError("Your verdict is recorded already: one per review")
        return run

    # --- The owner's side ---

    def did(self, key: str, sha: str, what: str, **extra: Any) -> None:
        """The user did ``what`` (seen, approved, changes, revoked) on
        ``key``'s head ``sha``: kept with its verdict, if it has one."""
        record = self.store.records.get(key, {}).get(sha)
        if record is not None:
            record["owner"][what] = {"at": self._engine.status.clock(), **extra}
            self.store.save()
        if what in ("seen", "approved"):
            self._judge(key, sha)
        elif what == "revoked":
            self._unjudge(key, sha)

    def undid(self, key: str, sha: str) -> None:
        """An approval undone right after it was given: as if never made."""
        record = self.store.records.get(key, {}).get(sha)
        if record is not None:
            for what in ("seen", "approved"):
                record["owner"].pop(what, None)
            self.store.save()
        self._unjudge(key, sha)

    async def feedback(self, path: str, agent_id: str, key: str,
                       params: dict[str, Any]) -> dict[str, Any]:
        """``review_feedback``: what the user asked to change after reading
        the verdict of the PR's head, else its newest FOCUSED or FULL one."""
        engine = self._engine
        pr = await engine.worktree_service.ensure_pr_info(path, refresh=True)
        record = self.store.of_head(key, pr)
        if record is None and pr is not None:
            record = max((r for r in self.store.records.get(key, {}).values()
                          if r["pr"] == pr.number and r["verdict"] in ("FOCUSED", "FULL")),
                         key=lambda r: r["at"], default=None)
        if record is None:
            raise ValueError(f"{key} has no reviewer verdict the user could have read: "
                             "nothing to record, go on with the change")
        entry = {"at": engine.status.clock(), "agent_id": agent_id,
                 **check_feedback(params, record), "sha_at": pr.head_sha}
        record.setdefault("feedback", []).append(entry)
        # An approval before it was not the last word.
        self._clear_outcome(record)
        self.store.save()
        engine.status.mark_dirty()
        return {"verdict_id": record["id"], "sha": record["sha"], "feedback": dict(entry)}

    def _judge(self, key: str, head: str) -> None:
        """The user approved ``head``: what that says of each verdict of the
        PR with no outcome yet (the first approval after it decides)."""
        engine = self._engine
        path = engine.status.path_of(key)
        pr = engine.get_pr_info(path) if path is not None else None
        if pr is None or pr.head_sha != head:
            return
        older = []
        for record in self.store.records.get(key, {}).values():
            if record["pr"] != pr.number or record.get("owner_outcome"):
                continue
            if record["sha"] == head:
                self._set_outcome(record, head, True, [])
            else:
                older.append(record)
        self.store.save()
        if older:
            engine._spawn(self._compare(key, older, head, pr.base_ref))

    async def _compare(self, key: str, records: list[dict[str, Any]], head: str,
                       base: str) -> None:
        root = self._engine.repo_root or ""
        found = await asyncio.to_thread(lambda: [
            self._merges.changed_since(root, r["sha"], head, base) for r in records])
        # Taken back meanwhile?
        standing = self._engine.overlay.owner_approvals.get(key) or {}
        if standing.get("sha") != head:
            return
        for record, changed in zip(records, found):
            if changed is not None:
                self._set_outcome(record, head, *changed)
        self.store.save()
        self._engine.status.mark_dirty()

    @staticmethod
    def _set_outcome(record: dict[str, Any], head: str, as_is: bool,
                     files: list[str] | None) -> None:
        record.update(owner_outcome="approved_as_is" if as_is else "approved_after_changes",
                      approved_sha=head, changed_files=files)
        for entry in record.get("feedback") or ():
            entry["consistent"] = None if files is None else _consistent(entry, files)

    @staticmethod
    def _clear_outcome(record: dict[str, Any]) -> None:
        for name in ("owner_outcome", "approved_sha", "changed_files"):
            record.pop(name, None)
        for entry in record.get("feedback") or ():
            entry.pop("consistent", None)

    def _unjudge(self, key: str, head: str) -> None:
        """The approval of ``head`` was taken back: so is what it said."""
        for record in self.store.records.get(key, {}).values():
            if record.get("approved_sha") == head:
                self._clear_outcome(record)
        self.store.save()

    def comments_sent(self, path: str) -> None:
        """The user sent review comments to an agent in ``path``."""
        key, pr = self._engine.status.key_of(path), self._engine.get_pr_info(path)
        if key is not None and pr is not None and pr.head_sha:
            self.did(key, pr.head_sha, "changes")

    async def seen(self, key: str, *, sha: Any = None, source: str = "home") -> dict[str, Any]:
        """The user takes the ``AUTO_OK`` of ``key``'s head: an owner
        approval of it, marked as one."""
        if not self.enabled:
            raise ValueError("Risk-based review is off ([review.reviewer] enabled = false): "
                             "review the PR, then approve it")
        if key not in self._engine.overlay.summaries:
            raise ValueError(f"{key} has no summary from its agent: review the PR, then approve it")

        def verdict(pr: PrInfo) -> dict[str, Any]:
            record = self.store.latest(key, pr)
            if record is None:
                raise ValueError(f"{key} has no verdict: review the PR, then approve it")
            if record["sha"] != pr.head_sha:
                raise ValueError(f"The verdict is of {record['sha'][:7]}, the PR's head is "
                                 f"{pr.head_sha[:7]} now: wait for a new one, or review it")
            if record["verdict"] != AUTO_OK:
                raise ValueError(f"The verdict is {record['verdict']}, not {AUTO_OK}: "
                                 "review the PR, then approve it")
            if record.get("since_kind") == "approval" and not (
                    self._stands(key, record["since"]) or self._stands(key, record["sha"])):
                raise ValueError(f"The verdict is only of what came after {record['since'][:7]}, "
                                 "and your approval of that no longer stands: review the PR, "
                                 "then approve it")
            return {"seen_auto_ok": True, "verdict_id": record["id"]}

        return await self._engine.owner_approvals.approve(key, source=source, sha=sha,
                                                          marks=verdict)

    # --- What rows and clients read ---

    def fact(self, key: str, pr: PrInfo | None) -> RiskFact | None:
        """None with no PR (the facts are then unknown)."""
        if pr is None:
            return None
        record = self.store.latest(key, pr) if self.store.records else None
        project = self._project_base(pr.base_ref)
        if record is None:
            return RiskFact(base_is_project=project)
        stale = record["sha"] != pr.head_sha
        return RiskFact("" if stale else record["verdict"], record["sha"], stale, project,
                        0 if stale else len(record["critical_paths"]))

    def _project_base(self, base: str | None) -> bool:
        """Whether ``base`` is the base branch a project of the hierarchy
        records."""
        engine = self._engine
        if not base or not hierarchy_mod.enabled(engine):
            return False
        return any(r.level == "project" and r.kind == "project" and r.state != "retired"
                   and r.base_branch == base for r in engine.hierarchy.records.values())

    def public(self, key: str, path: str | None, pr: PrInfo | None,
               now: float) -> dict[str, Any] | None:
        """The row's ``risk_review``; None when there is nothing to say."""
        record = self.store.latest(key, pr)
        waits = self.enabled and path is not None and self._waits_for_owner(key, pr)
        if record is None and not waits:
            return None
        current = record is not None and record["sha"] == pr.head_sha
        out: dict[str, Any] = {"state": "stale", "text": "", "verdict": None, "seen_ok": False}
        run = self.runs.get(key)
        if current:
            out.update(state="verdict",
                       text=f"{record['verdict']}: {record['reason']}{delta_label(record)}")
        elif run is not None:
            out.update(state="running", text=self._run_text(run), agent_id=run.agent_id,
                       started_at=run.started_at)
        elif waits:
            why = "" if key in self._launching else self._why_not(key, path, pr, now)
            refused = self._refused.get(key)
            if not why and refused is not None and refused[0] == pr.head_sha:
                why = refused[1]
            tries = self.store.attempts.get(key) or {}
            over = tries.get("sha") == pr.head_sha and tries["count"] >= MAX_ATTEMPTS
            out.update(state="failed" if over else "waiting",
                       text=f"no reviewer: {why}" if why else "a reviewer is about to start")
        else:
            out["text"] = f"the verdict is of {record['sha'][:7]}, an older head"
        if record is not None:
            out["verdict"] = {k: record[k] for k in ("id", "verdict", "reason", "sha", "at")}
            out["verdict"].update(stale=not current, critical_paths=len(record["critical_paths"]),
                                  questions=len(record["questions"]),
                                  overrides=record.get("overrides") or [],
                                  page_url=record.get("page_url"))
            if record.get("since"):
                out["verdict"].update(since=record["since"], since_kind=record["since_kind"])
            if record.get("feedback"):
                out["verdict"]["feedback"] = len(record["feedback"])
            if record.get("owner_outcome"):
                out["verdict"]["owner_outcome"] = record["owner_outcome"]
        out["seen_ok"] = bool(
            waits and current and record["verdict"] == AUTO_OK
            and key in self._engine.overlay.summaries and not self._approved(key, pr))
        return out

    def _run_text(self, run: Run) -> str:
        state = self._engine.agent_states(run.path).get(run.agent_id)
        status = state.status.value if state is not None else ""
        if status == "waiting_for_approval":
            return f"reviewer {run.agent_id} waits for your permission in its terminal"
        if status == "waiting_for_user":
            return f"reviewer {run.agent_id} asks something in its terminal"
        return f"reviewer {run.agent_id} reads {run.head[:7]}"

    def detail(self, key: str, path: str | None, pr: PrInfo | None,
               now: float) -> dict[str, Any] | None:
        """:meth:`public` with the whole verdict (``rules_explain``)."""
        out = self.public(key, path, pr, now)
        record = self.store.latest(key, pr)
        if out is not None and record is not None:
            out["record"] = dict(record)
            # A change the user asked for has a new verdict by now.
            earlier = [dict(r) for r in self.store.records[key].values()
                       if r is not record and r["pr"] == record["pr"] and r.get("feedback")]
            if earlier:
                out["earlier"] = sorted(earlier, key=lambda r: r["at"], reverse=True)
        return out
