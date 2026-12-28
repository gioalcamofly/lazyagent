"""Retiring a project or part orchestrator (proposal 0015, "Lifetime and
restore").

``orchestrator_retire {id, items_to?, dry_run?, note?}`` ends a project or a
part. Its work goes on, owned by another orchestrator. Who may
(:func:`check_caller`):

- **the user** (no token): any orchestrator but main;
- **a project** (its session's token): its own parts;
- **main** (its token): it **proposes** (:func:`_propose`): the user gets a
  decision brief, and the orchestrator is retired when they accept it.
  :func:`main_retires_directly` is the one place that says so;
- **a part** and any worker: nothing.

What happens, in one call (nothing changes if it is refused):

1. **Its open items move** to ``items_to`` (an active orchestrator, not
   itself nor below it), by default its parent: main for a project, its
   project for a part. Each one is a move (moves.py): the owner is stored,
   its routed briefs and questions re-route to the new owner's first
   responder, a hold of the old chain ends, and the timeline, the notes and
   the moves log say so. A pass is main's, and stays. The owner stored for a
   closed item (no row, or done) moves too, in the store and the moves log
   only.
2. **Its parts retire with it**, their items going to the same place: a part
   never outlives its project. The dry run lists them.
3. **Its session stops**; its notes are kept (as ended notes), and it is not
   restorable any more. A subagent part has no session: its definition in
   the project's folder is renamed (``<part>.md.retired``), so the project
   runs it no more.
4. **The record stays**, ``state: "retired"``: it frees its place under
   ``max_projects`` / ``max_parts_per_project`` and its colour. Its id is not
   reused (``orchestrator_create`` refuses it and says why): its folder is
   kept, with its files.
5. **Its own open questions to the user close** (``own_briefs``, its parts'
   too): nobody is left to act on the answer.
6. One ``hierarchy.changed {change: "retired"}`` per orchestrator retired,
   parts first, and a line to the new owner's session if it runs.

It never deletes a branch, a worktree or a folder, and never stops an agent
in a worktree: those go with their items, the project worker included.
Nothing here needs the worktrees to exist, so a project whose worker's
worktree is gone retires as any other. Retiring it again is a no-op.

``dry_run`` reports all of it without changing anything.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from lazyagent.engine import hierarchy as hierarchy_mod
from lazyagent.engine import moves
from lazyagent.engine.hierarchy import MAIN, SUBAGENT, USER, Orchestrator, ref, session_key

if TYPE_CHECKING:
    from lazyagent.engine.engine import Engine

log = logging.getLogger(__name__)

DIRECT = "direct"
PROPOSE = "propose"
# The proposal's options (decisions.py, source "retire").
ACCEPT, KEEP = "A", "B"


# --- Who may ---


def main_retires_directly(engine: Engine, record: Orchestrator) -> bool:
    """Whether main's token may retire ``record`` itself. No: it proposes,
    and the user confirms."""
    return False


def check_caller(engine: Engine, record: Orchestrator, role: str,
                 slot: tuple[str, str] | None) -> tuple[str, str]:
    """``(by, how)``: who retires (``user``, ``main`` or a project's id) and
    whether it does (:data:`DIRECT`) or only proposes (:data:`PROPOSE`)."""
    from lazyagent.engine.methods import AGENT_BY, ORCHESTRATOR_BY

    if role == ORCHESTRATOR_BY:
        return MAIN, DIRECT if main_retires_directly(engine, record) else PROPOSE
    acting = hierarchy_mod.slot_orchestrator(slot)
    if acting is not None:
        caller = engine.hierarchy.get(acting)
        if caller is None or caller.level != "project":
            raise ValueError(f"orch:{acting} is a part: parts retire nothing")
        if record.level != "part" or record.parent != acting:
            raise ValueError(f"orch:{acting} retires only its own parts, not {record.id!r}")
        return acting, DIRECT
    if role == AGENT_BY:
        raise ValueError("Only the user or an orchestrator retires an orchestrator")
    return USER, DIRECT


# --- The method ---


def retire(engine: Engine, params: dict, *, role: str,
           slot: tuple[str, str] | None) -> dict[str, Any]:
    """``orchestrator_retire``: see the module doc."""
    if not hierarchy_mod.enabled(engine):
        raise ValueError("Retiring an orchestrator needs [hierarchy] enabled in .lazyagent.toml")
    orch_id, items_to = params.get("id"), params.get("items_to")
    if not isinstance(orch_id, str) or not orch_id:
        raise ValueError("id is required: the orchestrator to retire (orch:<id> or <id>)")
    if items_to is not None and (not isinstance(items_to, str) or not items_to):
        raise ValueError("items_to must be an orchestrator (orch:<id> or <id>)")
    dry_run = params.get("dry_run", False)
    if not isinstance(dry_run, bool):
        raise ValueError("dry_run is a boolean")
    note = params.get("note", "")
    if not isinstance(note, str):
        raise ValueError("note must be a string")
    note = " ".join(note.split())[:moves.NOTE_CHARS]
    record = _record(engine, orch_id)
    by, how = check_caller(engine, record, role, slot)
    if not record.active:
        return _already(engine, record, dry_run)
    dest = _destination(engine, record, items_to, by)
    if dry_run:
        return _plan(engine, record, dest, by)
    if how == PROPOSE:
        return _propose(engine, record, dest, note)
    return _apply(engine, record, dest, by=by, note=note)


def _record(engine: Engine, orch_id: str) -> Orchestrator:
    record = engine.hierarchy.get(orch_id)
    if record is None:
        known = sorted(r.id for r in engine.hierarchy.records.values()
                       if r.active and r.id != MAIN)
        raise ValueError(f"No orchestrator {orch_id!r} (active: {', '.join(known) or 'none'})")
    if record.id == MAIN:
        raise ValueError("main is never retired")
    return record


def _destination(engine: Engine, record: Orchestrator, items_to: str | None,
                 by: str) -> Orchestrator:
    hierarchy = engine.hierarchy
    dest = hierarchy.get(items_to if items_to is not None else record.parent or MAIN)
    if dest is None:
        raise ValueError(f"items_to: no orchestrator {items_to!r}")
    if not dest.active:
        raise ValueError(f"items_to: orchestrator {dest.id!r} is retired")
    if dest.id in hierarchy.subtree(record.id):
        raise ValueError(f"items_to: {dest.id!r} is retired with {record.id!r}: choose another")
    if by not in (USER, MAIN) and dest.id not in hierarchy.subtree(by):
        raise ValueError(f"items_to: orch:{by} moves items only within its own subtree")
    return dest


def _empty(record: Orchestrator, dry_run: bool) -> dict[str, Any]:
    return {
        "id": record.id, "level": record.level, "title": record.title, "outcome": "retired",
        "dry_run": dry_run, "items_to": None, "retired": [], "items": [], "closed_items": 0,
        "rerouted": [], "open_briefs": [], "own_briefs": [], "holds_ended": [], "passes": [], "sessions": [],
        "workers": [], "folder": record.folder, "worker_path": record.worker_path,
        "decision_id": None,
    }


def _already(engine: Engine, record: Orchestrator, dry_run: bool) -> dict[str, Any]:
    # An end that was cut short (a crash) is finished here.
    if not dry_run:
        engine.drop_restorable_orchestrator(record.id)
    return {**_empty(record, dry_run), "outcome": "already_retired"}


def _items(engine: Engine, nodes: list[str]) -> tuple[list[str], list[str]]:
    """The items ``nodes`` own: the open ones, and the closed ones (done, or
    with no row left) whose owner is still stored."""
    rows = engine.status.fresh()
    open_items, closed = [], []
    for key in dict.fromkeys([*engine.hierarchy.owners, *rows]):
        if hierarchy_mod.owner_of(engine, key) not in nodes:
            continue
        row = rows.get(key)
        (open_items if row is not None and row["ball"] != "done" else closed).append(key)
    return sorted(open_items), sorted(closed)


def _restorable(engine: Engine, orch_id: str) -> int:
    return len(engine.restorable_orchestrator(orch_id))


def _new_holder(engine: Engine, key: str, dest: str) -> str | None:
    """Who a routed brief of ``key`` would go to under ``dest``: its nearest
    running orchestrator that is not capped; None: the user."""
    now = engine.status.clock()
    for record in engine.hierarchy.ancestors(dest):
        if hierarchy_mod.alive(engine, record.id) \
                and engine.first_responder.capped(key, now, record.id) is None:
            return record.id
    return None


def _stray_briefs(engine: Engine, nodes: list[str], keys: list[str]) -> list[dict[str, Any]]:
    """Open briefs one of ``nodes`` holds on an item that is not among
    ``keys`` (it changed owner since)."""
    return [r for r in engine.overlay.decisions.values()
            if r["state"] == "open" and r.get("holder") == "orchestrator"
            and r["key"] not in keys and moves._routed_holder(r) in nodes]


def _stray_holds(engine: Engine, nodes: list[str], keys: list[str]) -> list[tuple[str, str]]:
    return [(key, holder) for key in sorted(engine.claims.holds) if key not in keys
            and (holder := moves._hold_holder(engine, key)) in nodes]


def _plan(engine: Engine, record: Orchestrator, dest: Orchestrator, by: str) -> dict[str, Any]:
    """What retiring ``record`` would do."""
    hierarchy = engine.hierarchy
    nodes = hierarchy.subtree(record.id)
    open_items, closed = _items(engine, nodes)
    mover = by if by == USER else ref(by)
    out = _empty(record, True)
    out.update(items_to=dest.id, retired=nodes[::-1], closed_items=len(closed))
    for key in open_items:
        moved = moves._move_item(
            engine, key, dest.id, by=by, mover=mover, retarget=False, dry_run=True, note="",
            project_id=hierarchy_mod._project_of(engine, key))
        for brief in moved["rerouted"]:
            brief["to"] = _new_holder(engine, key, dest.id)
        _collect(out, key, moved)
    for brief in _stray_briefs(engine, nodes, open_items):
        out["rerouted"].append({"id": brief["id"], "key": brief["key"],
                                "from": moves._routed_holder(brief),
                                "to": _new_holder(engine, brief["key"],
                                                  hierarchy_mod.owner_of(engine, brief["key"]))})
    out["holds_ended"] += [{"key": k, "holder": h}
                           for k, h in _stray_holds(engine, nodes, open_items)]
    out["own_briefs"] = [r["id"] for r in engine.decisions.own_open(nodes)]
    out["passes"] = [k for k in open_items if k in engine.claims.active]
    for oid in nodes[::-1]:
        out["sessions"].append({
            "id": oid, "running": engine.has_agent(session_key(oid)),
            "restorable": _restorable(engine, oid),
            "subagent": getattr(hierarchy.get(oid), "mode", None) == SUBAGENT,
        })
    for key in open_items:
        path = engine.status.path_of(key)
        for agent_id in engine.worker_ids(path) if path is not None else ():
            out["workers"].append({"key": key, "worktree_path": path, "agent_id": agent_id})
    return out


def _collect(out: dict[str, Any], key: str, moved: dict[str, Any]) -> None:
    out["items"].append({"key": key, "from": moved["from"],
                         "base_mismatch": moved["base_mismatch"]})
    out["rerouted"] += [{"key": key, **b} for b in moved["rerouted"]]
    out["holds_ended"] += [{"key": key, **h} for h in moved["holds_ended"]]
    out["open_briefs"] += moved["open_briefs"]


def _apply(engine: Engine, record: Orchestrator, dest: Orchestrator, *, by: str,
           note: str = "", proposal: str | None = None) -> dict[str, Any]:
    hierarchy = engine.hierarchy
    out = _plan(engine, record, dest, by)
    nodes = hierarchy.subtree(record.id)
    open_items, closed = _items(engine, nodes)
    mover = by if by == USER else ref(by)
    actor = moves._actor(by)
    now = engine.status.clock()
    why = f"orch:{record.id} retired"
    move_note = f"{why}: {note}" if note else why
    # 1. The items.
    out.update(dry_run=False, items=[], rerouted=[], holds_ended=[], open_briefs=[])
    for key in open_items:
        _collect(out, key, moves._move_item(
            engine, key, dest.id, by=by, mover=mover, retarget=False, dry_run=False,
            note=move_note, project_id=hierarchy_mod._project_of(engine, key)))
    for key in closed:
        # No row to say it on: a timeline step would bring one back.
        hierarchy.move(mover, key, dest.id, hierarchy_mod._project_of(engine, key),
                       note=move_note)
    for key, holder in _stray_holds(engine, nodes, open_items):
        engine.claims.end_hold(key, why)
        out["holds_ended"].append({"key": key, "holder": holder})
    strays = _stray_briefs(engine, nodes, open_items)
    # 2-4. Its parts, then itself.
    for oid in out["retired"]:
        _end(engine, oid, actor)
    for brief in strays:
        was = moves._routed_holder(brief)
        out["rerouted"].append({"id": brief["id"], "key": brief["key"], "from": was,
                                "to": engine.first_responder.reroute(brief, now, why)})
    # 5. Its own questions.
    for brief in engine.decisions.own_open(nodes):
        engine.decisions.close(brief, "expired", now, actor, f"expired: {why}")
    # 6. The notes, the open proposals about them, the events, the new owner.
    text = f"{why} by {actor}; its items ({len(open_items)} open) go to {moves._label(dest.id)}"
    line = f"{moves._date(now)} · {text}" + (f": {note}" if note else "")
    for oid in dict.fromkeys((record.id, record.parent or MAIN, dest.id)):
        moves._note(engine, oid, line, actor)
    for brief in list(engine.decisions.store.values()):
        about = brief.get("retire") or {}
        if brief["state"] == "open" and brief["id"] != proposal and about.get("id") in nodes:
            engine.decisions.close(brief, "resolved", now, actor, why)
    for oid in out["retired"]:
        node = hierarchy.get(oid)
        moves.changed(engine, "retired", id=oid, to=dest.id, by=actor, at=now,
                      **{"from": (node.parent if node is not None else None) or MAIN})
    _tell(engine, record, dest, by, open_items, actor)
    engine.status.mark_dirty()
    return out


def _end(engine: Engine, orch_id: str, actor: str) -> None:
    """Stop ``orch_id``'s session, its notes kept, and mark it retired."""
    key = session_key(orch_id)
    for agent_id in list(engine.agent_ids(key)):
        engine.stop_agent(key, agent_id, notes="keep", by=actor)
    record = engine.hierarchy.update(orch_id, state="retired")
    engine.drop_restorable_orchestrator(orch_id)
    if record.mode == SUBAGENT:
        _disable_subagent(engine, record)


def _disable_subagent(engine: Engine, record: Orchestrator) -> None:
    project = engine.hierarchy.get(record.parent or "")
    if project is None or not project.folder:
        return
    path = Path(project.folder) / ".claude" / "agents" / f"{record.id.rsplit('.', 1)[-1]}.md"
    try:
        os.replace(path, path.with_name(path.name + ".retired"))
    except FileNotFoundError:
        pass
    except OSError as e:
        log.warning("part %s: its subagent file stays: %s", record.id, e)


def _tell(engine: Engine, record: Orchestrator, dest: Orchestrator, by: str,
          keys: list[str], actor: str) -> None:
    """Tell the new owner's session, and a retired part's project."""
    mailbox = engine.first_responder.mailbox
    told = dict.fromkeys((dest.id, record.parent or MAIN))
    for oid in told:
        if oid == by or not hierarchy_mod.alive(engine, oid):
            continue
        text = f"orch:{record.id} ({record.title}) was retired by {actor}."
        if oid == dest.id and keys:
            text += f" Its open items are yours now: {', '.join(keys)}."
        mailbox.post((session_key(oid), ""), text, tag=f"retired:{record.id}:{oid}")
    mailbox.flush()


# --- Main's proposal ---


def _propose(engine: Engine, record: Orchestrator, dest: Orchestrator,
             note: str) -> dict[str, Any]:
    """Main's token: a decision brief for the user. The same proposal again
    is the open one; with another ``items_to`` it replaces it."""
    plan = _plan(engine, record, dest, MAIN)
    now = engine.status.clock()
    about = {"id": record.id, "items_to": dest.id}
    decisions = engine.decisions
    old = [r for r in decisions.store.values()
           if r["state"] == "open" and (r.get("retire") or {}).get("id") == record.id]
    brief = next((r for r in old if r["retire"] == about), None)
    if brief is None:
        brief = decisions.retire_brief(
            key=ref(record.id), about=about, now=now,
            question=f"Retire the {record.level} \"{record.title}\" (orch:{record.id})?",
            tried=(f"Why: {note}\n" if note else "") + summary(plan),
            accept=f"its open items go to {moves._label(dest.id)}; its session stops; "
                   "nothing is deleted",
        )
        for r in old:
            decisions.close(r, "superseded", now, "orchestrator", f"replaced by {brief['id']}")
    return {**plan, "dry_run": False, "outcome": "proposed", "decision_id": brief["id"]}


def answered(engine: Engine, brief: dict[str, Any], choice: str) -> None:
    """The user answers a proposal (called before the answer is recorded, so
    a refusal leaves the brief open): accepting retires the orchestrator."""
    about = brief.get("retire")
    if not isinstance(about, dict) or choice != ACCEPT:
        return
    if not hierarchy_mod.enabled(engine):
        raise ValueError("Retiring an orchestrator needs [hierarchy] enabled in .lazyagent.toml")
    record = _record(engine, about["id"])
    if record.active:
        dest = _destination(engine, record, about["items_to"], USER)
        _apply(engine, record, dest, by=USER, proposal=brief["id"])


def _count(n: int, what: str) -> str:
    return f"{n} {what}{'' if n == 1 else 's'}"


def summary(plan: dict[str, Any]) -> str:
    """The dry run in a few lines (the proposal's brief, the CLI)."""
    to = moves._label(plan["items_to"])
    keys = [i["key"] for i in plan["items"]]
    lines = [_count(len(keys), "open item") + f" to {to}" + (f": {', '.join(keys)}" if keys else "")]
    parts = [p for p in plan["retired"] if p != plan["id"]]
    if parts:
        lines.append(f"Parts retired with it: {', '.join(parts)}")
    if plan["rerouted"]:
        lines.append("Briefs re-routed: " + ", ".join(
            f"{b['id']} to {'you' if b['to'] is None else moves._label(b['to'])}"
            for b in plan["rerouted"]))
    if plan.get("own_briefs"):
        lines.append(f"Its own questions to you close: {', '.join(plan['own_briefs'])}")
    if plan["holds_ended"]:
        lines.append("Holds ended: " + ", ".join(h["key"] for h in plan["holds_ended"]))
    if plan["passes"]:
        lines.append("Still passed to main: " + ", ".join(plan["passes"]))
    off_base = [i for i in plan["items"] if i["base_mismatch"]]
    if off_base:
        lines.append("PRs on another base than the new owner's (not changed): " + ", ".join(
            f"#{i['base_mismatch']['pr']} on {i['base_mismatch']['base']}" for i in off_base))
    running = [s["id"] for s in plan["sessions"] if s["running"]]
    lines.append(f"Sessions stopped, notes kept: {', '.join(running)}" if running
                 else "No session running")
    if plan["workers"]:
        lines.append(_count(len(plan["workers"]), "worker") + " keep running")
    if plan["folder"]:
        lines.append(f"Folder kept: {plan['folder']}")
    return "\n".join(lines)


__all__ = ["ACCEPT", "KEEP", "answered", "check_caller", "main_retires_directly", "retire",
           "summary"]
