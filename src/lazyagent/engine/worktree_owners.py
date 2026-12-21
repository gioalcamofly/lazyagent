"""An owner follows its worktree when the branch changes (proposal 0015).

Owners are stored per work item (``<repo>:<branch>``), but an orchestrator
works in a **worktree**: after ``git switch -c`` there the new branch is a
new key, with no owner. :func:`follow` compares each worktree's branch with
the last one seen there (``Hierarchy.worktrees``, persisted, so a switch
made while the engine was down is seen at its start) and gives a branch
that has no owner of its own one:

- in an active project's (or part's) ``worker_path``: that orchestrator;
- in any other linked worktree: the stored owner of the branch before.

A recorded owner is never changed, and a feeder's project beats an
inherited one (:meth:`Hierarchy.owner_id`). Nothing is inherited by or from
the default branch, in the main checkout, or by a path that was removed and
made again: those are how a worktree is reused for something else. A branch
left with no owner is recorded as main's (``seen``: any creator or feeder
still beats it), so coming back to it does not inherit either.

A detached HEAD records nothing: its item reads the owner of the branch it
left, in memory (``Hierarchy.detached``). A rebase or a bisect is not one:
the worktree stays on its branch until it ends (``WorktreeManager.list``).

It runs each time the worktrees are listed, before anyone hears of the new
list, and writes the store only when something changed.
"""

from __future__ import annotations

import os
import stat
from typing import TYPE_CHECKING, Any

from lazyagent.engine.hierarchy import INHERITED, MAIN, SEEN, enabled

if TYPE_CHECKING:
    from lazyagent.engine.engine import Engine


def _mark(path: str) -> int | None:
    """What tells a worktree from another made later at the same path: when
    its ``.git`` file was written (a switch or a rebase never touches it).
    None for the main checkout (a directory) or when it cannot be read."""
    try:
        info = os.stat(os.path.join(path, ".git"))
    except OSError:
        return None
    return info.st_mtime_ns if stat.S_ISREG(info.st_mode) else None


def follow(engine: Engine) -> None:
    """Bring owners in line with the worktrees' branches (see the module
    doc). Nothing while ``[hierarchy]`` is off."""
    worktrees = [wt for wt in engine.worktrees if not wt.is_bare]
    if not enabled(engine) or not worktrees:
        return
    from lazyagent.engine.status import repo_name, work_item_key

    hierarchy = engine.hierarchy
    repo = repo_name(engine)
    now = hierarchy.clock()
    before = hierarchy.worktrees
    shared = {f"{repo}:{b}" for b in (*engine.status.merge_targets(), "master")}

    after: dict[str, dict[str, Any]] = {}
    detached: dict[str, set[str]] = {}
    known: set[str] = set()  # the paths that are the worktree seen before
    for wt in worktrees:
        was, mark = before.get(wt.path), _mark(wt.path)
        if was is not None and None not in (mark, was.get("mark")) and mark != was["mark"]:
            was = None  # removed and made again
        if was is not None:
            known.add(wt.path)
            mark = mark if mark is not None else was.get("mark")
        key = work_item_key(repo, wt)
        if not wt.branch:
            if was is None:
                continue
            detached.setdefault(key, set()).add(was["key"])
            key = was["key"]
        after[wt.path] = {"key": key, "mark": mark}

    changed = after != before
    # A worker worktree that is gone is not the project's when its path is
    # used again.
    for record in hierarchy.records.values():
        path = record.worker_path
        if path and (path in before or not any(wt.path == path for wt in worktrees)) \
                and path not in known:
            record.worker_path = None
            changed = True
    # The branches left keep their owner, from now on (Hierarchy.forget).
    for path, was in before.items():
        if path not in known or after[path]["key"] != was["key"]:
            record = hierarchy.owners.setdefault(
                was["key"], {"owner": MAIN, "by": "engine", "at": now, "how": SEEN})
            record["left"] = now

    workers = {r.worker_path: r.id for r in hierarchy.records.values()
               if r.active and r.worker_path}
    for wt in worktrees:
        if wt.is_main or not wt.branch:
            continue
        key = after[wt.path]["key"]
        stored = hierarchy.owners.get(key)
        worker = workers.get(wt.path)
        if key in shared or any(p != wt.path and w["key"] == key for p, w in before.items()):
            continue  # the default branch, or another worktree's
        if stored is not None and not (worker and stored.get("unsure")):
            continue
        owner = worker
        if owner is None and wt.path in known and before[wt.path]["key"] not in shared:
            # The stored owner only: a feeder's project is the task's, not
            # the worktree's.
            owner = hierarchy.owner_id(before[wt.path]["key"])
        if owner not in (None, MAIN):
            hierarchy.owners[key] = {"owner": owner, "by": "engine", "at": now,
                                     "how": INHERITED}
            changed = True

    hierarchy.worktrees = after
    # Two worktrees detached at one commit share a key: neither's owner.
    hierarchy.detached = {}
    for key, left in detached.items():
        if len(left) == 1:
            [branch_key] = left
            feeder = engine.status._feeder(branch_key[len(repo) + 1:]) or {}
            hierarchy.detached[key] = (branch_key, (feeder.get("project") or {}).get("id"))
    if changed:
        hierarchy.save()
