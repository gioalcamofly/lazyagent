"""A Home line shows what the user has to do, not the channel the news came
by: an agent's report (kind ``report``, verb Read) is context once the line
has another open item, which leads it; the line keeps the most urgent level
among its items."""

from __future__ import annotations

import asyncio

from lazyagent.engine.actionables import lead_first
from lazyagent.engine.rules import builtin
from lazyagent.engine.rules.facts import RowContext
from lazyagent.engine.status import Facts, derive
from tests.protocol.golden_cases import FIXED_TIME, _call, _rules_files, _status_engine
from tests.test_ipc import _make_worktree

OWN_REVIEW = """version = 1

[[rule]]
id = "owner_review"
when = 'pr.state == "open" and pr.draft and agents.running == 0'
[rule.then]
ball = "you"
verb = "Review"
action = "open_pr"
state = "draft · your review"
"""


def _item(kind: str, level: str, since: float, **kw) -> dict:
    return {"id": f"{kind}:1", "kind": kind, "level": level, "state": kind, "since": since,
            "blocks_agent": False} | kw


def _rows(engine) -> dict:
    return {r["key"]: r for r in engine.status.list()["rows"]}


def _report(engine, path: str, key: str, note: str, status: str = "completed") -> None:
    """An agent at ``path`` whose report says the user must act."""
    from tests.engine.test_overlay import _agent

    _agent(engine, path, "a9", status)
    engine.overlay.report(key, path, "a9", note=note, ball=None, needs_user=True,
                          label="Agent a9", now=FIXED_TIME - 60)


def test_a_report_goes_behind_every_other_item_and_leads_only_alone():
    report = _item("report", "round", 1.0)
    rule = _item("rule", "round", 2.0, verb="Review")
    review = _item("review", "deep", 3.0)
    approval = _item("approval", "now", 4.0)
    assert [i["kind"] for i in lead_first([report, rule])] == ["rule", "report"]
    assert [i["kind"] for i in lead_first([approval, report, review])] == [
        "approval", "review", "report"]
    assert lead_first([report]) == [report]


def test_the_line_keeps_the_reports_level_under_a_deeper_action():
    items = tuple(lead_first([_item("report", "round", 1.0), _item("review", "deep", 2.0)]))
    facts = Facts("repo:f", "repo", "f", "/f", actionables=items)
    assert RowContext(facts, FIXED_TIME, FIXED_TIME, 24).fact("items.level") == "round"
    derived = derive(facts, FIXED_TIME, FIXED_TIME, stalled_hours=24, catalog=builtin())
    assert (derived.ball, derived.state, derived.level) == ("you", "review", "round")


def test_a_report_and_a_user_rule_item_the_rule_leads_with_its_verb():
    from lazyagent.models import CiCheck, PrInfo

    engine = _status_engine()
    engine.worktree_service._pr_infos["/tmp/repo-docs"] = PrInfo(
        14, "Index the docs", "OPEN", [CiCheck("tests", "COMPLETED", "SUCCESS")],
        "https://example.com/pull/14", review_decision="REVIEW_REQUIRED",
        mergeable="MERGEABLE", is_draft=True)
    with _rules_files({"/home/user/.config/lazyagent/rules.toml": OWN_REVIEW}):
        _report(engine, "/tmp/repo-docs", "repo:docs-index", "Draft PR ready for your review")
        row = _rows(engine)["repo:docs-index"]
        result = asyncio.run(_call(engine, "status_list", {"fields": ["verb", "action"]}))
    items = row["needs_you"]["items"]
    assert [(i["kind"], i.get("verb")) for i in items] == [("rule", "Review"), ("report", None)]
    assert row["needs_you"]["top"] == items[0]["id"]
    assert (row["zone"], row["level"], row["state"]) == ("inbox", "round", "draft · your review")
    assert row["pr"]["draft"] is True
    fields = {r["key"]: r for r in result[2]["result"]["rows"]}["repo:docs-index"]
    assert (fields["verb"], fields["action"]) == ("Review", "open_pr")


def test_a_report_alone_leads_its_line_with_read():
    engine = _status_engine(_make_worktree("/tmp/repo-notes", "notes", is_main=False))
    with _rules_files({}):
        # Still running: no "Your turn" item beside it.
        _report(engine, "/tmp/repo-notes", "repo:notes", "Look at the release notes", "running")
        result = asyncio.run(_call(engine, "status_list", {"fields": ["verb"], "include_done": True}))
    row = {r["key"]: r for r in result[2]["result"]["rows"]}["repo:notes"]
    assert [i["kind"] for i in row["needs_you"]["items"]] == ["report"]
    assert row["verb"] == "Read"


def test_a_finished_agents_report_is_context_for_your_turn():
    engine = _status_engine(_make_worktree("/tmp/repo-notes", "notes", is_main=False))
    with _rules_files({}):
        _report(engine, "/tmp/repo-notes", "repo:notes", "Done, see the summary")
        result = asyncio.run(_call(engine, "status_list", {"fields": ["verb"]}))
    row = {r["key"]: r for r in result[2]["result"]["rows"]}["repo:notes"]
    assert [i["kind"] for i in row["needs_you"]["items"]] == ["done", "report"]
    assert (row["verb"], row["level"]) == ("Review", "round")
