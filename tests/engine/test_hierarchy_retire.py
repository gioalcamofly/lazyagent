"""Retiring a project or a part (proposal 0015, engine/retire.py): who may,
where the items, briefs, holds and passes go, the session and its notes, a
worktree that is gone, parts, main's proposal, ids, and a restart."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lazyagent.engine import retire as retire_mod
from lazyagent.engine.hierarchy import MAIN, Hierarchy, session_key
from lazyagent.engine.manifest import Entry
from lazyagent.engine.methods import EngineMethods
from lazyagent.engine.notes import ORPHAN, NotesStore
from lazyagent.engine.registry import ORCHESTRATOR_KEY
from lazyagent.models import AgentStatus
from tests.engine.fakes import make_engine, no_pty, worktree
from tests.engine.test_hierarchy_move import _events, _folders, _pr
from tests.engine.test_hierarchy_routing import (
    BILLING_KEY,
    DOCS_KEY,
    FEAT,
    FEAT_KEY,
    FIX,
    FIX_KEY,
    NOW,
    Config,
    _agent,
    _ask,
    _billing,
    _config,
    _docs,
    _engine,
    _letters,
    _main,
)

pytestmark = pytest.mark.asyncio

API = "billing.api"
API_KEY = session_key(API)


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


def _retire(engine, **params):
    return EngineMethods(engine).orchestrator_retire({"id": "billing", **params})


def _part(engine, item=FIX_KEY):
    """The part billing.api, owning ``item``."""
    engine.hierarchy.create(API, level="part", parent="billing", title="API")
    if item is not None:
        engine.hierarchy.own(item, API, "orch:billing")


def _steps(engine, key):
    return [e["text"] for e in engine.overlay.timeline.get(key, ())]


# --- Items --------------------------------------------------------------------


async def test_its_items_move_to_main_and_the_move_is_recorded(tmp_path):
    engine, _ = _engine()
    _folders(engine, tmp_path)
    _billing(engine)
    out = await _retire(engine, note="the epic is closed")
    assert (out["outcome"], out["items_to"], out["retired"]) == ("retired", MAIN, ["billing"])
    assert out["items"] == [{"key": FEAT_KEY, "from": "billing", "base_mismatch": None}]
    store = engine.hierarchy
    # Stored, not a fallback through the retired owner.
    assert (store.owners[FEAT_KEY]["owner"], store.owners[FEAT_KEY]["how"]) == (MAIN, "moved")
    assert store.moves[-1]["what"] == FEAT_KEY and store.moves[-1]["to"] == MAIN
    assert "moved from billing to main: orch:billing retired: the epic is closed" in _steps(
        engine, FEAT_KEY)
    assert store.get("billing").state == "retired"
    folder = tmp_path / "projects" / "billing"
    assert folder.is_dir()
    assert "orch:billing retired by user; its items (1 open) go to main: the epic is closed" in (
        folder / "NOTES.md").read_text()
    assert _events(engine)[-1] == {"change": "retired", "id": "billing", "from": MAIN,
                                   "to": MAIN, "by": "user", "at": NOW}
    # Another project's items are left alone.
    assert store.owner_id(DOCS_KEY) == "docs"


async def test_items_to_another_project_and_the_places_it_refuses():
    engine, _ = _engine()
    _part(engine)
    for bad, why in (("billing", "is retired with"), (API, "is retired with"),
                     ("nope", "no orchestrator 'nope'")):
        with pytest.raises(ValueError, match=why):
            await _retire(engine, items_to=bad)
    engine.hierarchy.create("old", level="project", title="Old")
    engine.hierarchy.update("old", state="retired")
    with pytest.raises(ValueError, match="'old' is retired"):
        await _retire(engine, items_to="old")
    assert engine.hierarchy.get("billing").active and not engine.hierarchy.moves
    out = await _retire(engine, items_to="orch:docs")
    assert out["items_to"] == "docs"
    assert engine.hierarchy.owner_id(FEAT_KEY) == "docs" == engine.hierarchy.owner_id(FIX_KEY)


async def test_no_items_and_no_session():
    engine, _ = _engine()
    engine.hierarchy.create("empty", level="project", title="Empty")
    out = await _retire(engine, id="orch:empty")
    assert (out["outcome"], out["items"], out["workers"]) == ("retired", [], [])
    assert out["sessions"] == [
        {"id": "empty", "running": False, "restorable": 0, "subagent": False}]
    assert not engine.hierarchy.get("empty").active


async def test_a_worker_worktree_that_is_gone_from_disk():
    """The worker's worktree was removed: nothing needs it, and the owner
    stored for its item moves without bringing back a row for it."""
    engine, _ = _engine()
    gone = "repo:billing-rework"
    engine.hierarchy.update("billing", kind="project", base_branch="billing-rework",
                            worker_path="/tmp/gone/repo-billing-rework")
    engine.hierarchy.own(gone, "billing", "user")
    plan = await _retire(engine, dry_run=True)
    assert plan["worker_path"] == "/tmp/gone/repo-billing-rework"
    assert [i["key"] for i in plan["items"]] == [FEAT_KEY] and plan["closed_items"] == 1
    out = await _retire(engine)
    assert out["outcome"] == "retired" and out["closed_items"] == 1
    assert engine.hierarchy.owners[gone]["owner"] == MAIN
    assert gone not in engine.overlay.timeline
    assert gone not in {r["key"] for r in engine.status.list(include_done=True)["rows"]}


async def test_a_feeders_item_gets_a_stored_owner():
    engine, _ = _engine()
    facts = engine.status.facts

    def fed(key):
        from dataclasses import replace

        out = facts(key)
        return replace(out, feeder={"project": {"id": "billing"}}) \
            if key == FIX_KEY and out is not None else out

    engine.status.facts = fed
    del engine.hierarchy.owners[FIX_KEY]
    out = await _retire(engine, items_to="docs")
    assert {i["key"] for i in out["items"]} == {FEAT_KEY, FIX_KEY}
    assert engine.hierarchy.owners[FIX_KEY]["owner"] == "docs"


async def test_a_base_mismatch_is_reported():
    engine, _ = _engine()
    engine.hierarchy.update("billing", kind="project", base_branch="billing-rework")
    _pr(engine, FEAT, "billing-rework")
    out = await _retire(engine, dry_run=True)
    assert out["items"][0]["base_mismatch"]["base"] == "billing-rework"
    assert "#47 on billing-rework" in retire_mod.summary(out)


# --- Briefs, questions, holds, passes, workers ---------------------------------


async def test_its_briefs_and_questions_go_to_the_new_owner():
    engine, clock = _engine()
    _main(engine, "running")
    _billing(engine, "running")
    _docs(engine, "running")
    _agent(engine, FEAT, "a1")
    did = (await _ask(engine))["decision"]["id"]
    # A second worker waits at a plain question.
    _agent(engine, FEAT, "a2", "waiting_for_user")
    engine.first_responder.check(clock())
    question = next(r["id"] for r in engine.overlay.decisions.values()
                    if r.get("source") == "question")
    plan = await _retire(engine, items_to="docs", dry_run=True)
    want = [{"key": FEAT_KEY, "id": i, "from": "billing", "to": "docs"} for i in (did, question)]
    assert plan["rerouted"] == want
    assert engine.overlay.decisions[did]["routed"]["holder_id"] == "billing"
    out = await _retire(engine, items_to="docs")
    assert out["rerouted"] == want
    for i in (did, question):
        record = engine.overlay.decisions[i]
        assert (record["state"], record["routed"]["holder_id"]) == ("open", "docs")


async def test_with_no_orchestrator_running_its_brief_is_the_users():
    engine, _ = _engine()
    _billing(engine, "running")
    _agent(engine, FEAT, "a1")
    did = (await _ask(engine))["decision"]["id"]
    assert (await _retire(engine, dry_run=True))["rerouted"][0]["to"] is None
    out = await _retire(engine)
    assert out["rerouted"] == [{"key": FEAT_KEY, "id": did, "from": "billing", "to": None}]
    assert engine.overlay.decisions[did]["holder"] == "user"


async def test_what_it_holds_on_an_item_that_left_it_is_handed_on_too():
    engine, _ = _engine()
    _main(engine, "running")
    _billing(engine, "running")
    _agent(engine, FEAT, "a1")
    did = (await _ask(engine))["decision"]["id"]
    # Its owner changed with no move (nothing re-routed the brief).
    engine.hierarchy.own(FEAT_KEY, "docs", "user")
    out = await _retire(engine)
    assert out["items"] == []
    assert out["rerouted"] == [{"id": did, "key": FEAT_KEY, "from": "billing", "to": MAIN}]
    assert engine.overlay.decisions[did]["routed"]["holder_id"] == MAIN


async def test_its_hold_ends_a_pass_stays_and_workers_keep_running():
    engine, _ = _engine()
    _main(engine)
    _billing(engine)
    _part(engine)
    worker = _agent(engine, FEAT, "a1", "waiting")
    _agent(engine, FIX, "a2", "waiting")
    await EngineMethods(engine).orchestrator_hold(
        {"key": FEAT_KEY, "note": "verifying", "caller": "tok-billing"})
    engine.claims.claim(FIX_KEY)
    out = await _retire(engine)
    assert out["holds_ended"] == [{"key": FEAT_KEY, "holder": "billing"}]
    assert FEAT_KEY not in engine.claims.holds
    assert "hold ended: moved to main" in _steps(engine, FEAT_KEY)
    assert out["passes"] == [FIX_KEY] and FIX_KEY in engine.claims.active
    assert [w["agent_id"] for w in out["workers"]] == ["a1", "a2"]
    assert engine.agent_ids(FEAT) == ["a1"] and engine.agent_ids(FIX) == ["a2"]
    worker.stop.assert_not_called()


async def test_a_workers_next_finished_turn_is_held_for_the_new_owner():
    engine, _ = _engine()
    _main(engine)
    _billing(engine)
    _agent(engine, FEAT, "a1", "running")
    engine.hold_for_project(FEAT, "a1", "billing")
    await _retire(engine)
    state = engine.registry.states[FEAT]["a1"]
    state.status, state.turned = AgentStatus.WAITING, True
    engine.claims.auto_hold([{
        "work_item": FEAT_KEY, "kind": "done", "occurrence": "done:1", "agent_id": "a1",
        "worktree_path": FEAT, "id": "Done:x", "state": "agent finished"}], NOW)
    assert engine.claims.holds[FEAT_KEY].holder == "orchestrator"


# --- Session and notes -----------------------------------------------------------


async def test_its_session_stops_and_its_notes_are_kept(tmp_path):
    engine, _ = _engine()
    session = _billing(engine)
    engine._notes_exist = lambda meta: True  # the fake repo is not on disk
    engine.notes = NotesStore(tmp_path / "notes")
    meta = engine.notes.create(BILLING_KEY, "", "orchestrator")
    engine._notes_ids[(BILLING_KEY, "")] = meta.notes_id
    engine.notes.append(meta.notes_id, "Decisions", "ship it", "agent")
    out = await _retire(engine)
    assert out["sessions"][0]["running"] is True
    session.stop.assert_called_once()
    assert not engine.has_agent(BILLING_KEY) and engine.token_slot("tok-billing") is None
    assert "ship it" in engine.notes.get(meta.notes_id).text
    assert next(m.state for m in engine.notes.list()) == ORPHAN
    with pytest.raises(ValueError, match="No active project orchestrator"):
        await EngineMethods(engine).spawn_agent({"kind": "orchestrator", "orch_id": "billing"})


async def test_a_restorable_session_is_not_offered_again_and_its_notes_stay(tmp_path):
    engine, _ = _engine()
    folder = tmp_path / "billing"
    folder.mkdir()
    engine.hierarchy.update("billing", folder=str(folder))
    engine._notes_exist = lambda meta: True  # the fake repo is not on disk
    engine.open_manifest(tmp_path / "m.json")
    engine.notes = NotesStore(tmp_path / "notes")
    meta = engine.notes.create(BILLING_KEY, "", "orchestrator")
    engine.notes.append(meta.notes_id, "Decisions", "ship it", "agent")
    entry = Entry(id="e1", worktree_path=BILLING_KEY, agent_id="", kind="orchestrator",
                  provider="claude", orch_id="billing", notes_id=meta.notes_id)
    engine.manifest.restorable["e1"] = entry
    assert [e.id for e in engine.list_restorable()] == ["e1"]
    plan = await _retire(engine, dry_run=True)
    assert plan["sessions"][0]["restorable"] == 1
    assert [e.id for e in engine.list_restorable()] == ["e1"]
    await _retire(engine)
    assert engine.list_restorable() == []
    assert "ship it" in engine.notes.get(meta.notes_id).text
    await engine.manifest.close()


# --- Parts --------------------------------------------------------------------


async def test_its_parts_retire_with_it_and_the_dry_run_lists_them():
    engine, _ = _engine()
    _main(engine, "running")
    _billing(engine)
    _part(engine)
    _agent(engine, API_KEY, "", "waiting", token="tok-api")
    plan = await _retire(engine, dry_run=True)
    assert plan["retired"] == [API, "billing"]
    assert [(s["id"], s["running"]) for s in plan["sessions"]] == [(API, True), ("billing", True)]
    assert engine.has_agent(API_KEY) and engine.hierarchy.get(API).active
    assert not _events(engine) and not engine.hierarchy.moves
    out = await _retire(engine)
    assert {(i["key"], i["from"]) for i in out["items"]} == {
        (FEAT_KEY, "billing"), (FIX_KEY, API)}
    assert not engine.has_agent(API_KEY) and not engine.has_agent(BILLING_KEY)
    assert engine.hierarchy.owners[FIX_KEY]["owner"] == MAIN
    gone = [(e["id"], e["from"]) for e in _events(engine) if e["change"] == "retired"]
    assert gone == [(API, "billing"), ("billing", MAIN)]
    # Main hears of it.
    letter = next(x for x in _letters(engine, (ORCHESTRATOR_KEY, ""))
                  if x.tag == "retired:billing:main")
    assert FEAT_KEY in letter.text and FIX_KEY in letter.text


async def test_a_parts_items_go_to_its_project_by_default():
    engine, _ = _engine()
    _billing(engine, "running")
    _part(engine)
    out = await _retire(engine, id=API)
    assert (out["level"], out["items_to"]) == ("part", "billing")
    assert engine.hierarchy.owners[FIX_KEY]["owner"] == "billing"
    assert engine.hierarchy.get("billing").active and engine.has_agent(BILLING_KEY)
    assert any(x.tag == f"retired:{API}:billing" for x in _letters(engine, (BILLING_KEY, "")))


async def test_a_subagent_part_leaves_its_projects_agents(monkeypatch):
    no_pty(monkeypatch)
    engine = make_engine([worktree("/tmp/repo")], config=_config(part_mode="subagent"))
    methods = EngineMethods(engine)
    await methods.orchestrator_create({"title": "Billing", "id": "billing",
                                       "project_worker": False})
    await methods.orchestrator_create({"title": "API", "level": "part", "parent": "billing",
                                       "id": "api"})
    path = Path(engine.hierarchy.get("billing").folder) / ".claude" / "agents" / "api.md"
    text = path.read_text()
    out = await methods.orchestrator_retire({"id": API})
    assert out["sessions"] == [{"id": API, "running": False, "restorable": 0, "subagent": True}]
    assert not path.exists() and path.with_name("api.md.retired").read_text() == text


async def test_it_frees_its_place_and_its_colour():
    engine, _ = _engine()
    store = engine.hierarchy
    store.max_projects = 2
    color = store.get("billing").color
    with pytest.raises(ValueError, match="at most 2 projects"):
        store.create("bugs", level="project", title="Bugs")
    await _retire(engine)
    assert store.create("bugs", level="project", title="Bugs").color == color
    ids = {o["id"] for o in engine.status.list()["orchestrators"]}
    assert ids == {MAIN, "docs", "bugs"}


# --- Rights --------------------------------------------------------------------


async def test_a_project_retires_its_own_parts_only():
    engine, _ = _engine()
    _billing(engine)
    _part(engine)
    engine.hierarchy.create("docs.a", level="part", parent="docs", title="A")
    for target in ("docs", "docs.a", "billing"):
        with pytest.raises(ValueError, match="retires only its own parts"):
            await _retire(engine, id=target, caller="tok-billing")
    with pytest.raises(ValueError, match="only within its own subtree"):
        await _retire(engine, id=API, items_to="main", caller="tok-billing")
    out = await _retire(engine, id=API, caller="tok-billing")
    assert out["outcome"] == "retired" and engine.hierarchy.moves[-1]["by"] == "orch:billing"
    assert _events(engine)[-1]["by"] == "orch:billing"


async def test_a_part_and_a_worker_retire_nothing():
    engine, _ = _engine()
    _part(engine)
    _agent(engine, API_KEY, "", "waiting", token="tok-api")
    _agent(engine, FEAT, "a1")
    with pytest.raises(ValueError, match="parts retire nothing"):
        await _retire(engine, id=API, caller="tok-api")
    with pytest.raises(ValueError, match="Only the user or an orchestrator"):
        await _retire(engine, caller="tok-a1")
    assert engine.hierarchy.get("billing").active


async def test_main_an_unknown_id_and_off_are_refused():
    engine, _ = _engine()
    for main in ("main", "orch:main"):
        with pytest.raises(ValueError, match="main is never retired"):
            await _retire(engine, id=main)
    with pytest.raises(ValueError, match=r"No orchestrator 'nope' \(active: billing, docs\)"):
        await _retire(engine, id="nope")
    off, _ = _engine(Config())
    with pytest.raises(ValueError, match=r"needs \[hierarchy\] enabled"):
        await _retire(off)


# --- Main proposes ---------------------------------------------------------------


async def test_main_proposes_and_the_user_accepts():
    engine, _ = _engine()
    _main(engine, "running")
    _billing(engine)
    out = await _retire(engine, note="the epic is closed", caller="tok-main")
    did = out["decision_id"]
    assert (out["outcome"], out["dry_run"]) == ("proposed", False)
    assert engine.hierarchy.get("billing").active and engine.has_agent(BILLING_KEY)
    assert not engine.hierarchy.moves and not _events(engine)
    record = engine.overlay.decisions[did]
    assert (record["holder"], record["key"], record["valid"]) == ("user", "orch:billing", True)
    assert record["retire"] == {"id": "billing", "items_to": MAIN}
    assert "Why: the epic is closed" in record["brief"]["tried"]
    assert FEAT_KEY in record["brief"]["tried"]
    # The user sees it, and it outlives the status passes.
    engine.status.flush()
    engine.status.flush()
    assert record["state"] == "open"
    item = next(i for i in engine.actionables.list()["items"] if i.get("decision_id") == did)
    assert "Retire the project" in item["label"] and item["work_item"] is None
    assert not [r for r in engine.status.list(include_done=True)["rows"]
                if r["key"].startswith("orch:")]
    # Asked again: the same brief. With another place for the items: a new one.
    assert (await _retire(engine, caller="tok-main"))["decision_id"] == did
    again = await _retire(engine, items_to="docs", caller="tok-main")
    assert again["decision_id"] != did and record["state"] == "superseded"
    # Main cannot answer it itself.
    methods = EngineMethods(engine)
    with pytest.raises(ValueError, match="the user's now, not yours"):
        await methods.decision_answer({"id": again["decision_id"], "choice": "A", "reason": "x",
                                       "caller": "tok-main"})
    await methods.decision_answer({"id": again["decision_id"], "choice": "A"})
    assert not engine.hierarchy.get("billing").active and not engine.has_agent(BILLING_KEY)
    assert engine.hierarchy.owners[FEAT_KEY] == {
        "owner": "docs", "by": "user", "at": engine.hierarchy.owners[FEAT_KEY]["at"],
        "how": "moved"}
    assert engine.overlay.decisions[again["decision_id"]]["state"] == "answered"
    # The answer goes to main's session.
    letters = [x.text for x in _letters(engine, (ORCHESTRATOR_KEY, ""))]
    assert any(t.startswith(f"Decision {again['decision_id']}: A") for t in letters)


async def test_the_user_keeps_it_or_retires_it_first():
    engine, _ = _engine()
    _main(engine, "running")
    methods = EngineMethods(engine)
    did = (await _retire(engine, caller="tok-main"))["decision_id"]
    await methods.decision_answer({"id": did, "choice": "B"})
    assert engine.hierarchy.get("billing").active
    # Retired by hand meanwhile: the open proposal is settled.
    did = (await _retire(engine, caller="tok-main"))["decision_id"]
    await _retire(engine)
    assert engine.overlay.decisions[did]["state"] == "resolved"


async def test_a_proposal_that_cannot_be_done_any_more_stays_open():
    engine, _ = _engine()
    _main(engine, "running")
    did = (await _retire(engine, items_to="docs", caller="tok-main"))["decision_id"]
    await _retire(engine, id="docs")
    with pytest.raises(ValueError, match="'docs' is retired"):
        await EngineMethods(engine).decision_answer({"id": did, "choice": "A"})
    assert engine.overlay.decisions[did]["state"] == "open"
    assert engine.hierarchy.get("billing").active


async def test_whether_main_retires_directly_is_one_check(monkeypatch):
    engine, _ = _engine()
    _main(engine, "running")
    monkeypatch.setattr(retire_mod, "main_retires_directly", lambda engine, record: True)
    out = await _retire(engine, caller="tok-main")
    assert out["outcome"] == "retired" and _events(engine)[-1]["by"] == "orchestrator"


# --- Again, the id, a restart ----------------------------------------------------


async def test_retiring_twice_changes_nothing():
    engine, _ = _engine()
    await _retire(engine)
    moves, events = len(engine.hierarchy.moves), len(_events(engine))
    for dry_run in (True, False):
        out = await _retire(engine, dry_run=dry_run)
        assert (out["outcome"], out["retired"]) == ("already_retired", [])
    assert (len(engine.hierarchy.moves), len(_events(engine))) == (moves, events)


async def test_its_id_is_not_reused(monkeypatch):
    no_pty(monkeypatch)
    engine = make_engine([worktree("/tmp/repo")], config=_config())
    methods = EngineMethods(engine)
    params = {"title": "Bugs", "project_worker": False}
    created = await methods.orchestrator_create(params)
    part = {"title": "API", "level": "part", "parent": "bugs"}
    await methods.orchestrator_create(part)
    await methods.orchestrator_retire({"id": "bugs.api"})
    with pytest.raises(ValueError, match="'bugs.api' was retired.*id=\"bugs.api-2\""):
        await methods.orchestrator_create(part)
    await methods.orchestrator_retire({"id": "bugs"})
    assert Path(created["folder"], "NOTES.md").exists()
    with pytest.raises(ValueError, match="'bugs' was retired.*id=\"bugs-2\""):
        await methods.orchestrator_create(params)
    with pytest.raises(ValueError, match="'bugs' is retired"):
        await methods.orchestrator_create({**part, "id": "ui"})
    again = await methods.orchestrator_create({**params, "id": "bugs-2"})
    assert again["orchestrator"]["id"] == "bugs-2" and again["folder"] != created["folder"]


async def test_it_stays_retired_after_a_restart(tmp_path):
    engine, _ = _engine()
    path = tmp_path / "h.json"
    engine.hierarchy.load()
    engine.hierarchy.path = path
    await _retire(engine, items_to="docs")
    store = Hierarchy()
    store.attach(path)
    assert store.get("billing").state == "retired"
    assert store.owners[FEAT_KEY]["owner"] == "docs"
    assert [m["what"] for m in store.moves] == [FEAT_KEY]
    assert [r.id for r in store.children(MAIN)] == ["docs"]
    assert json.loads(path.read_text())["version"] == 1
