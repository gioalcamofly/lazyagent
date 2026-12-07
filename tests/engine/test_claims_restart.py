"""Passes and holds an engine restart ends say so: the engine records them on
every change, and the next engine puts a timeline step and the row's note
on each item, then clears the record. Nothing is held again."""

from __future__ import annotations

import json

import pytest

from lazyagent.engine.claims import claims_path
from lazyagent.engine.methods import EngineMethods
from lazyagent.engine.runtime import state_dir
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


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    for name in ("XDG_STATE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME"):
        monkeypatch.setenv(name, str(tmp_path / name.lower()))


@pytest.fixture
def record(tmp_path):
    path = claims_path("/tmp/repo")
    assert tmp_path in path.parents
    return path


def _started(record, *, proj=False):
    """An engine as Engine.start leaves it: the record opened."""
    engine, clock = _engine()
    if proj:
        engine.worktree_service.worktrees.append(worktree(PROJ, "proj", is_main=False))
        engine.status.mark_dirty()
    engine.claims.open(record)
    return engine, clock


def _recorded(record):
    return json.loads(record.read_text())["claims"]


async def test_a_hold_a_restart_ends_shows_on_the_timeline_and_the_row(record):
    engine, _ = _started(record)
    _orchestrator(engine)
    engine.claims.hold(KEY, "verifying tests")
    [entry] = _recorded(record)
    assert (entry["key"], entry["kind"], entry["holder"], entry["note"]) == (
        KEY, "hold", "orchestrator", "verifying tests",
    )
    assert entry["until"] == NOW + 7200
    assert oct(record.stat().st_mode & 0o777) == "0o600"

    # A restart: a new engine, nothing in its memory.
    again, clock = _started(record)
    clock.now += 600
    assert _timeline(again)[-1] == "orchestrator's hold ended: engine restarted"
    row = _row(again)
    assert row["hold"] is None and row["claim"] is None
    assert row["note"]["text"] == "orchestrator: hold ended: engine restarted"
    assert _recorded(record) == []
    # Not held again, and nobody woken: the item is its own again.
    assert again.claims.holds == {} and again.claims._wakes == []
    assert again.claims.returned == {}


async def test_a_hold_past_its_until_lapsed_while_the_engine_was_stopped(record):
    engine, _ = _started(record)
    _orchestrator(engine)
    engine.claims.hold(KEY, "waiting on the merge", ttl_s=600)

    engine2, clock = _engine()
    clock.now += 601
    engine2.claims.open(record)
    assert _timeline(engine2)[-1] == "orchestrator's hold lapsed while the engine was stopped"
    assert _row(engine2)["note"]["text"] == "orchestrator: hold lapsed while the engine was stopped"
    assert _recorded(record) == []


async def test_an_agents_hold_names_the_agent(record):
    engine, _ = _started(record, proj=True)
    _agent(engine, PROJ, "a3", "waiting")
    engine.claims.hold(KEY, "checking a worker", holder="agent:a3", holder_path=PROJ)
    [entry] = _recorded(record)
    assert (entry["holder"], entry["holder_path"]) == ("agent:a3", PROJ)

    again, _ = _started(record, proj=True)
    assert _timeline(again)[-1] == "agent a3's hold ended: engine restarted"
    assert _row(again)["note"]["text"] == "agent a3: hold ended: engine restarted"


async def test_a_pass_to_the_orchestrator(record):
    engine, _ = _started(record)
    _orchestrator(engine)
    await EngineMethods(engine).status_gesture(
        {"key": KEY, "kind": "delegate", "to": "orchestrator"}
    )
    assert [e["kind"] for e in _recorded(record)] == ["pass"]

    again, _ = _started(record)
    assert _timeline(again)[-1] == "pass to orchestrator ended: engine restarted"
    assert _row(again)["note"]["text"] == "orchestrator: pass ended: engine restarted"


async def test_a_removed_worktree_is_dropped_quietly(record):
    engine, _ = _started(record)
    _orchestrator(engine)
    engine.claims.hold(KEY, "verifying tests")

    again, _ = _engine()
    again.worktree_service.worktrees = [
        w for w in again.worktree_service.worktrees if w.path != FEAT
    ]
    again.claims.open(record)
    assert "engine restarted" not in " ".join(e["text"] for e in again.overlay.entries(KEY))
    assert again.overlay.released == {}
    assert _recorded(record) == []


async def test_every_change_is_recorded_so_a_crash_still_reports(record):
    """No clean shutdown: the record is what the last change left."""
    engine, clock = _started(record)
    _orchestrator(engine)
    methods = EngineMethods(engine)
    engine.claims.hold(KEY, "verifying tests")
    await methods.orchestrator_release({"key": KEY, "outcome": "done", "caller": "tok-orch"})
    assert _recorded(record) == []
    engine.claims.hold(KEY, "verifying again", ttl_s=600)
    assert [e["note"] for e in _recorded(record)] == ["verifying again"]
    # It lapses while the engine runs: no longer recorded either.
    clock.now += 600
    await _pass(engine)
    assert _row(engine)["state"] == "orchestrator did not respond"
    assert _recorded(record) == []
    engine.claims.hold(KEY, "verifying once more")

    # The engine dies here (stop() never runs); the next one reports it.
    again, _ = _started(record)
    assert _timeline(again)[-1] == "orchestrator's hold ended: engine restarted"
    assert _recorded(record) == []


async def test_nothing_recorded_reports_nothing(record):
    _started(record)
    assert _recorded(record) == []
    again, _ = _started(record)
    assert not any("engine" in e["actor"] for e in again.overlay.entries(KEY))
    assert state_dir() in record.parents
