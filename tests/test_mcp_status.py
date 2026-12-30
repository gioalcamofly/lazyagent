"""The MCP status_list tool, and the spawn caps through spawn_agent, end to
end: an agent's own lazyagent MCP server (its token from the mcp-config the
engine wrote) over the legacy IPC socket, to an engine running real PTYs."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from lazyagent import mcp_server
from lazyagent.agent_providers import AGENT_TOKEN_ENV
from lazyagent.config import Config, OrchestratorConfig
from lazyagent.models import AgentState, AgentStatus
from tests.test_mcp_notes import _as_agent, engine  # noqa: F401 (fixture)

pytestmark = pytest.mark.asyncio


async def test_status_list_answers_with_rows_and_a_ready_table(engine, monkeypatch):
    feat = engine.feat
    orchestrator = await engine.spawn_agent("", kind="orchestrator")
    await engine.spawn_agent(feat)
    _as_agent(engine, orchestrator, monkeypatch)

    result = await mcp_server.status_list()

    [row] = result["rows"]
    assert (row["branch"], row["worktree_path"]) == ("feat", feat)
    assert row["ball"] in ("agent", "you")
    assert result["counts"]["not_started"] == 0
    lines = result["table"].splitlines()
    # The fake has no gh: once the PR poller's first round ran, a line under
    # the counts says so.
    if lines[1].startswith("GitHub"):
        assert lines.pop(1) == "GitHub: gh is not installed (no PR, CI or review data)"
    assert lines[1].split() == ["LEVEL", "ITEM", "BALL", "STATE", "AGE"]
    assert lines[2].split()[1] == "feat"

    monkeypatch.delenv(AGENT_TOKEN_ENV)  # a session lazyagent did not spawn
    assert [r["key"] for r in (await mcp_server.status_list())["rows"]] == [row["key"]]


async def test_actionables_list_shows_the_inbox_with_a_table(engine, monkeypatch):
    feat = engine.feat
    orchestrator = await engine.spawn_agent("", kind="orchestrator")
    _as_agent(engine, orchestrator, monkeypatch)
    engine.registry.states.setdefault(feat, {})["a9"] = AgentState(
        status=AgentStatus.WAITING_FOR_APPROVAL, agent_id="a9", detail="Bash"
    )

    result = await mcp_server.actionables_list()

    [item] = [i for i in result["items"] if i["agent_id"] == "a9"]
    assert (item["kind"], item["level"], item["work_item"]) == ("approval", "now", "repo:feat")
    assert result["table"].splitlines()[0].startswith("NOW 1")
    assert "Needs approval: feat · Agent a9 · Bash" in result["table"]
    [row] = (await mcp_server.status_list())["rows"]
    assert row["needs_you"]["top"] == item["id"]


async def test_actionables_list_leaves_out_a_held_item_unless_asked(engine, monkeypatch):
    feat = engine.feat
    orchestrator = await engine.spawn_agent("", kind="orchestrator")
    _as_agent(engine, orchestrator, monkeypatch)
    engine.registry.states.setdefault(feat, {})["a9"] = AgentState(
        status=AgentStatus.COMPLETED, agent_id="a9"
    )
    assert [i["kind"] for i in (await mcp_server.actionables_list())["items"]] == ["done"]

    engine.claims.hold("repo:feat", "verifying tests")

    result = await mcp_server.actionables_list()
    assert result["items"] == []
    assert "nothing needs you" in result["table"]
    [item] = (await mcp_server.actionables_list(include_held=True))["items"]
    assert item["held_by"]["note"] == "verifying tests"


async def test_the_orchestrator_releases_an_item_passed_to_it(engine, monkeypatch):
    feat = engine.feat
    orchestrator = await engine.spawn_agent("", kind="orchestrator")
    await engine.spawn_agent(feat)
    engine.claims.claim("repo:feat")
    _as_agent(engine, orchestrator, monkeypatch)
    [row] = (await mcp_server.status_list())["rows"]
    assert (row["state"], row["claim"]["holder"]) == ("orchestrator · looking", "orchestrator")

    result = await mcp_server.orchestrator_release("repo:feat", "returned", "pick a db")

    assert (result["outcome"], result["claim"]["key"]) == ("returned", "repo:feat")
    [row] = (await mcp_server.status_list())["rows"]
    assert (row["level"], row["state"], row["claim"]) == ("round", "pick a db", None)
    monkeypatch.delenv(AGENT_TOKEN_ENV)
    with pytest.raises(Exception, match="Only the orchestrator"):
        await mcp_server.orchestrator_release("repo:feat", "done")


async def test_the_orchestrator_holds_an_item_while_it_verifies_it(engine, monkeypatch):
    feat = engine.feat
    orchestrator = await engine.spawn_agent("", kind="orchestrator")
    await engine.spawn_agent(feat)
    _as_agent(engine, orchestrator, monkeypatch)

    result = await mcp_server.orchestrator_hold("repo:feat", "verifying tests", 600)

    assert (result["hold"]["note"], result["hold"]["by"]) == ("verifying tests", "orchestrator")
    [row] = (await mcp_server.status_list())["rows"]
    # Its agent at work has the ball (I4i): the hold is the row's note.
    assert (row["zone"], row["ball"], row["hold"]["note"]) == ("in_flight", "agent", "verifying tests")
    result = await mcp_server.orchestrator_release("repo:feat", "done", "tests pass")
    assert (result["claim"], result["hold"]["key"]) == (None, "repo:feat")
    [row] = (await mcp_server.status_list())["rows"]
    assert (row["hold"], row["note"]["text"]) == (None, "orchestrator: tests pass")
    monkeypatch.delenv(AGENT_TOKEN_ENV)
    with pytest.raises(Exception, match="Only the orchestrator holds"):
        await mcp_server.orchestrator_hold("repo:feat", "mine")


async def test_spawns_by_an_agent_are_capped_and_the_user_is_not(engine, monkeypatch):
    engine.config = Config(orchestrator=OrchestratorConfig(max_concurrent_agents=1))
    feat = engine.feat
    orchestrator = await engine.spawn_agent("", kind="orchestrator")
    _as_agent(engine, orchestrator, monkeypatch)

    await mcp_server.spawn_agent(feat)
    with pytest.raises(RuntimeError, match=r"\[VALIDATION_ERROR\] spawn refused.*max_concurrent_agents = 1"):
        await mcp_server.spawn_agent(feat)
    assert len(engine.agent_ids(feat)) == 1

    monkeypatch.delenv(AGENT_TOKEN_ENV)
    await mcp_server.spawn_agent(feat)
    assert len(engine.agent_ids(feat)) == 2


async def test_a_worker_reports_and_asks_for_a_decision(engine, monkeypatch):
    feat = engine.feat
    worker = await engine.spawn_agent(feat)
    _as_agent(engine, worker, monkeypatch)

    report = await mcp_server.status_report(
        note="PR up, waiting for QA", ball="others",
        outward={"kind": "pr_create", "ref": "https://example.com/pull/3", "text": "opened"},
    )
    assert (report["key"], report["report"]["ball"]) == ("repo:feat", "others")
    assert report["outward"]["actor"] == f"agent:{worker.agent_id}"

    asked = await mcp_server.request_decision(
        question="Keep the old endpoint?",
        options=[{"key": "A", "label": "Keep it a release"}, {"key": "B", "label": "Drop it"}],
        recommendation="A",
        tried="grep: 2 callers left",
        evidence=[{"kind": "file", "path": "api/routes.py", "lines": "10-20"}],
        reversible="partly",
        impact_if_wrong="a client breaks",
    )
    decision = asked["decision"]
    assert (decision["id"], decision["class"], decision["valid"]) == ("d1", "deep", True)
    assert "To sit down with" in asked["message"]
    [item] = [i for i in (await mcp_server.actionables_list())["items"] if i["kind"] == "decision"]
    assert item["level"] == "deep"

    withdrawn = await mcp_server.decision_withdraw("d1")
    assert withdrawn["decision"]["state"] == "withdrawn"

    monkeypatch.delenv(AGENT_TOKEN_ENV)  # a session lazyagent did not spawn
    with pytest.raises(Exception, match="needs the agent's token"):
        await mcp_server.status_report(note="x")


async def test_rules_explain_and_rules_catalog_answer_from_the_engine(engine, monkeypatch):
    feat = engine.feat
    orchestrator = await engine.spawn_agent("", kind="orchestrator")
    await engine.spawn_agent(feat)
    _as_agent(engine, orchestrator, monkeypatch)

    result = await mcp_server.rules_explain("feat")
    assert result["key"].endswith(":feat")
    assert result["rule"]["origin"] == "builtin"
    assert result["text"].splitlines()[2].startswith("  rule   ")

    catalog = await mcp_server.rules_catalog()
    assert [r["id"] for r in catalog["rules"]][:1] == ["park"]
    assert {"pr.review", "tracker.linked"} <= {f["name"] for f in catalog["facts"]}
    assert catalog["errors"] == []


async def test_owner_approve_records_the_agents_pr_head_and_refuses_the_orchestrator(
        engine, monkeypatch):
    from lazyagent.models import PrInfo

    feat = engine.feat
    engine.worktree_service.github.set_installed(False)
    engine.worktree_service._pr_infos[feat] = PrInfo(7, "Feat", "OPEN", [], head_sha="a" * 40,
                                                     base_ref="main")
    worker = await engine.spawn_agent(feat)
    _as_agent(engine, worker, monkeypatch)

    out = await mcp_server.owner_approve(note="approved in chat")

    assert (out["key"], out["sha"], out["source"]) == ("repo:feat", "a" * 40, "agent")
    assert engine.overlay.owner_approvals["repo:feat"]["note"] == "approved in chat"

    orchestrator = await engine.spawn_agent("", kind="orchestrator")
    _as_agent(engine, orchestrator, monkeypatch)
    with pytest.raises(Exception, match="the orchestrator cannot approve"):
        await mcp_server.owner_approve()


def _reviewer_on(engine, monkeypatch, instruction: str) -> tuple[str, str]:
    """The reviewer on, and feat's draft PR at a head: (worktree, head)."""
    from lazyagent.config import ReviewConfig, ReviewerConfig
    from lazyagent.models import PrInfo

    feat, sha = engine.feat, "a" * 40
    engine.config.review = ReviewConfig(ReviewerConfig(
        enabled=True, instruction=instruction, model="default"))
    engine.worktree_service.github.set_installed(False)
    engine.review_requests.viewer = "me"
    engine.worktree_service._pr_infos[feat] = PrInfo(
        7, "Feat", "OPEN", [], head_sha=sha, base_ref="main", is_draft=True, author="me")

    async def head_sha(path):
        return sha

    monkeypatch.setattr(engine, "head_sha", head_sha)
    return feat, sha


async def test_a_reviewer_reports_its_verdict_and_is_stopped(engine, monkeypatch):
    """Whole: the worker's summary through MCP, a reviewer started as a real
    process by the engine's own pass, its verdict over the socket, its end."""
    feat, sha = _reviewer_on(engine, monkeypatch, "verdict {pr.number} {pr.head_sha} AUTO_OK")
    worker = await engine.spawn_agent(feat)
    _as_agent(engine, worker, monkeypatch)
    out = await mcp_server.status_report(note="ready", summary="Did it",
                                         artifact_url="https://example.test/p")
    assert out["summary"]["text"] == "Did it"
    with pytest.raises(Exception, match="does not review its own work"):
        await mcp_server.review_verdict_report(7, sha, "FULL", "mine is fine")

    engine.registry.states.setdefault(feat, {})[worker.agent_id] = AgentState(
        status=AgentStatus.WAITING, agent_id=worker.agent_id)
    records = engine.owner_review.store.records
    for _ in range(200):
        engine.owner_review.check(engine.status.clock())
        if records and not engine.owner_review.runs:
            break
        await asyncio.sleep(0.05)
    [record] = records["repo:feat"].values()
    assert (record["verdict"], record["reason"], record["sha"]) == ("AUTO_OK", "scripted", sha)
    assert engine.agent_ids(feat) == [worker.agent_id]


async def test_a_delta_reviewer_reads_the_previous_verdict_and_reports(engine, monkeypatch):
    """Whole: a second head is reviewed by a real process from the first
    one's verdict, whose file it reads."""
    from dataclasses import replace

    feat, first = _reviewer_on(
        engine, monkeypatch,
        "verdict {pr.number} {pr.head_sha} AUTO_OK\nprevious {review.previous}\n{review.since}")
    review, second = engine.owner_review, "b" * 40
    monkeypatch.setattr(review._merges, "is_ancestor", lambda root, sha, head: sha != head)
    review.store.records["repo:feat"] = {first: {
        "id": "v0", "key": "repo:feat", "pr": 7, "sha": first, "at": engine.status.clock(),
        "verdict": "NOT_READY", "reason": "r", "critical_paths": [], "questions": [],
        "owner": {}}}
    pr = engine.worktree_service._pr_infos[feat]
    engine.worktree_service._pr_infos[feat] = replace(pr, head_sha=second)

    async def head_sha(path):
        return second

    monkeypatch.setattr(engine, "head_sha", head_sha)
    worker = await engine.spawn_agent(feat)
    _as_agent(engine, worker, monkeypatch)
    await mcp_server.status_report(summary="Did it")
    engine.registry.states.setdefault(feat, {})[worker.agent_id] = AgentState(
        status=AgentStatus.WAITING, agent_id=worker.agent_id)
    records, files = review.store.records["repo:feat"], set()
    for _ in range(200):
        files |= {run.previous for run in review.runs.values()}
        review.check(engine.status.clock())
        if second in records and not review.runs:
            break
        await asyncio.sleep(0.05)
    record = records[second]
    assert (record["verdict"], record["reason"]) == ("AUTO_OK", "scripted after v0")
    assert (record["since"], record["since_kind"]) == (first, "verdict")
    [file] = files
    assert file and not Path(file).parent.exists()


async def test_a_reviewer_attaches_a_local_page_to_its_verdict(engine, monkeypatch, tmp_path):
    feat, sha = _reviewer_on(engine, monkeypatch, "wait")
    worker = await engine.spawn_agent(feat)
    _as_agent(engine, worker, monkeypatch)
    await mcp_server.status_report(summary="Did it")
    engine.registry.states.setdefault(feat, {})[worker.agent_id] = AgentState(
        status=AgentStatus.WAITING, agent_id=worker.agent_id)
    runs = engine.owner_review.runs
    for _ in range(200):
        engine.owner_review.check(engine.status.clock())
        if runs:
            break
        await asyncio.sleep(0.05)
    [run] = runs.values()
    _as_agent(engine, engine.get_agent(feat, run.agent_id), monkeypatch)
    page = tmp_path / "review.html"
    page.write_text("<pre>-old\n+new</pre>")
    with pytest.raises(Exception, match="page_path does not exist"):
        await mcp_server.review_verdict_report(7, sha, "FULL", "r", page_path=f"{page}x.html")
    assert engine.owner_review.store.records == {}
    out = await mcp_server.review_verdict_report(7, sha, "FULL", "r", page_path=str(page))
    page.unlink()
    url = out["verdict"]["page_url"]
    assert url.startswith("file:///") and str(page) not in url
    assert Path(url.removeprefix("file://")).read_text() == "<pre>-old\n+new</pre>"
    [row] = (await mcp_server.status_list())["rows"]
    assert row["risk_review"]["verdict"]["page_url"] == url


async def test_a_worker_attaches_a_local_page_to_its_summary(engine, monkeypatch, tmp_path):
    worker = await engine.spawn_agent(engine.feat)
    _as_agent(engine, worker, monkeypatch)
    page = tmp_path / "page.html"
    page.write_text("<h1>What changed</h1>")
    out = await mcp_server.status_report(summary="Did it", artifact_path=str(page))
    url = out["summary"]["artifact_url"]
    assert url.startswith("file:///") and url.endswith(".html") and str(page) not in url
    for bad, why in (({"artifact_path": str(page)}, "goes with a summary"),
                     ({"summary": "s", "artifact_path": "page.html"}, "absolute path"),
                     ({"summary": "s", "artifact_path": str(page),
                       "artifact_url": "https://example.test/p"}, "not both")):
        with pytest.raises(Exception, match=why):
            await mcp_server.status_report(note="n", **bad)
