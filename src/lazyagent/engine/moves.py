"""Moving items between orchestrators (proposal 0015, phase H4).

``hierarchy_move {key | orch_id, to, retarget?, dry_run?}`` gives a work item
a new owner orchestrator, or puts a part under another project. Who may move
what (the proposal's "Moving" table):

- **the user** (no token): any item to any orchestrator; any orchestrator
  but main (a part to another project; a project only under main);
- **main** (its token): the same;
- **a project** (its session's token): only items it or its parts own, to
  itself or one of its parts; never an orchestrator;
- **a part**, and any worker: nothing.

The limits are checked first: a project at its part limit refuses a part.
A project's spawn share is not checked: a move may put a project over it,
the share applies to new spawns only.

The effects of a move, in one call (nothing changes if the move is refused):

1. The **owner** changes. The item's open briefs and questions routed to an
   orchestrator re-route to the new owner's first responder (the nearest
   running orchestrator on its chain): the old holder's wake line goes and
   the timeline says ``moved to <new>``. With no responder there (or every
   one capped), the brief goes to the user, with the same note.
2. A **hold** on the item by an orchestrator of the old owner chain that is
   not on the new chain ends (``hold ended: moved to <new>``). Who spawned
   the worker is kept (history); its next finished turn is held for the
   new owner chain, not its spawner (claims.py, ``auto_hold``).
3. A **base mismatch** (the item's open PR targets the default branch and
   the new project has a base branch, or it targets a base the new owner
   does not use) is never fixed here: the result reports it, and with
   ``retarget`` the new owner's orchestrator gets a letter asking it to tell
   the worker to retarget (the user, when none runs).
4. A **part** moves with its subtree (its items stay its own) and its folder
   moves under the new project's folder (``<project>/parts/<part-id>``).
5. Each move is one line on the item's timeline, one line in the Decisions
   of both orchestrators' notes (a project's or part's NOTES.md in its
   folder; main's session notes), and one ``hierarchy.changed`` event.

``dry_run`` checks and reports the effects without changing anything (the
move dialog's preview).
"""

from __future__ import annotations

import logging
import os
import shutil
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from lazyagent.engine import hierarchy as hierarchy_mod
from lazyagent.engine.events import HIERARCHY_CHANGED
from lazyagent.engine.hierarchy import MAIN, USER, HierarchyError

if TYPE_CHECKING:
    from lazyagent.engine.engine import Engine

log = logging.getLogger(__name__)

NOTE_CHARS = 200


def changed(engine: Engine, change: str, **data: Any) -> None:
    """Emit ``hierarchy.changed {change, ...}``: ``created``, ``moved``,
    ``retired`` (an orchestrator) or ``item_moved``."""
    engine.events.emit(HIERARCHY_CHANGED, {"change": change, **data})


def _label(orch_id: str) -> str:
    return "main" if orch_id == MAIN else orch_id


def _default_branch(engine: Engine) -> str:
    from lazyagent.models import default_base

    return default_base(engine.config.default_branch, engine.worktrees)


def base_of(engine: Engine, orch_id: str) -> str:
    """The branch PRs of ``orch_id``'s items target: its project's base
    branch (a real project, or a part of one), else the default branch."""
    hierarchy = engine.hierarchy
    project = hierarchy.project_of(orch_id)
    record = hierarchy.get(project) if project is not None else None
    if record is not None and record.kind == "project" and record.base_branch:
        return record.base_branch
    return _default_branch(engine)


def mismatch(engine: Engine, key: str, to: str) -> dict[str, Any] | None:
    """The base mismatch of moving ``key`` to ``to``: its open PR's base is
    not the branch ``to``'s items target. None without an open PR."""
    path = engine.status.path_of(key)
    pr = engine.get_pr_info(path) if path is not None else None
    if pr is None or pr.state.upper() != "OPEN" or not pr.base_ref:
        return None
    want = base_of(engine, to)
    if pr.base_ref == want:
        return None
    return {"pr": pr.number, "base": pr.base_ref, "want": want, "url": pr.url or None}


def check_caller(engine: Engine, role: str, slot: tuple[str, str] | None) -> str:
    """Who moves: ``user``, ``main`` or a project's id. A part, a worker,
    or a token whose agent is gone is refused."""
    from lazyagent.engine.methods import AGENT_BY, ORCHESTRATOR_BY

    if role == ORCHESTRATOR_BY:
        return MAIN
    project = hierarchy_mod.slot_orchestrator(slot)
    if project is not None:
        record = engine.hierarchy.get(project)
        if record is not None and record.level == "part":
            raise ValueError(f"orch:{project} is a part: parts move nothing")
        return project
    if role == AGENT_BY:
        raise ValueError("Only the user or an orchestrator moves items")
    return USER


def _what(params: dict) -> tuple[str, str | None]:
    """``(what, key)``: the item key or ``orch:<id>`` to move."""
    key = params.get("key")
    orch_id = params.get("orch_id")
    if (key is None) == (orch_id is None):
        raise ValueError("Give one of key (a work item) or orch_id (an orchestrator)")
    if key is not None:
        if not isinstance(key, str) or not key:
            raise ValueError("key must be a work item key")
        return key, key
    if not isinstance(orch_id, str) or not orch_id:
        raise ValueError("orch_id must be an orchestrator id")
    return hierarchy_mod.ref(hierarchy_mod.parse_ref(orch_id) or orch_id), None


def _open_routed(engine: Engine, key: str) -> list[dict[str, Any]]:
    return [r for r in engine.overlay.decisions.values()
            if r.get("key") == key and r["state"] == "open"
            and r.get("holder") == "orchestrator"]


def _open_briefs(engine: Engine, key: str) -> list[dict[str, Any]]:
    return [r for r in engine.overlay.decisions.values()
            if r.get("key") == key and r["state"] == "open"]


def _hold_holder(engine: Engine, key: str) -> str | None:
    """The orchestrator holding ``key`` (a hold, not the user's pass):
    main or a project's id; None for no hold, or an agent's."""
    hold = engine.claims.holds.get(key)
    if hold is None:
        return None
    if hold.holder == "orchestrator":
        return MAIN
    return hierarchy_mod.parse_ref(hold.holder)


def move(engine: Engine, params: dict, *, role: str,
         slot: tuple[str, str] | None) -> dict[str, Any]:
    """``hierarchy_move``: see the module doc."""
    if not hierarchy_mod.enabled(engine):
        raise ValueError("Moving items needs [hierarchy] enabled in .lazyagent.toml")
    by = check_caller(engine, role, slot)
    what, key = _what(params)
    to = params.get("to")
    if not isinstance(to, str) or not to:
        raise ValueError("to is required: the orchestrator to move it to (orch:<id> or <id>)")
    retarget = params.get("retarget", False)
    dry_run = params.get("dry_run", False)
    if not isinstance(retarget, bool) or not isinstance(dry_run, bool):
        raise ValueError("retarget and dry_run are booleans")
    note = params.get("note", "")
    if not isinstance(note, str):
        raise ValueError("note must be a string")
    note = " ".join(note.split())[:NOTE_CHARS]
    hierarchy = engine.hierarchy
    if key is not None and engine.status.row(key) is None and key not in hierarchy.owners:
        raise ValueError(f"No work item {key!r}")
    project_id = hierarchy_mod._project_of(engine, key) if key is not None else None
    mover = by if by == USER else hierarchy_mod.ref(by)
    ok, reason = hierarchy.can_move(mover, what, to, project_id)
    if not ok:
        raise ValueError(f"Cannot move {what} to {to}: {reason}")
    dest = hierarchy.get(to)
    assert dest is not None
    if key is not None:
        return _move_item(engine, key, dest.id, by=by, mover=mover, project_id=project_id,
                          retarget=retarget, dry_run=dry_run, note=note)
    return _move_part(engine, what, dest.id, by=by, mover=mover, dry_run=dry_run, note=note)


def _move_item(engine: Engine, key: str, to: str, *, by: str, mover: str,
               project_id: str | None, retarget: bool, dry_run: bool,
               note: str) -> dict[str, Any]:
    hierarchy = engine.hierarchy
    before = hierarchy.owner_id(key, project_id)
    base = mismatch(engine, key, to)
    result: dict[str, Any] = {
        "what": key, "kind": "item", "from": before, "to": to, "dry_run": dry_run,
        "noop": before == to, "rerouted": [], "holds_ended": [],
        "base_mismatch": base, "retarget": None,
        "open_briefs": [r["id"] for r in _open_briefs(engine, key)],
    }
    if before == to:
        return result
    old_chain = hierarchy.chain(key, project_id)
    if dry_run:
        # What would move: the routed briefs, and a hold of the old chain.
        result["rerouted"] = [{"id": r["id"], "from": _routed_holder(r), "to": None}
                              for r in _open_routed(engine, key)]
        holder = _hold_holder(engine, key)
        if holder is not None and holder in old_chain and holder not in hierarchy.chain(
                hierarchy_mod.ref(to)):
            result["holds_ended"] = [{"holder": holder}]
        return result
    now = engine.status.clock()
    entry = hierarchy.move(mover, key, to, project_id, note=note)
    new_chain = hierarchy.chain(key, project_id)
    actor = _actor(by)
    moved_to = f"moved to {_label(to)}"
    text = f"moved from {_label(before)} to {_label(to)}"
    engine.overlay.add(key, "move", actor, f"{text}: {note}" if note else text)
    # 1. Routed briefs re-route to the new owner's first responder.
    responder = engine.first_responder
    for record in _open_routed(engine, key):
        was = _routed_holder(record)
        now_holder = responder.reroute(record, now, moved_to)
        result["rerouted"].append({"id": record["id"], "from": was, "to": now_holder})
    # 2. A hold of the old chain, not on the new one, ends.
    holder = _hold_holder(engine, key)
    if holder is not None and holder in old_chain and holder not in new_chain:
        engine.claims.end_hold(key, moved_to)
        result["holds_ended"].append({"holder": holder})
    # 3. A base mismatch is reported; with retarget, the new owner is told.
    if base is not None and retarget:
        result["retarget"] = _retarget(engine, key, to, base)
    # 5. Both notes, the event.
    line = f"{_date(now)} · {key} {text}" + (f": {note}" if note else "")
    for oid in dict.fromkeys((before, to)):
        _note(engine, oid, line, actor)
    changed(engine, "item_moved", key=key, **{"from": before}, to=to, by=actor, at=entry["at"])
    engine.status.by(key, actor)
    engine.status.mark_dirty()
    return result


def _move_part(engine: Engine, what: str, to: str, *, by: str, mover: str,
               dry_run: bool, note: str) -> dict[str, Any]:
    hierarchy = engine.hierarchy
    part_id = hierarchy_mod.parse_ref(what)
    assert part_id is not None
    record = hierarchy.get(part_id)
    assert record is not None
    before = record.parent or MAIN
    result: dict[str, Any] = {
        "what": what, "kind": record.level, "from": before, "to": to, "dry_run": dry_run,
        "noop": before == to, "rerouted": [], "holds_ended": [], "base_mismatch": None,
        "retarget": None, "open_briefs": [], "subtree": hierarchy.subtree(part_id),
    }
    if before == to or dry_run:
        return result
    entry = hierarchy.move(mover, what, to, note=note)
    # 4. Its folder goes under the new project's.
    folder = _move_folder(engine, part_id, to)
    if folder is not None:
        result["folder"] = folder
    actor = _actor(by)
    now = engine.status.clock()
    text = f"orch:{part_id} moved from {_label(before)} to {_label(to)}"
    line = f"{_date(now)} · {text}" + (f": {note}" if note else "")
    for oid in dict.fromkeys((before, to, part_id)):
        _note(engine, oid, line, actor)
    changed(engine, "moved", id=part_id, **{"from": before}, to=to, by=actor, at=entry["at"])
    engine.status.mark_dirty()
    return result


def _move_folder(engine: Engine, part_id: str, to: str) -> str | None:
    """Move a part's folder to ``<to's folder>/parts/<part_id>``; its new
    path, or None when either folder is unknown (nothing moved)."""
    hierarchy = engine.hierarchy
    record = hierarchy.get(part_id)
    dest = hierarchy.get(to)
    if record is None or dest is None or not record.folder or not dest.folder:
        return None
    src = Path(record.folder)
    target = Path(dest.folder) / "parts" / part_id
    if not src.is_dir() or src == target:
        return None
    try:
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if target.exists():
            raise OSError(f"{target} exists")
        # A rename keeps a running session's working directory.
        try:
            os.rename(src, target)
        except OSError:
            shutil.move(str(src), str(target))
    except OSError as e:
        log.warning("part %s: its folder stays in %s: %s", part_id, src, e)
        return None
    hierarchy.update(part_id, folder=str(target))
    return str(target)


def _routed_holder(record: dict[str, Any]) -> str:
    return (record.get("routed") or {}).get("holder_id") or MAIN


def _actor(by: str) -> str:
    if by == USER:
        return "user"
    return "orchestrator" if by == MAIN else hierarchy_mod.ref(by)


def _date(now: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(now))


def _retarget(engine: Engine, key: str, to: str, base: dict[str, Any]) -> dict[str, Any]:
    """Ask the new owner's orchestrator (the nearest running one on its
    chain) to tell the worker to retarget its PR. Never done by the engine
    itself."""
    text = (f"Item {key} moved to you: its PR #{base['pr']} targets {base['base']}, but "
            f"your items target {base['want']}. Tell its worker to retarget the PR "
            f"(gh pr edit {base['pr']} --base {base['want']}) if that is right; "
            "the engine changes nothing on its own.")
    responders = hierarchy_mod.responders(engine, key)
    if not responders:
        engine.overlay.add(key, "move", "engine",
                           f"retarget to {base['want']} asked: no orchestrator runs, it is yours")
        return {"sent_to": "user", "text": text}
    oid = responders[0]
    mailbox = engine.first_responder.mailbox
    mailbox.post((hierarchy_mod.session_key(oid), ""), text, tag=f"retarget:{key}", key=key)
    mailbox.flush()
    engine.overlay.add(key, "move", "engine",
                       f"asked {hierarchy_mod.label(engine, oid)} to retarget the PR "
                       f"to {base['want']}")
    return {"sent_to": oid, "text": text}


def _note(engine: Engine, orch_id: str, line: str, by: str) -> None:
    """A line in ``orch_id``'s Decisions: its folder's NOTES.md, or main's
    session notes. Notes are a convenience: never fail the move."""
    try:
        if orch_id == MAIN:
            _main_note(engine, line, by)
            return
        record = engine.hierarchy.get(orch_id)
        if record is None or not record.folder:
            return
        append_folder_note(Path(record.folder) / "NOTES.md", "Decisions", line)
    except Exception as e:  # noqa: BLE001
        log.warning("could not log the move in %s's notes: %s", orch_id, e)


def _main_note(engine: Engine, line: str, by: str) -> None:
    from lazyagent.engine.registry import ORCHESTRATOR_KEY

    if engine.notes is None:
        return
    for agent_id in engine.agent_ids(ORCHESTRATOR_KEY):
        notes_id = engine.notes_id(ORCHESTRATOR_KEY, agent_id)
        if notes_id is not None and notes_id in engine.notes:
            engine.notes.append(notes_id, "Decisions", line, by)
            return


def append_folder_note(path: Path, section: str, line: str) -> None:
    """Add ``- line`` at the end of ``## section`` in a folder's NOTES.md
    (the section is added at the end when missing; the file when gone)."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        text = ""
    lines = text.splitlines()
    heading = f"## {section}"
    item = f"- {line}"
    at = next((i for i, x in enumerate(lines) if x.strip().lower() == heading.lower()), None)
    if at is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines += [heading, "", item]
    else:
        end = next((i for i in range(at + 1, len(lines)) if lines[i].startswith("## ")),
                   len(lines))
        # After the section's last non-blank line.
        last = end
        while last > at + 1 and not lines[last - 1].strip():
            last -= 1
        insert = [item] if last > at + 1 else ["", item]
        if end == last and end < len(lines):
            insert.append("")
        lines[last:last] = insert
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


__all__ = ["HIERARCHY_CHANGED", "HierarchyError", "append_folder_note", "base_of",
           "changed", "check_caller", "mismatch", "move"]
