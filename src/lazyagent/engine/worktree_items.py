"""What an agent left on its work item follows its worktree to another
branch.

A work item is a branch (``<repo>:<branch>``), but agents live in a
**worktree**: after a switch there, its row has a new key. The overlay and
the claims are keyed by work item, so what is about the agent, not about the
branch, is moved to the new key here:

- who **spawned** it: its finished work is still held for its spawner first
  (claims.py ``auto_hold``);
- its last **report** (of an agent that is gone, only a hand-off);
- its open **briefs**, and answered ones it was not told yet;
- **passes, holds** and what came back to the user, and an agent's exit.

What is about the branch stays with it: gestures, "keep for me", owner
approvals, attestations, its timeline, and a delegation, whose items are the
old branch's (it ends, as the row does). PR info, CI, tracker and feeder are
read by branch. Owners have their own rules (worktree_owners.py).

Each record says which worktree it belongs to, so there is no "branch
before" to remember, and two worktrees may swap branches. It runs each time
the worktrees are listed, after the owners.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from lazyagent.engine.engine import Engine


def follow(engine: Engine) -> None:
    from lazyagent.engine.status import repo_name, work_item_key

    repo = repo_name(engine)
    keys = {wt.path: work_item_key(repo, wt) for wt in engine.worktrees if not wt.is_bare}
    if not keys:
        return
    changed = _spawned(engine, keys)
    changed |= _reports(engine, keys)
    changed |= _briefs(engine, keys, f"{repo}:")
    if changed:
        engine.overlay.changed()
        engine.status.mark_dirty()
    engine.claims.follow(keys)
    queue = engine.actionables
    queue._exits = [replace(e, work_item=keys[e.path]) if e.path in keys else e
                    for e in queue._exits]


def _spawned(engine: Engine, keys: dict[str, str]) -> bool:
    from lazyagent.engine.claims import moved_since_spawn

    spawned = engine.overlay.spawned
    paths: dict[str, list[str]] = {}
    for path, key in keys.items():
        paths.setdefault(key, []).append(path)
    moved: list[tuple[str, str, dict[str, Any]]] = []
    changed = False
    for key, agents in list(spawned.items()):
        for agent_id, record in list(agents.items()):
            if not isinstance(record, dict):
                continue
            path = record.get("worktree")
            if path is None:
                # From before records named their worktree.
                if len(paths.get(key, ())) == 1:
                    record["worktree"] = paths[key][0]
                    changed = True
                continue
            now = keys.get(path)
            if now == key or (now is None and key not in paths):
                continue
            if now is not None:
                if moved_since_spawn(engine, key, agent_id):
                    record["moved"] = True
                moved.append((now, agent_id, record))
            # Else its worktree is gone and another one has the branch.
            del agents[agent_id]
            changed = True
        if not agents:
            del spawned[key]
    for now, agent_id, record in moved:
        spawned.setdefault(now, {})[agent_id] = record
    return changed


def _reports(engine: Engine, keys: dict[str, str]) -> bool:
    overlay = engine.overlay
    moved = []
    for key, report in list(overlay.reports.items()):
        path = report.get("worktree_path")
        now = keys.get(path)
        if now is None or now == key:
            continue
        if report.get("agent") not in engine.agent_ids(path) and not report.get("needs_user"):
            continue  # a gone agent's note is about the branch it left
        moved.append((now, overlay.take_report(key)))
    for now, taken in moved:
        overlay.put_report(now, taken)
    return bool(moved)


def _briefs(engine: Engine, keys: dict[str, str], prefix: str) -> bool:
    changed = False
    for record in engine.overlay.decisions.values():
        now = keys.get(record.get("worktree_path") or "")
        if now is None or now == record["key"] or not record["key"].startswith(prefix):
            continue
        untold = record["state"] == "answered" and not (
            record.get("answer") or {}).get("delivered_at")
        if record["state"] == "open" or untold:
            record["key"] = now
            changed = True
    return changed
