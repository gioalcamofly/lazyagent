"""A worker's hand-off (``status_report`` with ``needs_user``) outlives its
agent: stopped or exited, the Round item and its note stay until the user
acts on it (dismiss, answer, a look, taking a gesture back, a new agent in
the worktree) or the item closes. Stops and restorable dismissals are steps
on the item's timeline, with who did them."""

from __future__ import annotations

import pytest

from lazyagent.engine.events import AGENT_SPAWNED
from lazyagent.engine.manifest import Entry, Manifest
from lazyagent.engine.methods import EngineMethods
from lazyagent.engine.registry import ORCHESTRATOR_KEY
from tests.engine.test_overlay import (
    FEAT,
    KEY,
    NOW,
    _agent,
    _drop,
    _engine,
    _pr,
    _report,
    _row,
    _timeline,
)

pytestmark = pytest.mark.asyncio

NOTE = "PR up, ready for your review"


def _items(engine):
    engine.status.flush()
    return [(i["kind"], i["detail"]) for i in engine.actionables.list()["items"]
            if i["work_item"] == KEY and i["kind"] == "report"]


async def _handed_off(engine, clock):
    """a1 hands off and its turn ends."""
    _agent(engine, FEAT, "a1", "running")
    await _report(engine, note=NOTE, needs_user=True)
    _agent(engine, FEAT, "a1", "waiting")
    clock.now += 5
    assert _items(engine) == [("report", NOTE)]


def _orchestrator(engine):
    engine._tokens["tok-orch"] = (ORCHESTRATOR_KEY, "")


# --- The hand-off survives -----------------------------------------------------


async def test_the_hand_off_survives_stop_agent():
    engine, clock = _engine()
    await _handed_off(engine, clock)
    _orchestrator(engine)
    await EngineMethods(engine).stop_agent(
        {"worktree_path": FEAT, "agent_id": "a1", "caller": "tok-orch"})
    assert "a1" not in engine.agent_ids(FEAT)
    for _ in range(3):
        clock.now += 30
        assert _items(engine) == [("report", NOTE)]
    row = _row(engine)
    assert (row["level"], row["state"]) == ("round", "needs you: PR up, ready…")
    assert row["note"]["text"] == NOTE


async def test_the_hand_off_survives_an_agent_exit():
    engine, clock = _engine()
    await _handed_off(engine, clock)
    _drop(engine, FEAT, "a1")
    clock.now += 60
    assert _items(engine) == [("report", NOTE)]
    assert engine.overlay.reports[KEY]["needs_user"] is True


async def test_a_gone_agents_ball_still_ends():
    engine, clock = _engine()
    _agent(engine, FEAT, "a1", "running")
    await _report(engine, note="rebasing", ball="agent")
    _drop(engine, FEAT, "a1")
    _row(engine)
    assert engine.overlay.reports[KEY]["ball"] is None


# --- What ends it ---------------------------------------------------------------


async def _gone(engine, clock):
    await _handed_off(engine, clock)
    _drop(engine, FEAT, "a1")
    clock.now += 5
    assert _items(engine) == [("report", NOTE)]


async def test_dismissing_it_ends_it_and_undismiss_brings_it_back():
    engine, clock = _engine()
    await _gone(engine, clock)
    [item] = [i for i in engine.actionables.list()["items"] if i["kind"] == "report"]
    engine.actionables.mark(item["id"], "dismiss")
    assert engine.overlay.reports[KEY]["needs_user"] is False
    assert _items(engine) == []
    engine.actionables.mark(item["id"], "undismiss")
    assert _items(engine) == [("report", NOTE)]


async def test_parking_it_hides_it_until_the_park_ends():
    engine, clock = _engine()
    await _gone(engine, clock)
    [item] = [i for i in engine.actionables.list()["items"] if i["kind"] == "report"]
    engine.actionables.mark(item["id"], "park", until=clock.now + 600)
    assert _items(engine) == []
    clock.now += 601
    assert _items(engine) == [("report", NOTE)]


async def test_a_look_at_the_item_ends_it():
    engine, clock = _engine()
    await _gone(engine, clock)
    methods = EngineMethods(engine)
    # A look at another item, or a look from before the report, is not one.
    await methods.status_seen({"key": "repo:fix"})
    await methods.status_seen({"key": KEY, "at": NOW - 10})
    assert _items(engine) == [("report", NOTE)]
    await methods.status_seen({"key": KEY})
    assert _items(engine) == []
    assert engine.overlay.reports[KEY]["note"] == NOTE


async def test_the_desktops_seed_of_a_never_seen_row_is_not_a_look_at_it():
    """The desktop marks a row seen on its own while its ``seen_at`` is null
    (at every start): that first mark keeps the hand-off; a look after it
    ends it."""
    engine, clock = _engine()
    await _gone(engine, clock)
    assert _row(engine)["seen_at"] is None
    methods = EngineMethods(engine)
    await methods.status_seen({"key": KEY, "at": clock.now})
    assert _items(engine) == [("report", NOTE)]
    clock.now += 5
    await methods.status_seen({"key": KEY})
    assert _items(engine) == []


async def test_mark_all_seen_is_not_a_look_at_it():
    engine, clock = _engine()
    await _gone(engine, clock)
    await EngineMethods(engine).status_seen({})
    assert _items(engine) == [("report", NOTE)]


async def test_answering_another_agent_there_ends_it():
    engine, clock = _engine()
    await _gone(engine, clock)
    _agent(engine, FEAT, "a2", "waiting")
    # a2 was there already: its being there is not an answer.
    assert _items(engine) == [("report", NOTE)]
    await engine.send_agent_input(FEAT, "a2", "review is done, merge it")
    assert _items(engine) == []


async def test_taking_back_a_gesture_ends_it():
    engine, clock = _engine()
    await _gone(engine, clock)
    methods = EngineMethods(engine)
    await methods.status_gesture({"key": KEY, "kind": "park", "until": clock.now + 600})
    await methods.status_gesture({"key": KEY, "kind": "undo", "what": "park"})
    assert _items(engine) == []


async def test_clear_with_only_the_hand_off_ends_it():
    engine, clock = _engine()
    await _gone(engine, clock)
    await EngineMethods(engine).status_gesture({"key": KEY, "kind": "clear"})
    assert _items(engine) == []


@pytest.mark.parametrize("same_id", [False, True], ids=["spawned", "restored"])
async def test_a_new_agent_in_the_worktree_ends_it(same_id):
    engine, clock = _engine()
    await _gone(engine, clock)
    engine.status.start()
    try:
        new = "a1" if same_id else "a2"
        _agent(engine, FEAT, new, "running")
        engine.events.emit(AGENT_SPAWNED, {"worktree_path": FEAT, "agent_id": new})
        assert engine.overlay.reports[KEY]["needs_user"] is False
        assert _items(engine) == []
    finally:
        engine.status.stop()


async def test_a_spawn_in_another_worktree_does_not_end_it():
    engine, clock = _engine()
    await _gone(engine, clock)
    engine.status.start()
    try:
        _agent(engine, "/tmp/repo-fix", "a2", "running")
        engine.events.emit(AGENT_SPAWNED, {"worktree_path": "/tmp/repo-fix", "agent_id": "a2"})
        assert _items(engine) == [("report", NOTE)]
    finally:
        engine.status.stop()


async def test_the_merge_ends_it():
    engine, clock = _engine()
    await _gone(engine, clock)
    engine.worktree_service._pr_infos[FEAT] = _pr(state="MERGED")
    _row(engine)
    _row(engine)
    assert engine.overlay.reports[KEY]["needs_user"] is False


async def test_a_live_agents_report_keeps_its_rules():
    """A look or a dismissal does not answer a live agent: its next turn
    does."""
    engine, clock = _engine()
    await _handed_off(engine, clock)
    await EngineMethods(engine).status_seen({"key": KEY})
    assert _items(engine) == [("report", NOTE)]
    [item] = [i for i in engine.actionables.list()["items"] if i["kind"] == "report"]
    engine.actionables.mark(item["id"], "dismiss")
    assert engine.overlay.reports[KEY]["needs_user"] is True


# --- Timeline steps ---------------------------------------------------------------


@pytest.mark.parametrize(("caller", "actor", "by"), [
    ("tok-orch", "orchestrator", "orchestrator"),
    (None, "user", "user"),
    ("tok-a2", "agent:a2", "agent a2"),
])
async def test_stop_agent_is_a_step_with_its_actor(caller, actor, by):
    engine, _ = _engine()
    _agent(engine, FEAT, "a1", "running")
    _agent(engine, FEAT, "a2", "running")
    _orchestrator(engine)
    params = {"worktree_path": FEAT, "agent_id": "a1"}
    if caller is not None:
        params["caller"] = caller
    await EngineMethods(engine).stop_agent(params)
    assert ("agent", actor, f"agent a1 stopped by {by}") in _timeline(engine)


async def test_an_engine_stop_is_the_engines_step():
    engine, _ = _engine()
    _agent(engine, FEAT, "a1", "running")
    engine.stop_agent(FEAT, "a1")
    assert ("agent", "engine", "agent a1 stopped by engine") in _timeline(engine)


async def test_close_with_stop_agents_is_the_users_stop():
    engine, _ = _engine()
    _agent(engine, FEAT, "a1", "running")
    await EngineMethods(engine).status_gesture(
        {"key": KEY, "kind": "close", "stop_agents": True})
    assert ("agent", "user", "agent a1 stopped by user") in _timeline(engine)


@pytest.mark.parametrize(("caller", "actor"), [(None, "user"), ("tok-orch", "orchestrator")])
async def test_dismissing_a_restorable_agent_is_a_step(tmp_path, caller, actor):
    engine, _ = _engine()
    _orchestrator(engine)
    engine.manifest = Manifest(tmp_path / "manifest.json", repo_root="/tmp/repo")
    engine.manifest.restorable["r1"] = Entry(
        id="r1", worktree_path=FEAT, agent_id="a3", kind="agent", provider="claude",
        ended_at=NOW - 60)
    params = {"ids": ["r1"]}
    if caller is not None:
        params["caller"] = caller
    result = await EngineMethods(engine).dismiss_restorable(params)
    assert result == {"dismissed": ["r1"]}
    assert ("agent", actor, f"restorable agent a3 dismissed by {actor}") in _timeline(engine)
