"""Workers an agent spawns (a project agent in its own worktree) count as that
agent's: their finished work is held for it and it is woken, with the
orchestrator, then the user, as fallbacks; it releases only its own holds."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from lazyagent.engine.methods import EngineMethods
from tests.engine.fakes import worktree
from tests.engine.test_home_polish import (
    FEAT,
    KEY,
    NOW,
    _agent,
    _engine,
    _orchestrator,
    _pass,
    _row,
    _timeline,
)

pytestmark = pytest.mark.asyncio

PROJ = "/tmp/repo-proj"
PROJ_KEY = "repo:proj"


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    for name in ("XDG_STATE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME"):
        monkeypatch.setenv(name, str(tmp_path / name.lower()))


def _setup(*, orchestrator=False, parent=True, **config):
    """A project agent a1 on PROJ (idle), and its worker a1 on FEAT."""
    engine, clock = _engine(**config)
    engine.worktree_service.worktrees.append(worktree(PROJ, "proj", is_main=False))
    engine.status.mark_dirty()
    orch = _orchestrator(engine) if orchestrator else None
    lead = _agent(engine, PROJ, "a1", "waiting") if parent else None
    engine._tokens["tok-lead"] = (PROJ, "a1")
    engine._tokens["tok-worker"] = (FEAT, "a1")
    engine.overlay.set_spawned(KEY, "a1", "agent:a1", NOW, path=PROJ)
    _agent(engine, FEAT, "a1", "running")
    return engine, clock, lead, orch


def _woken(session):
    return [c.args[0] for c in session.send_input.await_args_list]


def _gone(engine, path, agent_id):
    """Its process exited (its session stays listed)."""
    engine.get_session(path, agent_id).running = False


async def _finish(engine):
    _agent(engine, FEAT, "a1", "completed")
    await _pass(engine)


async def test_spawn_with_an_agents_token_records_it_and_its_worktree():
    engine, _, _, _ = _setup()
    engine.overlay.spawned.clear()
    engine.spawn_agent = AsyncMock(return_value=SimpleNamespace(agent_id="a7", worktree_path=FEAT))
    await EngineMethods(engine).spawn_agent({"worktree_path": FEAT, "caller": "tok-lead"})
    assert engine.overlay.spawned_by(KEY) == {"a7": "agent:a1"}
    assert engine.overlay.spawners(KEY) == {"a7": ("agent:a1", PROJ)}


async def test_a_finished_worker_is_held_for_the_agent_that_spawned_it():
    engine, _, lead, orch = _setup(orchestrator=True, hold_spawned_ttl_min=30)
    await _finish(engine)
    row = _row(engine)
    hold = row["hold"]
    assert (hold["holder"], hold["holder_path"], hold["auto"]) == ("agent:a1", PROJ, True)
    assert hold["until"] == NOW + 1800
    assert (row["zone"], row["state"], row["holder"]) == (
        "in_flight", "agent a1 · checking agent a1's work", "agent",
    )
    assert row["agents"][0]["spawned_by"] == "agent:a1"
    # The parent is woken, not the orchestrator.
    [text] = _woken(lead)
    assert text.startswith(f"Item {KEY}: agent a1 (spawned by you) — agent finished: ")
    assert "held for you until" in text and "orchestrator_release" in text
    assert _woken(orch) == []
    assert "held by agent a1 until" in _timeline(engine)[-1]
    # Not on the orchestrator's queue, and not with the user.
    assert engine.claims.queue() == []
    assert "done" not in [i["kind"] for i in engine.actionables.list()["items"]
                          if i["work_item"] == KEY]


async def test_the_parent_is_woken_only_once_its_turn_is_over():
    engine, _, lead, _ = _setup()
    _agent(engine, PROJ, "a1", "running")
    await _finish(engine)
    assert _row(engine)["hold"]["holder"] == "agent:a1"
    assert _woken(lead) == []
    _agent(engine, PROJ, "a1", "waiting")
    await _pass(engine)
    assert len(_woken(lead)) == 1


async def test_parent_gone_at_finish_holds_for_the_orchestrator():
    engine, _, lead, orch = _setup(orchestrator=True)
    _gone(engine, PROJ, "a1")
    await _finish(engine)
    hold = _row(engine)["hold"]
    assert (hold["holder"], hold.get("holder_path")) == ("orchestrator", None)
    assert _row(engine)["state"] == "orchestrator · checking agent a1's work"
    assert _woken(orch)[0].startswith(f"Item {KEY}: agent a1 (spawned by you)")
    assert _woken(lead) == []


async def test_neither_parent_nor_orchestrator_leaves_it_to_the_user():
    engine, _, _, _ = _setup(parent=False)
    await _finish(engine)
    row = _row(engine)
    assert (row["hold"], row["level"], row["state"]) == (None, "deep", "review: agent finished")


async def test_parent_gone_while_holding_passes_the_hold_to_the_orchestrator():
    engine, clock, lead, orch = _setup(orchestrator=True)
    await _finish(engine)
    until = _row(engine)["hold"]["until"]
    _gone(engine, PROJ, "a1")
    clock.now += 60
    await _pass(engine)
    hold = _row(engine)["hold"]
    assert (hold["holder"], hold["until"]) == ("orchestrator", until)
    assert _woken(orch)[0].startswith(f"Item {KEY}: agent a1, which held it")
    assert "agent a1 is gone: held by the orchestrator" in _timeline(engine)[-1]
    # Same TTL: unanswered, it goes to the user.
    clock.now = until
    row = _row(engine)
    assert (row["level"], row["state"]) == ("round", "orchestrator did not respond")


async def test_parent_gone_while_holding_with_no_orchestrator_goes_to_the_user():
    engine, clock, _, _ = _setup()
    await _finish(engine)
    _gone(engine, PROJ, "a1")
    clock.now += 60
    row = _row(engine)
    assert row["hold"] is None
    assert (row["level"], row["state"]) == ("round", "delegation lapsed")


async def test_an_unreleased_agent_hold_lapses_to_the_user():
    engine, clock, _, _ = _setup(hold_spawned_ttl_min=30)
    await _finish(engine)
    clock.now += 1800
    row = _row(engine)
    assert (row["level"], row["state"]) == ("round", "agent a1 did not respond")


async def test_the_agent_releases_its_own_hold():
    engine, _, _, _ = _setup()
    await _finish(engine)
    result = await EngineMethods(engine).orchestrator_release(
        {"key": KEY, "outcome": "done", "note": "verified", "caller": "tok-lead"}
    )
    assert result["hold"]["holder"] == "agent:a1"
    row = _row(engine)
    assert (row["hold"], row["zone"], row["note"]["text"]) == (None, "in_flight", "agent a1: verified")
    assert row["note"]["by"] == "agent:a1"
    assert _timeline(engine)[-1] == "agent a1 done: verified"
    # Twice: nothing to release, not an error.
    again = await EngineMethods(engine).orchestrator_release(
        {"key": KEY, "outcome": "done", "caller": "tok-lead"}
    )
    assert again["outcome"] == "nothing_to_release"


async def test_the_agent_renews_its_own_hold_without_widening_it():
    engine, _, _, _ = _setup()
    await _finish(engine)
    before = engine.claims.holds[KEY]
    result = await EngineMethods(engine).orchestrator_hold(
        {"key": KEY, "note": "running the suite", "ttl_s": 3600, "caller": "tok-lead"}
    )
    after = engine.claims.holds[KEY]
    assert result["hold"]["holder"] == "agent:a1"
    assert (after.items, after.agent, after.holder_path) == (before.items, before.agent, PROJ)
    assert _row(engine)["state"] == "agent a1 · running the suite"


async def test_others_cannot_release_or_renew_an_agents_hold():
    engine, _, _, _ = _setup(orchestrator=True)
    await _finish(engine)
    methods = EngineMethods(engine)
    with pytest.raises(ValueError, match=f"Only agent a1 \\({PROJ}\\) releases {KEY}"):
        await methods.orchestrator_release({"key": KEY, "outcome": "done", "caller": "tok-orch"})
    with pytest.raises(ValueError, match="only it renews it"):
        await methods.orchestrator_hold({"key": KEY, "note": "mine", "caller": "tok-orch"})
    # Another agent (the worker itself) neither.
    with pytest.raises(ValueError, match="Only agent a1"):
        await methods.orchestrator_release({"key": KEY, "outcome": "done", "caller": "tok-worker"})
    with pytest.raises(ValueError, match="an agent only renews a hold it holds"):
        await methods.orchestrator_hold({"key": KEY, "note": "mine", "caller": "tok-worker"})
    assert engine.claims.holds[KEY].holder == "agent:a1"


async def test_an_agent_cannot_release_the_orchestrators_holds_or_hold_anything_else():
    engine, _, _, orch = _setup(orchestrator=True)
    methods = EngineMethods(engine)
    await methods.orchestrator_hold({"key": KEY, "note": "waiting on the merge", "caller": "tok-orch"})
    with pytest.raises(ValueError, match="Only the orchestrator releases"):
        await methods.orchestrator_release({"key": KEY, "outcome": "done", "caller": "tok-lead"})
    with pytest.raises(ValueError, match="an agent only renews a hold it holds"):
        await methods.orchestrator_hold({"key": PROJ_KEY, "note": "mine", "caller": "tok-lead"})
    # A user's pass is not the agent's either.
    await methods.orchestrator_release({"key": KEY, "outcome": "done", "caller": "tok-orch"})
    engine.claims.claim(PROJ_KEY)
    with pytest.raises(ValueError, match="Only the orchestrator releases"):
        await methods.orchestrator_release({"key": PROJ_KEY, "outcome": "done", "caller": "tok-lead"})
    # The user takes an agent's hold back as any other.
    await _finish(engine)
    assert engine.claims.holds[KEY].holder == "agent:a1"
    await methods.status_gesture({"key": KEY, "kind": "clear"})
    assert _row(engine)["hold"] is None
