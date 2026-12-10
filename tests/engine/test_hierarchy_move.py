"""Moving items between orchestrators (proposal 0015, phase H4):
hierarchy_move's rights, its effects (briefs re-route, holds end, the next
finished turn goes to the new owner, a base mismatch is reported and never
fixed), a part's re-parenting with its folder, and the hierarchy.changed
event."""

from __future__ import annotations

import pytest

from lazyagent.engine.claims import moved_since_spawn
from lazyagent.engine.hierarchy import MAIN, session_key
from lazyagent.engine.methods import EngineMethods
from lazyagent.engine.moves import HIERARCHY_CHANGED, append_folder_note, base_of
from lazyagent.engine.registry import ORCHESTRATOR_KEY
from lazyagent.models import AgentStatus, PrInfo
from tests.engine.test_hierarchy_routing import (
    BILLING_KEY,
    DOCS,
    DOCS_KEY,
    FEAT,
    FEAT_KEY,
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

DOCS_SESSION = session_key("docs")


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


def _folders(engine, tmp_path):
    """Give billing and docs a folder with the NOTES.md the create writes."""
    for oid in ("billing", "docs"):
        folder = tmp_path / "projects" / oid
        folder.mkdir(parents=True)
        (folder / "NOTES.md").write_text(f"# Notes: {oid}\n\n## Decisions\n\n## Doubts\n\n## Pending\n")
        engine.hierarchy.update(oid, folder=str(folder))


def _events(engine, name=HIERARCHY_CHANGED):
    return [e.data for e in engine.events.history() if e.event == name]


def _move(engine, **params):
    return EngineMethods(engine).hierarchy_move(params)


def _pr(engine, path, base, number=47):
    engine.worktree_service._pr_infos[path] = PrInfo(
        number=number, title="t", state="OPEN", checks=[], url=f"https://x/pull/{number}",
        base_ref=base)


# --- The visible test: an item's open brief moves with it ------------------


async def test_moving_an_item_moves_its_open_brief(tmp_path):
    engine, clock = _engine()
    engine.hierarchy.clock = clock
    _folders(engine, tmp_path)
    _main(engine, "running")
    _billing(engine, "running")
    _docs(engine, "running")
    _agent(engine, FEAT, "a1")
    did = (await _ask(engine))["decision"]["id"]
    assert engine.overlay.decisions[did]["routed"]["holder_id"] == "billing"

    out = await _move(engine, key=FEAT_KEY, to="orch:docs", note="docs work")
    assert (out["from"], out["to"], out["noop"]) == ("billing", "docs", False)
    assert out["rerouted"] == [{"id": did, "from": "billing", "to": "docs"}]
    assert out["open_briefs"] == [did]
    record = engine.overlay.decisions[did]
    assert (record["holder"], record["routed"]["holder_id"]) == ("orchestrator", "docs")
    # The old holder's wake line went; the new owner's is waiting.
    assert not [x for x in _letters(engine, (BILLING_KEY, "")) if x.tag == f"wake:{did}"]
    assert [x for x in _letters(engine, (DOCS_SESSION, "")) if x.tag == f"wake:{did}"]
    assert engine.hierarchy.owner_id(FEAT_KEY) == "docs"
    steps = [e["text"] for e in engine.overlay.timeline[FEAT_KEY]]
    assert "moved from billing to docs: docs work" in steps
    assert "moved to docs: docs holds it now" in steps
    # Both orchestrators' notes, under Decisions.
    for oid in ("billing", "docs"):
        notes = (tmp_path / "projects" / oid / "NOTES.md").read_text()
        decisions = notes.split("## Decisions")[1].split("## Doubts")[0]
        assert "repo:feat moved from billing to docs: docs work" in decisions
    assert _events(engine)[-1] == {
        "change": "item_moved", "key": FEAT_KEY, "from": "billing", "to": "docs",
        "by": "user", "at": NOW}
    # The row: docs owns it and looks at it.
    row = next(r for r in engine.status.list(include_done=True)["rows"] if r["key"] == FEAT_KEY)
    assert row["owner"]["id"] == "docs" and row["routed"]["holder_id"] == "docs"


async def test_with_no_orchestrator_on_the_new_chain_the_brief_is_the_users():
    engine, _ = _engine(_config(escalate_via_main=False))
    _billing(engine, "running")
    _agent(engine, FEAT, "a1")
    did = (await _ask(engine))["decision"]["id"]
    out = await _move(engine, key=FEAT_KEY, to="docs")
    assert out["rerouted"] == [{"id": did, "from": "billing", "to": None}]
    record = engine.overlay.decisions[did]
    assert record["holder"] == "user"
    assert record["escalation"]["note"] == "moved to docs"


async def test_a_brief_the_user_holds_stays_with_the_user():
    engine, _ = _engine()
    _billing(engine)
    _docs(engine)
    _agent(engine, FEAT, "a1")
    did = (await _ask(engine, reversible="no"))["decision"]["id"]
    out = await _move(engine, key=FEAT_KEY, to="docs")
    assert out["rerouted"] == [] and out["open_briefs"] == [did]
    assert engine.overlay.decisions[did]["holder"] == "user"


# --- Rights -----------------------------------------------------------------


async def test_a_project_cannot_move_an_item_into_another_project():
    engine, _ = _engine()
    _billing(engine)
    _docs(engine)
    with pytest.raises(ValueError, match="moves items only within its own subtree"):
        await _move(engine, key=FEAT_KEY, to="docs", caller="tok-billing")
    # Nor another project's item, nor main's.
    with pytest.raises(ValueError, match="not in 'billing''s subtree"):
        await _move(engine, key=DOCS_KEY, to="billing", caller="tok-billing")
    with pytest.raises(ValueError, match="not in 'billing''s subtree"):
        await _move(engine, key=FIX_KEY, to="billing", caller="tok-billing")
    assert engine.hierarchy.owner_id(FEAT_KEY) == "billing"
    assert not _events(engine)


async def test_a_project_moves_its_own_item_to_its_part():
    engine, _ = _engine()
    engine.hierarchy.create("billing.api", level="part", parent="billing", title="API")
    _billing(engine)
    out = await _move(engine, key=FEAT_KEY, to="billing.api", caller="tok-billing")
    assert (out["from"], out["to"]) == ("billing", "billing.api")
    # And back, from its part to itself.
    out = await _move(engine, key=FEAT_KEY, to="billing", caller="tok-billing")
    assert out["to"] == "billing"
    assert engine.hierarchy.moves[-1]["by"] == "orch:billing"


async def test_a_project_moves_no_orchestrator():
    engine, _ = _engine()
    engine.hierarchy.create("billing.api", level="part", parent="billing", title="API")
    _billing(engine)
    with pytest.raises(ValueError, match="only the user or main moves orchestrators"):
        await _move(engine, orch_id="billing.api", to="docs", caller="tok-billing")


async def test_a_part_and_a_worker_move_nothing():
    engine, _ = _engine()
    engine.hierarchy.create("billing.api", level="part", parent="billing", title="API")
    _agent(engine, session_key("billing.api"), "", "waiting", token="tok-api")
    _agent(engine, FEAT, "a1")
    with pytest.raises(ValueError, match="parts move nothing"):
        await _move(engine, key=FEAT_KEY, to="billing.api", caller="tok-api")
    with pytest.raises(ValueError, match="Only the user or an orchestrator moves items"):
        await _move(engine, key=FEAT_KEY, to="docs", caller="tok-a1")


async def test_main_moves_any_item_anywhere():
    engine, _ = _engine()
    _main(engine)
    out = await _move(engine, key=DOCS_KEY, to="billing", caller="tok-main")
    assert out["to"] == "billing"
    assert _events(engine)[-1]["by"] == "orchestrator"


async def test_nobody_moves_main_and_a_project_stays_under_main():
    engine, _ = _engine()
    with pytest.raises(ValueError, match="main does not move"):
        await _move(engine, orch_id="main", to="billing")
    with pytest.raises(ValueError, match="a project cannot move into a project"):
        await _move(engine, orch_id="docs", to="billing")


async def test_off_it_is_refused():
    engine, _ = _engine(Config())
    with pytest.raises(ValueError, match=r"needs \[hierarchy\] enabled"):
        await _move(engine, key=FEAT_KEY, to="docs")


async def test_one_of_key_or_orch_id():
    engine, _ = _engine()
    with pytest.raises(ValueError, match="one of key"):
        await _move(engine, to="docs")
    with pytest.raises(ValueError, match="No work item"):
        await _move(engine, key="repo:nope", to="docs")


# --- Holds and the next finished turn ---------------------------------------


async def test_a_hold_of_the_old_owner_ends_with_moved():
    engine, _ = _engine()
    _billing(engine)
    _docs(engine)
    _agent(engine, FEAT, "a1", "waiting")
    await EngineMethods(engine).orchestrator_hold(
        {"key": FEAT_KEY, "note": "verifying", "caller": "tok-billing"})
    out = await _move(engine, key=FEAT_KEY, to="docs")
    assert out["holds_ended"] == [{"holder": "billing"}]
    assert FEAT_KEY not in engine.claims.holds
    assert "hold ended: moved to docs" in [e["text"] for e in engine.overlay.timeline[FEAT_KEY]]


async def test_a_hold_by_main_stays_when_main_is_on_both_chains():
    engine, _ = _engine()
    _main(engine)
    _agent(engine, FEAT, "a1", "waiting")
    await EngineMethods(engine).orchestrator_hold(
        {"key": FEAT_KEY, "note": "waiting on the merge", "caller": "tok-main"})
    out = await _move(engine, key=FEAT_KEY, to="docs")
    assert out["holds_ended"] == [] and FEAT_KEY in engine.claims.holds


async def test_the_next_finished_turn_is_held_for_the_new_owner():
    engine, _ = _engine()
    _main(engine)
    _billing(engine)
    _docs(engine)
    # billing's session spawned a1, which is still working when it moves.
    _agent(engine, FEAT, "a1", "running")
    engine.hold_for_project(FEAT, "a1", "billing")
    assert not moved_since_spawn(engine, FEAT_KEY, "a1")
    await _move(engine, key=FEAT_KEY, to="docs")
    assert moved_since_spawn(engine, FEAT_KEY, "a1")
    assert FEAT_KEY not in engine.claims.holds
    state = engine.registry.states[FEAT]["a1"]
    state.status, state.turned = AgentStatus.WAITING, True
    # Who spawned it stays on record.
    assert engine.overlay.spawned_by(FEAT_KEY) == {"a1": "orch:billing"}
    engine.claims.auto_hold([{
        "work_item": FEAT_KEY, "kind": "done", "occurrence": "done:1", "agent_id": "a1",
        "worktree_path": FEAT, "id": "Done:x", "state": "agent finished"}], NOW)
    hold = engine.claims.holds[FEAT_KEY]
    assert (hold.holder, hold.holder_path) == ("orch:docs", DOCS_SESSION)


# --- Base mismatch ----------------------------------------------------------


async def test_a_base_mismatch_is_reported_and_never_fixed():
    engine, _ = _engine()
    engine.hierarchy.update("billing", kind="project", base_branch="billing-rework")
    _billing(engine, "running")
    _pr(engine, DOCS, "main")
    preview = await _move(engine, key=DOCS_KEY, to="billing", dry_run=True)
    assert preview["dry_run"] and preview["base_mismatch"] == {
        "pr": 47, "base": "main", "want": "billing-rework", "url": "https://x/pull/47"}
    assert engine.hierarchy.owner_id(DOCS_KEY) == "docs"
    # Moved without retarget: reported, nobody asked.
    out = await _move(engine, key=DOCS_KEY, to="billing")
    assert out["base_mismatch"]["want"] == "billing-rework" and out["retarget"] is None
    assert not [x for x in _letters(engine, (BILLING_KEY, "")) if x.tag.startswith("retarget:")]


async def test_retarget_asks_the_new_owners_orchestrator():
    engine, _ = _engine()
    engine.hierarchy.update("billing", kind="project", base_branch="billing-rework")
    _billing(engine, "running")
    _pr(engine, DOCS, "main")
    out = await _move(engine, key=DOCS_KEY, to="billing", retarget=True)
    assert out["retarget"]["sent_to"] == "billing"
    letter = next(x for x in _letters(engine, (BILLING_KEY, "")) if x.tag == f"retarget:{DOCS_KEY}")
    assert "gh pr edit 47 --base billing-rework" in letter.text
    # Back to main: the PR targets billing-rework, main's items main.
    _pr(engine, DOCS, "billing-rework")
    out = await _move(engine, key=DOCS_KEY, to="main", dry_run=True)
    assert out["base_mismatch"]["want"] == base_of(engine, MAIN)


async def test_a_pr_on_the_new_owners_base_is_no_mismatch():
    engine, _ = _engine()
    _pr(engine, DOCS, base_of(engine, MAIN))
    out = await _move(engine, key=DOCS_KEY, to="billing", dry_run=True)
    assert out["base_mismatch"] is None


# --- Parts --------------------------------------------------------------------


async def test_a_part_moves_with_its_items_and_its_folder(tmp_path):
    engine, _ = _engine()
    _folders(engine, tmp_path)
    store = engine.hierarchy
    part_folder = tmp_path / "projects" / "billing" / "parts" / "api"
    part_folder.mkdir(parents=True)
    (part_folder / "PLAN.md").write_text("plan")
    store.create("api", level="part", parent="billing", title="API", folder=str(part_folder))
    store.default_owner("repo:api-x", "api", "orch:api")
    out = await _move(engine, orch_id="orch:api", to="docs")
    assert (out["kind"], out["from"], out["to"]) == ("part", "billing", "docs")
    assert out["subtree"] == ["api"]
    moved = tmp_path / "projects" / "docs" / "parts" / "api"
    assert out["folder"] == str(moved) and (moved / "PLAN.md").read_text() == "plan"
    assert not part_folder.exists()
    assert store.get("api").parent == "docs" and store.get("api").folder == str(moved)
    # Its items are still its own, now in docs' subtree.
    assert store.owner_id("repo:api-x") == "api" and store.chain("repo:api-x") == ["api", "docs", MAIN]
    assert _events(engine)[-1]["change"] == "moved"
    for oid in ("billing", "docs"):
        assert "orch:api moved from billing to docs" in (
            tmp_path / "projects" / oid / "NOTES.md").read_text()


async def test_the_part_limit_refuses_a_part():
    engine, _ = _engine()
    store = engine.hierarchy
    engine.hierarchy.update("docs", limits={"max_parts": 1})
    store.create("docs.a", level="part", parent="docs", title="A")
    store.create("api", level="part", parent="billing", title="API")
    with pytest.raises(ValueError, match="has 1 parts already"):
        await _move(engine, orch_id="api", to="docs")
    assert store.get("api").parent == "billing"


async def test_dry_run_and_a_noop_change_nothing():
    engine, _ = _engine()
    _billing(engine)
    _agent(engine, FEAT, "a1")
    did = (await _ask(engine))["decision"]["id"]
    out = await _move(engine, key=FEAT_KEY, to="docs", dry_run=True)
    assert out["rerouted"] == [{"id": did, "from": "billing", "to": None}]
    assert engine.overlay.decisions[did]["routed"]["holder_id"] == "billing"
    out = await _move(engine, key=FEAT_KEY, to="billing")
    assert out["noop"] and not engine.hierarchy.moves and not _events(engine)


async def test_main_logs_the_move_in_its_session_notes(tmp_path):
    from lazyagent.engine.notes import NotesStore

    engine, _ = _engine()
    _main(engine)
    engine.notes = NotesStore(tmp_path / "notes")
    meta = engine.notes.create(ORCHESTRATOR_KEY, "")
    engine._notes_ids[(ORCHESTRATOR_KEY, "")] = meta.notes_id
    out = await _move(engine, key=FIX_KEY, to="docs")
    assert out["from"] == MAIN
    text = engine.notes.get(meta.notes_id).text
    assert "repo:fix moved from main to docs" in text.split("## Decisions")[1]


async def test_orchestrator_create_emits_hierarchy_changed(monkeypatch, tmp_path):
    from tests.engine.fakes import no_pty

    no_pty(monkeypatch)
    engine, _ = _engine(_config(projects_dir=str(tmp_path / "p"), project_worker=False))
    await EngineMethods(engine).orchestrator_create(
        {"title": "Bugs", "id": "bugs", "kind": "pseudo"})
    assert _events(engine)[-1] == {"change": "created", "id": "bugs", "to": MAIN, "by": "user",
                                   "at": engine.hierarchy.get("bugs").created_at}


# --- NOTES.md ---------------------------------------------------------------


@pytest.mark.filterwarnings("ignore::pytest.PytestWarning")
def test_append_folder_note_keeps_the_sections(tmp_path):
    path = tmp_path / "NOTES.md"
    path.write_text("# Notes\n\n## Decisions\n\n## Doubts\n- a doubt\n")
    append_folder_note(path, "Decisions", "one")
    append_folder_note(path, "Decisions", "two")
    assert path.read_text() == "# Notes\n\n## Decisions\n\n- one\n- two\n\n## Doubts\n- a doubt\n"
    append_folder_note(path, "Pending", "three")
    assert path.read_text().endswith("## Doubts\n- a doubt\n\n## Pending\n\n- three\n")
    missing = tmp_path / "gone.md"
    append_folder_note(missing, "Decisions", "x")
    assert missing.read_text() == "## Decisions\n\n- x\n"
