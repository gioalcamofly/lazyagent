"""A merged or closed PR never hides a live question: an ask (a brief, an
approval, a question, needs_user, a failure while it works) puts the row back
in the inbox; the dead PR's own news and a plain finished turn do not."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest

from lazyagent.engine.events import AGENT_EXITED
from lazyagent.engine.methods import EngineMethods
from lazyagent.models import AgentStatus, PrInfo
from tests.engine.test_decisions import BRIEF
from tests.engine.test_home_polish import (
    FEAT, GREEN, KEY, NOW, RED, _agent, _drop, _engine, _orchestrator,
)

pytestmark = pytest.mark.asyncio

MERGED_AT = "2023-11-14T22:13:20Z"  # NOW


def _pr(engine, state="MERGED", checks=GREEN, **kw):
    kw.setdefault("closed_at", "" if state == "OPEN" else MERGED_AT)
    engine.worktree_service._pr_infos[FEAT] = PrInfo(7, "Feat", state, list(checks), **kw)


def _worker(engine, status="waiting", question="", agent="a1", detail=""):
    _agent(engine, FEAT, agent, status, detail)
    engine.registry.states[FEAT][agent].question = question
    engine._tokens[f"tok-{agent}"] = (FEAT, agent)
    engine.head_sha = AsyncMock(return_value=None)


def _row(engine):
    engine.status.flush()
    return next(r for r in engine.status.list(include_done=True)["rows"] if r["key"] == KEY)


def _said(engine):
    row = _row(engine)
    return row["ball"], row["zone"], row["state"]


DONE = ("done", "in_flight", "merged")


# --- What reopens it -----------------------------------------------------------


@pytest.mark.parametrize("state, said", [("MERGED", "merged"), ("CLOSED", "PR closed")])
async def test_a_question_after_the_close_reaches_the_inbox(state, said):
    engine, clock = _engine()
    _pr(engine, state)
    _worker(engine)
    assert _said(engine) == ("done", "in_flight", said)
    clock.now += 60
    _worker(engine, question="Shall I send it?")
    row = _row(engine)
    assert (row["ball"], row["zone"], row["level"]) == ("you", "inbox", "round")
    assert row["state"].startswith("answer: Shall I send")
    assert KEY not in engine.overlay.closed
    # Answered: it works, then it is done again.
    _worker(engine, "running")
    assert _said(engine) == ("agent", "in_flight", f"working · {said}")
    _worker(engine)
    assert _said(engine) == ("done", "in_flight", said)


@pytest.mark.parametrize("status, detail, level, state", [
    ("waiting_for_approval", "Bash", "now", "approve: Bash"),
    ("waiting_for_user", "Which env?", "now", "answer: Which env?"),
    ("failed", "", "round", "agent failed"),
    ("possibly_hanged", "", "round", "agent may hang"),
])
async def test_what_an_agent_waits_for_reaches_the_inbox(status, detail, level, state):
    engine, _ = _engine()
    _pr(engine)
    _worker(engine, status, detail=detail)
    row = _row(engine)
    assert (row["zone"], row["level"], row["state"]) == ("inbox", level, state)


async def test_an_open_brief_survives_the_merge_and_its_answer_closes_the_row():
    engine, clock = _engine()
    _pr(engine, "OPEN")
    _worker(engine)
    methods = EngineMethods(engine)
    did = (await methods.request_decision({**BRIEF, "caller": "tok-a1"}))["decision"]["id"]
    _pr(engine)
    clock.now += 60
    row = _row(engine)
    assert (row["zone"], row["needs_you"]["items"][0]["kind"]) == ("inbox", "decision")
    assert engine.decisions.get(did)["state"] == "open"
    await methods.decision_answer({"id": did, "choice": "A"})
    assert _said(engine) == DONE
    assert engine.decisions.get(did)["state"] == "answered"


async def test_a_brief_whose_agent_is_gone_expires_with_the_merge():
    engine, _ = _engine()
    _pr(engine, "OPEN")
    _worker(engine)
    did = (await EngineMethods(engine).request_decision(
        {**BRIEF, "caller": "tok-a1"}))["decision"]["id"]
    _drop(engine, FEAT, "a1")
    _pr(engine)
    assert _said(engine) == DONE
    assert engine.decisions.get(did)["state"] == "expired"


async def test_a_parked_brief_waits_through_the_merge():
    engine, clock = _engine()
    _pr(engine, "OPEN")
    _worker(engine)
    methods = EngineMethods(engine)
    did = (await methods.request_decision({**BRIEF, "caller": "tok-a1"}))["decision"]["id"]
    engine.actionables.mark(f"Decision:{did}", "park", until=clock.now + 3600)
    _pr(engine)
    assert _said(engine) == DONE
    assert engine.decisions.get(did)["state"] == "open"
    clock.now += 3601
    assert _row(engine)["zone"] == "inbox"


async def test_a_parked_row_stays_parked_while_an_ask_waits_there():
    engine, clock = _engine()
    _pr(engine, "OPEN")
    _worker(engine)
    methods = EngineMethods(engine)
    did = (await methods.request_decision({**BRIEF, "caller": "tok-a1"}))["decision"]["id"]
    await methods.status_gesture({"key": KEY, "kind": "park", "until": "indefinite"})
    _pr(engine)
    assert _row(engine)["zone"] == "parked"
    assert engine.decisions.get(did)["state"] == "open"
    await methods.decision_withdraw({"id": did, "caller": "tok-a1"})
    assert _said(engine) == DONE


async def test_needs_user_counts_only_when_said_after_the_close():
    engine, clock = _engine()
    clock.now = NOW - 600
    _pr(engine, "OPEN")
    _worker(engine)
    methods = EngineMethods(engine)
    await methods.status_report({"note": "ready: please merge", "needs_user": True,
                                 "caller": "tok-a1"})
    assert _row(engine)["zone"] == "inbox"
    # Merging it is the answer to that one.
    clock.now = NOW + 60
    _pr(engine)
    assert _said(engine) == DONE
    # It merged, then said this before the engine's next poll knew: a new ask.
    await methods.status_report({"note": "run the migration", "needs_user": True,
                                 "caller": "tok-a1"})
    assert _said(engine)[:2] == ("you", "inbox")
    # The agent goes: its hand-off still waits.
    _drop(engine, FEAT, "a1")
    assert _said(engine)[:2] == ("you", "inbox")


async def test_an_exit_while_it_works_counts_a_quiet_one_does_not():
    for status, zone in (("running", "inbox"), ("waiting", "in_flight")):
        engine, _ = _engine()
        engine.actionables.start()
        _pr(engine)
        _worker(engine, status)
        _row(engine)
        _drop(engine, FEAT, "a1")
        engine.events.emit(AGENT_EXITED, {"worktree_path": FEAT, "agent_id": "a1",
                                          "exit_code": 1, "stopped": False})
        assert _row(engine)["zone"] == zone, status


async def test_what_the_orchestrator_hands_back_counts():
    engine, _ = _engine()
    _orchestrator(engine)
    _pr(engine, "OPEN")
    _worker(engine)
    engine.claims.hold(KEY, "checking")
    _pr(engine)
    engine.claims.release(KEY, "returned", "pick a release day")
    assert _said(engine)[:2] == ("you", "inbox")


# --- What does not -------------------------------------------------------------


async def test_the_dead_prs_news_and_a_finished_turn_do_not():
    engine, _ = _engine()
    _pr(engine, checks=RED, review_decision="CHANGES_REQUESTED", mergeable="CONFLICTING")
    _worker(engine)
    assert _said(engine) == DONE
    assert engine.actionables.list()["items"] == []
    # An open PR whose head is already in the target: the same.
    _pr(engine, "OPEN", checks=RED, review_decision="CHANGES_REQUESTED",
        mergeable="CONFLICTING", head_sha="abc")
    engine.status._merged[(KEY, "abc")] = "develop"
    assert _said(engine)[0] == "done"
    assert engine.actionables.list()["items"] == []


async def test_a_running_agent_is_not_simply_done():
    engine, _ = _engine()
    _pr(engine)
    _worker(engine, "running")
    row = _row(engine)
    assert (row["ball"], row["state"], row["holder"]) == ("agent", "working · merged", "agent")


async def test_a_task_that_waited_on_the_merge_can_still_start():
    engine, _ = _engine()
    _pr(engine, url="https://example.com/pull/7")
    _worker(engine, "running")
    rows = engine.status.flush()
    assert engine.status._dependency("https://example.com/pull/7", rows)[0] == "merged"


# --- A row the user closed -----------------------------------------------------


async def test_a_row_the_user_closed_opens_only_for_a_new_ask():
    engine, clock = _engine()
    _worker(engine, question="Shall I send it?")
    assert _row(engine)["zone"] == "inbox"
    clock.now += 60
    methods = EngineMethods(engine)
    await methods.status_gesture({"key": KEY, "kind": "close"})
    assert _said(engine) == ("done", "in_flight", "closed by you")
    clock.now += 60
    assert _said(engine)[0] == "done"
    # The agent works again on its own: still closed; then it asks anew.
    _worker(engine, "running")
    assert _said(engine)[0] == "done"
    clock.now += 60
    _worker(engine, question="And now?")
    assert _said(engine)[:2] == ("you", "inbox")
    _worker(engine)
    assert _said(engine) == ("done", "in_flight", "closed by you")


async def test_an_old_dialog_is_not_routed_again_on_a_closed_row():
    """The orchestrator is asked again about a dialog the user closed over:
    that would be a new record, and reopen the row."""
    engine, clock = _engine()
    _orchestrator(engine, "running")
    _worker(engine, "waiting_for_user", detail="Which env?")
    assert _row(engine)["state"] == "orchestrator · looking"
    clock.now += 60
    await EngineMethods(engine).status_gesture({"key": KEY, "kind": "close"})
    for _ in range(3):
        clock.now += 5
        assert _said(engine) == ("done", "in_flight", "closed by you")
    assert [d["state"] for d in engine.decisions.list()] == ["expired"]


# --- Orchestrators, holds, the first start -------------------------------------


async def test_a_routed_question_shows_who_looks_at_it():
    engine, _ = _engine()
    _orchestrator(engine, "running")
    _pr(engine)
    _worker(engine, "waiting_for_user", detail="Which env?")
    assert _said(engine) == ("agent", "in_flight", "orchestrator · looking")
    assert [d["state"] for d in engine.decisions.list()] == ["open"]


async def test_auto_holds_leave_a_closed_row_alone():
    engine, _ = _engine()
    _orchestrator(engine)
    _pr(engine, checks=RED, review_decision="CHANGES_REQUESTED")
    engine.overlay.set_spawned(KEY, "a1", "orchestrator", NOW)
    _worker(engine)
    assert _said(engine) == DONE and not engine.claims.holds
    _worker(engine, question="Shall I send it?")
    assert _row(engine)["zone"] == "inbox" and not engine.claims.holds


async def test_the_first_start_does_not_bring_back_old_asks(tmp_path):
    """What an engine before this one left hidden on closed rows: a brief of
    the last day shows, an older one expires, an old hand-off ends."""
    path = tmp_path / "overlay.json"
    old, _ = _engine()
    _worker(old)
    methods = EngineMethods(old)
    for _ in range(2):
        await methods.request_decision({**BRIEF, "caller": "tok-a1"})
    await methods.status_report({"note": "look", "needs_user": True, "caller": "tok-a1"})
    old.overlay._path = path
    old.overlay.close(KEY, "merged", NOW - 5 * 86400, None)
    old.overlay.decisions["d1"]["created_at"] = NOW - 3 * 86400
    old.overlay.decisions["d2"]["created_at"] = NOW - 3600
    old.overlay.save()
    assert json.loads(path.read_text())["closed"]

    engine, _ = _engine()
    engine.overlay.open(path)
    _pr(engine, closed_at="2023-11-09T22:13:20Z")
    _worker(engine)  # restored
    row = _row(engine)
    assert engine.decisions.get("d1")["state"] == "expired"
    assert engine.decisions.get("d2")["state"] == "open"
    assert [i["id"] for i in row["needs_you"]["items"] if i["kind"] == "decision"] == ["Decision:d2"]

    # With nobody to answer to, nothing at all.
    engine, _ = _engine()
    engine.overlay.open(path)
    _pr(engine, closed_at="2023-11-09T22:13:20Z")
    assert _said(engine) == DONE


async def test_agent_status_values_used_here_exist():
    assert AgentStatus("possibly_hanged") is AgentStatus.POSSIBLY_HANGED
