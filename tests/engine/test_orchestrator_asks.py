"""An orchestrator (main, a project, a part) asks the user through Home: a
decision brief of its own, on one of its items or on its own, that goes
straight to the user and whose answer reaches its session."""

from __future__ import annotations

from pathlib import Path

import pytest

from lazyagent.config import Config
from lazyagent.engine.hierarchy import session_key
from lazyagent.engine.methods import EngineMethods
from lazyagent.engine.projects import OWNER_SECTION, refresh_mandates, write_folder
from lazyagent.engine.registry import ORCHESTRATOR_KEY
from lazyagent.models import PrInfo
from tests.engine.test_decisions import BRIEF
from tests.engine.test_hierarchy_routing import (
    BILLING_KEY, DOCS_KEY, FEAT, FEAT_KEY, FIX_KEY, _agent, _billing, _config, _engine,
    _letters, _main, _row,
)

pytestmark = pytest.mark.asyncio

API = "billing.api"
MAIN_SLOT = (ORCHESTRATOR_KEY, "")
BILLING_SLOT = (BILLING_KEY, "")
LINK = [{"kind": "url", "url": "https://example.com/plan"}]


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


def _part(engine, status="waiting"):
    engine.hierarchy.create(API, level="part", parent="billing", title="API")
    return _agent(engine, session_key(API), "", status, token="tok-api")


async def _ask(engine, who="billing", **changes):
    return await EngineMethods(engine).request_decision(
        {**BRIEF, "evidence": LINK, **changes, "caller": f"tok-{who}"})


def _items(engine):
    return [i for i in engine.actionables.list()["items"] if i["kind"] == "decision"]


async def _answer(engine, did, choice="A", **params):
    return await EngineMethods(engine).decision_answer({"id": did, "choice": choice, **params})


# --- It reaches Home -----------------------------------------------------------


async def test_a_projects_brief_is_an_item_of_its_own_under_its_project():
    engine, _ = _engine()
    _main(engine)
    _billing(engine)
    out = await _ask(engine)
    record = out["decision"]
    assert (record["source"], record["orch"], record["key"]) == (
        "orchestrator", "billing", "orch:billing")
    # Straight to the user, though main runs and would be the next hop.
    assert record["holder"] == "user" and "routed" not in record
    assert "is in the user's To sit down with" in out["message"]
    engine.status.flush()
    engine.status.flush()
    [item] = _items(engine)
    assert (item["work_item"], item["worktree_path"], item["agent_id"], item["level"]) == (
        None, BILLING_KEY, "", "deep")
    assert item["owner"] == {"id": "billing", "level": "project", "title": "Billing",
                             "path": ["billing"]}
    assert item["label"] == BRIEF["question"]
    assert item["detail"].startswith("brief by orchestrator billing · 2 options")
    assert not [r for r in engine.status.list(include_done=True)["rows"]
                if r["key"].startswith("orch:")]


async def test_main_and_a_part_ask_too():
    engine, _ = _engine()
    _main(engine)
    _part(engine)
    await _ask(engine, "main")
    await _ask(engine, "api")
    owners = {i["decision_id"]: i["owner"]["path"] for i in _items(engine)}
    assert owners == {"d1": [], "d2": ["billing", "api"]}
    assert engine.decisions.get("d1")["key"] == "orch:main"


async def test_main_asks_with_the_hierarchy_off():
    engine, _ = _engine(Config())
    _main(engine, "running")
    await _ask(engine, "main")
    [item] = _items(engine)
    assert item["worktree_path"] == ORCHESTRATOR_KEY and "owner" not in item
    await _answer(engine, "d1")
    assert _letters(engine, MAIN_SLOT)[0].text.startswith("Decision d1: A")


async def test_on_one_of_its_items_it_shows_on_the_row():
    engine, _ = _engine()
    _billing(engine)
    _agent(engine, FEAT, "a1")
    out = await _ask(engine, key="feat")
    assert out["decision"]["key"] == FEAT_KEY
    row = _row(engine)
    assert (row["zone"], row["owner"]["id"]) == ("inbox", "billing")
    [item] = _items(engine)
    assert (item["work_item"], item["worktree_path"], item["agent_id"]) == (FEAT_KEY, FEAT, None)
    # Its own hold there is not over because the user answered.
    await EngineMethods(engine).orchestrator_hold(
        {"key": FEAT_KEY, "note": "waiting for you", "caller": "tok-billing"})
    assert _row(engine)["zone"] == "inbox"
    await _answer(engine, "d1")
    assert FEAT_KEY in engine.claims.holds
    # Another project's item, and one that is not there.
    with pytest.raises(ValueError, match="not in orch:billing's scope"):
        await _ask(engine, key=DOCS_KEY)
    with pytest.raises(ValueError, match="No work item"):
        await _ask(engine, key="nope")
    # A worker's brief is always on its own item.
    with pytest.raises(ValueError, match="key is an orchestrator's"):
        await _ask(engine, "a1", key=FIX_KEY)


async def test_an_item_that_goes_leaves_the_question_standing():
    engine, _ = _engine()
    _billing(engine)
    await _ask(engine, key=FEAT_KEY)
    engine.worktree_service._pr_infos[FEAT] = PrInfo(7, "Feat", "MERGED", [])
    assert _row(engine)["zone"] == "inbox"
    engine.worktree_service.worktrees = [
        w for w in engine.worktree_service.worktrees if w.path != FEAT]
    engine.status.flush()
    record = engine.decisions.get("d1")
    assert (record["state"], record["key"]) == ("open", "orch:billing")
    [item] = _items(engine)
    assert item["work_item"] is None and item["owner"]["id"] == "billing"


async def test_evidence_is_read_from_its_folder_or_the_repo(tmp_path):
    repo, folder = tmp_path / "repo", tmp_path / "folder"
    repo.mkdir(), folder.mkdir()
    (repo / "notes.md").write_text("repo\n")
    (folder / "PLAN.md").write_text("plan\n")
    engine, _ = _engine()
    engine.worktree_service.repo_root = str(repo)
    engine.hierarchy.update("billing", folder=str(folder))
    _billing(engine)
    out = await _ask(engine, evidence=[
        {"kind": "file", "path": "PLAN.md"}, {"kind": "file", "path": "notes.md"},
        {"kind": "file", "path": "../../etc/passwd"}, {"kind": "diff", "path": "x.py"}])
    record = out["decision"]
    assert [e["path"] for e in record["brief"]["evidence"]] == ["PLAN.md", "notes.md"]
    assert any("diff evidence needs key" in p for p in record["problems"])
    texts = [(await engine.decisions.evidence("d1", i))["text"] for i in (0, 1)]
    assert texts == ["plan", "repo"]


# --- The answer ----------------------------------------------------------------


async def test_the_answer_reaches_its_session_and_only_the_user_gives_it():
    engine, _ = _engine()
    _main(engine, "running")
    _billing(engine, "running")
    await _ask(engine)
    for who in ("main", "billing"):
        with pytest.raises(ValueError, match="the user's now, not yours"):
            await _answer(engine, "d1", reason="x", caller=f"tok-{who}")
    await _answer(engine, "d1", comment="go")
    assert [x.text for x in _letters(engine, BILLING_SLOT)][0].startswith("Decision d1: A")
    assert not [x for x in _letters(engine, MAIN_SLOT) if "d1" in x.text]
    assert _items(engine) == []


async def test_an_answer_waits_for_its_session_across_a_restart(tmp_path):
    engine, _ = _engine()
    engine.overlay._path = tmp_path / "overlay.json"
    session = _billing(engine, "running")
    await _ask(engine)
    await _answer(engine, "d1")
    assert session.send_input.await_count == 0
    engine.overlay.save()

    # The engine stopped before the letter went; nobody runs at first.
    engine, _ = _engine()
    engine.overlay.open(tmp_path / "overlay.json")
    engine.status.flush()
    assert not _letters(engine, BILLING_SLOT)
    _billing(engine, "running")
    engine.status.flush()
    engine.status.flush()
    [letter] = _letters(engine, BILLING_SLOT)
    # A new session does not know what it had asked.
    assert letter.text.startswith("Decision d1: A") and BRIEF["question"] in letter.text


async def test_an_open_brief_survives_a_restart(tmp_path):
    engine, _ = _engine()
    engine.overlay._path = tmp_path / "overlay.json"
    _billing(engine)
    await _ask(engine)
    engine.overlay.save()
    engine, clock = _engine()
    engine.overlay.open(tmp_path / "overlay.json")
    clock.now += 40 * 86400
    engine.status.flush()
    assert [i["owner"]["id"] for i in _items(engine)] == ["billing"]


# --- Its life --------------------------------------------------------------------


async def test_the_same_question_twice_is_one_brief_and_replaces_and_withdraw_work():
    engine, _ = _engine()
    _main(engine)
    _billing(engine)
    first = await _ask(engine)
    again = await _ask(engine)
    assert again["decision"]["id"] == first["decision"]["id"] == "d1"
    assert "already open" in again["message"]
    out = await _ask(engine, question="Ship on Monday?", replaces="d1")
    assert engine.decisions.get("d1")["state"] == "superseded"
    await _ask(engine)
    with pytest.raises(ValueError, match="already have 2 open briefs"):
        await _ask(engine, question="A third?")
    methods = EngineMethods(engine)
    did = out["decision"]["id"]
    with pytest.raises(ValueError, match="No brief"):
        await methods.decision_withdraw({"id": did, "caller": "tok-main"})
    await methods.decision_withdraw({"id": did, "caller": "tok-billing"})
    assert [i["decision_id"] for i in _items(engine)] == ["d3"]


async def test_explain_and_a_new_brief_go_to_it():
    engine, _ = _engine()
    _main(engine, "running")
    _billing(engine, "running")
    await _ask(engine)
    methods = EngineMethods(engine)
    out = await methods.decision_explain_request({"id": "d1"})
    assert (out["explain"]["route"], out["explain"]["to"]) == ("owner", "orch:billing")
    assert "Explain brief d1" in _letters(engine, BILLING_SLOT)[0].text
    out = await methods.decision_explain({"id": "d1", "text": "why", "caller": "tok-billing"})
    assert out["explain"]["by"] == "orch:billing"
    await methods.decision_rebrief_request({"id": "d1", "note": "shorter"})
    out = await _ask(engine, question="Shorter?", replaces="d1")
    assert out["decision"]["holder"] == "user"
    assert engine.decisions.get("d1")["state"] == "superseded"


async def test_nobody_else_explains_it_when_it_is_gone():
    engine, _ = _engine()
    _main(engine)
    billing = _billing(engine)
    await _ask(engine)
    billing.running = False
    engine._agents.pop(BILLING_KEY)
    with pytest.raises(ValueError, match="Nobody can explain it"):
        await EngineMethods(engine).decision_explain_request({"id": "d1"})


async def test_retiring_it_closes_its_questions_and_the_dry_run_says_so():
    engine, _ = _engine()
    _billing(engine)
    _part(engine)
    await _ask(engine)
    await _ask(engine, "api", key=None)
    methods = EngineMethods(engine)
    plan = await methods.orchestrator_retire({"id": "billing", "dry_run": True})
    assert plan["own_briefs"] == ["d1", "d2"]
    await methods.orchestrator_retire({"id": "billing"})
    assert [engine.decisions.get(d)["state"] for d in ("d1", "d2")] == ["expired", "expired"]
    assert _items(engine) == []


async def test_mains_proposal_to_retire_does_not_use_up_its_briefs():
    engine, _ = _engine(_config(max_projects=5))
    _main(engine)
    methods = EngineMethods(engine)
    for oid in ("billing", "docs"):
        await methods.orchestrator_retire({"id": oid, "caller": "tok-main"})
    await _ask(engine, "main")
    assert len(_items(engine)) == 3


# --- Other questions of an orchestrator --------------------------------------------


@pytest.mark.parametrize("status, kind", [
    ("waiting_for_user", "question"), ("waiting_for_approval", "approval")])
async def test_a_dialog_in_its_terminal_shows_with_its_project(status, kind):
    engine, _ = _engine()
    _billing(engine, status)
    [item] = engine.actionables.list()["items"]
    assert (item["kind"], item["worktree_path"], item["owner"]["id"]) == (
        kind, BILLING_KEY, "billing")


async def test_an_idle_orchestrator_stays_quiet_even_with_a_question_in_prose():
    engine, _ = _engine()
    _billing(engine)
    engine.registry.states[BILLING_KEY][""].question = "Shall I go on?"
    assert engine.actionables.list()["items"] == []


async def test_its_open_brief_stands_for_its_dialog():
    engine, _ = _engine()
    _billing(engine, "waiting_for_user")
    await _ask(engine)
    assert [i["kind"] for i in engine.actionables.list()["items"]] == ["decision"]


async def test_needs_user_in_a_report_points_to_a_brief():
    engine, _ = _engine()
    _main(engine)
    _billing(engine)
    for who in ("main", "billing"):
        with pytest.raises(ValueError, match="request_decision"):
            await EngineMethods(engine).status_report(
                {"note": "waiting for the owner", "needs_user": True, "caller": f"tok-{who}"})


# --- MANDATE.md ----------------------------------------------------------------------


async def test_existing_mandates_get_the_new_rules_and_keep_the_owners_section(tmp_path):
    engine, _ = _engine()
    folder = tmp_path / "billing"
    record = engine.hierarchy.update("billing", folder=str(folder))
    write_folder(engine, record)
    path = Path(folder) / "MANDATE.md"
    path.write_text(f"# Mandate: old rules\n\n{OWNER_SECTION}\n\nsmall_changes: pr\nmine\n")
    # Docs has no folder; a mandate with no owner's section is left alone.
    refresh_mandates(engine)
    text = path.read_text()
    assert "old rules" not in text and "`request_decision`" in text
    assert text.endswith(f"{OWNER_SECTION}\n\nsmall_changes: pr\nmine\n")
    path.write_text("all mine\n")
    refresh_mandates(engine)
    assert path.read_text() == "all mine\n"

