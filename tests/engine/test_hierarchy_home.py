"""Home by owner (proposal 0015, phase H5): a row names the orchestrator
that escalated its brief to the user, ``status_list`` lists the running
orchestrators for Home's strip, and a project orchestrator reports what it
is doing. Off, none of it appears."""

from __future__ import annotations

import pytest

from lazyagent.config import Config
from lazyagent.engine.hierarchy import MAIN
from lazyagent.engine.methods import EngineMethods
from lazyagent.engine.overlay import Overlay
from tests.engine.test_hierarchy_routing import (
    FEAT_KEY,
    FIX,
    FIX_KEY,
    NOW,
    _agent,
    _ask,
    _billing,
    _config,
    _engine,
    _main,
    _row,
)
from tests.engine.test_hierarchy_routing import FEAT as FEAT_PATH


async def _escalate_through_billing(engine, via_main=True):
    _main(engine, "running")
    _billing(engine, "running")
    _agent(engine, FEAT_PATH, "a1")
    did = (await _ask(engine))["decision"]["id"]
    methods = EngineMethods(engine)
    await methods.decision_escalate({"id": did, "note": "product call", "caller": "tok-billing"})
    if via_main:
        await methods.decision_escalate({"id": did, "note": "yours", "caller": "tok-main"})
    return did


@pytest.mark.asyncio
async def test_a_brief_a_project_escalated_names_it_on_the_row():
    engine, _ = _engine()
    await _escalate_through_billing(engine)
    assert _row(engine)["escalated"] == {"by": "billing", "via": ["billing", MAIN]}


@pytest.mark.asyncio
async def test_without_main_in_the_chain_the_project_is_still_named():
    engine, _ = _engine(_config(escalate_via_main=False))
    await _escalate_through_billing(engine, via_main=False)
    assert _row(engine)["escalated"] == {"by": "billing", "via": ["billing"]}


@pytest.mark.asyncio
async def test_a_brief_still_climbing_is_not_escalated_yet():
    engine, _ = _engine()
    await _escalate_through_billing(engine, via_main=False)
    # Main holds it now: not the user's yet.
    assert "escalated" not in _row(engine)


@pytest.mark.asyncio
async def test_mains_own_escalation_is_not_a_climb():
    engine, _ = _engine()
    _main(engine)
    _agent(engine, FIX, "a2")
    did = (await _ask(engine, "a2"))["decision"]["id"]
    await EngineMethods(engine).decision_escalate({"id": did, "note": "yours", "caller": "tok-main"})
    assert "escalated" not in _row(engine, FIX_KEY)


@pytest.mark.asyncio
async def test_an_answered_brief_drops_the_fact():
    engine, _ = _engine()
    did = await _escalate_through_billing(engine)
    await EngineMethods(engine).decision_answer({"id": did, "choice": "A"})
    assert "escalated" not in _row(engine)


@pytest.mark.asyncio
async def test_status_list_lists_the_orchestrators_for_the_strip():
    engine, clock = _engine()
    _main(engine, "running")
    _billing(engine, "running")
    methods = EngineMethods(engine)
    await methods.status_report({"note": "verifying feat", "caller": "tok-billing"})
    await methods.status_report({"note": "planning the week", "caller": "tok-main"})
    await methods.orchestrator_hold({"key": FEAT_KEY, "note": "checking a1's fix",
                                     "minutes": 30, "caller": "tok-billing"})
    strip = engine.status.list()["orchestrators"]
    assert [o["id"] for o in strip] == [MAIN, "billing", "docs"]
    main, billing, docs = strip
    assert (main["alive"], main["report"]["note"], main["path"]) == (True, "planning the week", [])
    assert billing["alive"] and billing["report"] == {"note": "verifying feat", "at": NOW}
    assert billing["path"] == ["billing"] and billing["level"] == "project"
    assert [(h["key"], h["kind"], h["note"]) for h in billing["holds"]] == [
        (FEAT_KEY, "hold", "checking a1's fix")]
    assert main["holds"] == [] and billing["today"] == 0
    assert (docs["alive"], docs["report"]) == (False, None)


@pytest.mark.asyncio
async def test_the_strip_counts_the_briefs_each_answered_today():
    engine, _ = _engine()
    _main(engine, "running")
    _billing(engine, "running")
    _agent(engine, FEAT_PATH, "a1")
    did = (await _ask(engine))["decision"]["id"]
    await EngineMethods(engine).decision_answer({"id": did, "choice": "A", "reason": "the evidence", "caller": "tok-billing"})
    strip = {o["id"]: o for o in engine.status.list()["orchestrators"]}
    assert (strip["billing"]["today"], strip[MAIN]["today"]) == (1, 0)


def test_a_project_report_survives_a_restart(tmp_path):
    path = tmp_path / "overlay.json"
    overlay = Overlay()
    overlay.open(path)
    overlay.report_project("billing", "base sync", NOW)
    overlay.save()
    again = Overlay()
    again.open(path)
    assert again.orch_reports == {"billing": {"note": "base sync", "at": NOW}}


def test_no_report_saves_nothing_new(tmp_path):
    path = tmp_path / "overlay.json"
    overlay = Overlay()
    overlay.open(path)
    overlay.report_orchestrator("main's", NOW)
    overlay.save()
    assert "orch_reports" not in path.read_text()


@pytest.mark.asyncio
async def test_off_rows_and_the_list_stay_as_they_were():
    engine, _ = _engine(Config())
    _main(engine)
    _agent(engine, FIX, "a2")
    did = (await _ask(engine, "a2"))["decision"]["id"]
    await EngineMethods(engine).decision_escalate({"id": did, "note": "yours", "caller": "tok-main"})
    result = engine.status.list()
    assert "orchestrators" not in result
    assert all("escalated" not in r for r in result["rows"])


@pytest.mark.asyncio
async def test_an_item_a_project_hands_back_names_it_on_the_row():
    """Not only briefs climb (H8): a hold a project orchestrator hands back
    to the user reads "⇡ escalated by" it, as a brief it escalated does."""
    engine, _ = _engine()
    _main(engine, "running")
    _billing(engine, "running")
    _agent(engine, FEAT_PATH, "a1")
    methods = EngineMethods(engine)
    await methods.orchestrator_hold({"key": FEAT_KEY, "note": "verifying", "caller": "tok-billing"})
    assert "escalated" not in _row(engine)
    await methods.orchestrator_release({"key": FEAT_KEY, "outcome": "returned",
                                        "note": "CI red, needs a product call",
                                        "caller": "tok-billing"})
    assert _row(engine)["escalated"] == {"by": "billing", "via": ["billing"]}


@pytest.mark.asyncio
async def test_an_item_main_hands_back_is_not_a_climb():
    engine, _ = _engine()
    _main(engine, "running")
    _agent(engine, FIX, "a2")
    methods = EngineMethods(engine)
    await methods.orchestrator_hold({"key": FIX_KEY, "note": "verifying", "caller": "tok-main"})
    await methods.orchestrator_release({"key": FIX_KEY, "outcome": "returned",
                                        "note": "yours", "caller": "tok-main"})
    assert "escalated" not in _row(engine, FIX_KEY)
