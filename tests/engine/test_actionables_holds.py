"""actionables_list leaves out what the orchestrator holds, as Home does: a
work item the orchestrator holds (orchestrator_hold) or the user passed to it
keeps its items out of the list until the hold or pass ends; include_held
shows them with held_by."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from lazyagent.config import Config, OrchestratorConfig
from lazyagent.engine.claims import NO_RESPONSE
from lazyagent.engine.methods import EngineMethods
from lazyagent.engine.registry import ORCHESTRATOR_KEY
from lazyagent.models import AgentState, AgentStatus
from tests.engine.fakes import add_session, make_engine, worktree

pytestmark = pytest.mark.asyncio

NOW = 1_700_000_000.0
FEAT = "/tmp/repo-feat"
FIX = "/tmp/repo-fix"
KEY = "repo:feat"
OTHER = "repo:fix"


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> float:
        return self.now


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))


def _engine():
    engine = make_engine(
        [worktree("/tmp/repo"), worktree(FEAT, "feat", is_main=False),
         worktree(FIX, "fix", is_main=False)],
        config=Config(orchestrator=OrchestratorConfig()),
    )
    clock = Clock()
    engine.status.clock = clock
    return engine, clock


def _agent(engine, path, agent_id, status, detail=""):
    engine.registry.states.setdefault(path, {})[agent_id] = AgentState(
        status=AgentStatus(status), agent_id=agent_id, detail=detail
    )
    if agent_id not in engine.agent_ids(path):
        session = MagicMock()
        session.worktree_path, session.agent_id = path, agent_id
        session.running = True
        session.send_input = AsyncMock()
        add_session(engine, session)


def _orchestrator(engine):
    _agent(engine, ORCHESTRATOR_KEY, "", "waiting")
    engine._tokens["tok-orch"] = (ORCHESTRATOR_KEY, "")


def _row(engine, key=KEY):
    return next(r for r in engine.status.list(include_done=True)["rows"] if r["key"] == key)


def _listed(engine, key=KEY, **kw):
    return [i for i in engine.actionables.list(**kw)["items"] if i["work_item"] == key]


async def _list(methods, **params):
    return await methods.actionables_list(params)


def _agree(engine, key=KEY):
    """Home's row and actionables_list say the same of ``key``: the same
    open items, or none."""
    row = _row(engine, key)
    home = [i["id"] for i in (row["needs_you"] or {}).get("items", [])]
    listed = [i["id"] for i in _listed(engine, key)]
    assert sorted(home) == sorted(listed), (row["state"], home, listed)
    return row, listed


def _finished(engine):
    """An agent on feat finished its turn, one on fix too: two done items."""
    _orchestrator(engine)
    _agent(engine, FEAT, "a1", "completed")
    _agent(engine, FIX, "b1", "completed")
    _agree(engine)
    assert [i["kind"] for i in _listed(engine)] == ["done"]


async def test_a_held_item_leaves_the_list_as_it_leaves_home():
    engine, _ = _engine()
    _finished(engine)
    counts = engine.actionables.list()["counts"]
    methods = EngineMethods(engine)

    await methods.orchestrator_hold({"key": KEY, "note": "verifying tests", "caller": "tok-orch"})
    row, listed = _agree(engine)
    assert (row["zone"], row["state"], listed) == (
        "in_flight", "orchestrator · verifying tests", [],
    )
    result = await _list(methods)
    assert [i["work_item"] for i in result["items"]] == [OTHER]
    assert result["counts"]["deep"] + result["counts"]["round"] == (
        counts["deep"] + counts["round"] - 1
    )
    # Another work item is untouched.
    _agree(engine, OTHER)


async def test_a_passed_item_leaves_the_list_but_not_its_approvals():
    engine, _ = _engine()
    _finished(engine)
    methods = EngineMethods(engine)
    await methods.status_gesture({"key": KEY, "kind": "delegate", "to": "orchestrator"})
    row, listed = _agree(engine)
    assert (row["state"], listed) == ("orchestrator · looking", [])

    # A tool approval is never the orchestrator's: Home and the list keep it.
    _agent(engine, FEAT, "a2", "waiting_for_approval", "Bash")
    row, _ = _agree(engine)
    assert [i["kind"] for i in _listed(engine)] == ["approval"]
    assert row["level"] == "now"


async def test_include_held_shows_held_items_with_who_holds_them():
    engine, _ = _engine()
    _finished(engine)
    methods = EngineMethods(engine)
    with pytest.raises(ValueError, match="include_held must be a boolean"):
        await _list(methods, include_held="yes")

    await methods.orchestrator_hold(
        {"key": KEY, "note": "verifying tests", "ttl_s": 600, "caller": "tok-orch"}
    )
    result = await _list(methods, include_held=True)
    [held] = [i for i in result["items"] if i["work_item"] == KEY]
    assert held["kind"] == "done"
    assert held["held_by"] == {"holder": "orchestrator", "note": "verifying tests",
                               "until": NOW + 600}
    # The user's items carry no held_by, and the counts stay the user's.
    [mine] = [i for i in result["items"] if i["work_item"] == OTHER]
    assert "held_by" not in mine
    assert result["counts"] == (await _list(methods))["counts"]

    # A pass reads the same, with no note.
    await methods.orchestrator_release(
        {"key": KEY, "outcome": "done", "note": "ok", "caller": "tok-orch"}
    )
    await methods.status_gesture({"key": KEY, "kind": "delegate", "to": "orchestrator"})
    [held] = _listed(engine, include_held=True)
    assert held["held_by"] == {"holder": "orchestrator", "note": "", "until": NOW + 7200}


async def test_a_release_brings_the_item_back():
    engine, _ = _engine()
    _finished(engine)
    methods = EngineMethods(engine)
    await methods.orchestrator_hold({"key": KEY, "note": "verifying", "caller": "tok-orch"})
    assert _agree(engine)[1] == []
    await methods.orchestrator_release(
        {"key": KEY, "outcome": "done", "note": "checked", "caller": "tok-orch"}
    )
    _agree(engine)
    assert [i["kind"] for i in _listed(engine)] == ["done"]
    assert "held_by" not in _listed(engine)[0]


async def test_a_returned_release_brings_the_item_back_with_the_note():
    engine, _ = _engine()
    _finished(engine)
    methods = EngineMethods(engine)
    await methods.orchestrator_hold({"key": KEY, "note": "verifying", "caller": "tok-orch"})
    await methods.orchestrator_release(
        {"key": KEY, "outcome": "returned", "note": "needs a product call", "caller": "tok-orch"}
    )
    row, _ = _agree(engine)
    assert row["state"] == "needs a product call"
    assert sorted(i["kind"] for i in _listed(engine)) == ["delegation", "done"]


async def test_a_lapsed_hold_brings_the_item_back_even_before_a_status_pass():
    engine, clock = _engine()
    _finished(engine)
    methods = EngineMethods(engine)
    await methods.orchestrator_hold(
        {"key": KEY, "note": "verifying", "ttl_s": 600, "caller": "tok-orch"}
    )
    assert _agree(engine)[1] == []
    clock.now += 600
    # actionables_list first: the hold lapses on this call, not on Home's.
    assert sorted(i["kind"] for i in _listed(engine)) == ["delegation", "done"]
    row, _ = _agree(engine)
    assert (row["state"], row["hold"]) == (NO_RESPONSE, None)


async def test_an_expired_pass_brings_the_item_back():
    engine, clock = _engine()
    _finished(engine)
    engine.claims.claim(KEY, ttl_s=600)
    assert _agree(engine)[1] == []
    clock.now += 600
    row, _ = _agree(engine)
    assert row["state"] == "delegation lapsed"
    assert sorted(i["kind"] for i in _listed(engine)) == ["delegation", "done"]


async def test_an_automatic_hold_hides_only_the_items_it_holds():
    engine, _ = _engine()
    _finished(engine)
    [done] = _listed(engine)
    engine.claims.hold(KEY, "verifying", items=(done["id"],), agent="a1")
    assert _agree(engine)[1] == []
    [held] = _listed(engine, include_held=True)
    assert held["id"] == done["id"] and held["held_by"]["note"] == "verifying"
    # A question that came after the hold is the user's, on both.
    _agent(engine, FEAT, "a1", "waiting_for_approval", "Bash")
    _agree(engine)
    assert [i["kind"] for i in _listed(engine)] == ["approval"]
