"""Risk-based owner review (engine/owner_review.py): when a reviewer starts,
what ends it, whose verdict is taken, the facts, and the user taking an
AUTO_OK as seen. Agents are sessions with no process (``no_pty``)."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace

import pytest

from lazyagent.agent_providers import ResumeMode
from lazyagent.config import (
    Config, HierarchyConfig, OrchestratorConfig, ReviewConfig, ReviewerConfig, load_config,
)
from lazyagent.engine import owner_review
from lazyagent.engine.methods import EngineMethods, SpawnCapRefused
from lazyagent.engine.owner_review import VerdictStore, check_verdict, verdicts_path
from lazyagent.engine.rules.facts import FACTS, ROW_ENV, UNKNOWN, RowContext
from lazyagent.engine.rules.lang import compile_expr
from lazyagent.models import AgentState, AgentStatus, GitStatus, PrInfo
from lazyagent.worker_prompt import compose_worker_preamble
from tests.engine.fakes import make_engine, no_pty, worktree

pytestmark = pytest.mark.asyncio

NOW = 1_800_000_000.0
FEAT, KEY = "/tmp/repo-feat", "repo:feat"
HEAD, NEXT = "a" * 40, "b" * 40


def config(*, enabled=True, instruction="Review {pr.number}", **kw) -> Config:
    timeout = kw.pop("timeout_min", 30)
    return Config(review=ReviewConfig(ReviewerConfig(
        enabled=enabled, instruction=instruction, timeout_min=timeout)), **kw)


class Rig:
    """The feat worktree, clean and at its draft PR's head; its worker a1,
    whose turn is over; and a summary."""

    def __init__(self, monkeypatch, cfg: Config | None = None, provider=None) -> None:
        no_pty(monkeypatch)
        self.engine = make_engine(
            [worktree(), worktree(FEAT, "feat", is_main=False)], config=cfg or config(),
            provider=provider)
        self.now = NOW
        self.engine.status.clock = lambda: self.now
        self.engine.worktree_service.github.set_installed(False)
        self.engine.review_requests.viewer = "me"
        self.methods = EngineMethods(self.engine)
        self.review = self.engine.owner_review
        self.sent: list[tuple[str, str]] = []

        async def send(path, agent_id, text, *args, **kw):
            self.sent.append((agent_id, text))

        self.engine.send_agent_input = send
        self.head(HEAD)
        self.pr(HEAD)

    async def worker(self, status="waiting", summary=True) -> str:
        info = await self.engine.spawn_agent(FEAT, "work")
        self.state(info.agent_id, status)
        if summary:
            await self.call("status_report", info.agent_id, summary="Did **it**")
        return info.agent_id

    def head(self, sha: str) -> None:
        """The worktree's own head."""
        service = self.engine.worktree_service
        service.worktrees = [replace(w, head=sha) if w.path == FEAT else w
                             for w in service.worktrees]

        async def head_sha(path):
            return sha

        self.engine.head_sha = head_sha

    def pr(self, sha: str = HEAD, **kw) -> None:
        self.engine.worktree_service._pr_infos[FEAT] = replace(
            PrInfo(7, "Feat", "OPEN", [], head_sha=sha, base_ref="main", is_draft=True,
                   author="me", url="https://example.test/7"), **kw)

    def state(self, agent_id: str, status: str) -> None:
        self.engine.registry.states.setdefault(FEAT, {})[agent_id] = AgentState(
            status=AgentStatus(status), agent_id=agent_id)

    def token(self, agent_id: str) -> str:
        return next(t for t, slot in self.engine._tokens.items() if slot == (FEAT, agent_id))

    async def call(self, method: str, agent_id: str | None = None, **params):
        if agent_id is not None:
            params["caller"] = self.token(agent_id)
        return await self.methods.handlers[method](params)

    async def step(self, seconds: float = 61) -> None:
        self.now += seconds
        self.engine.status.mark_dirty()
        self.engine.status.flush()
        for _ in range(10):
            await asyncio.sleep(0.002)

    @property
    def reviewers(self) -> list[str]:
        return [i.agent_id for i in self.engine.list_agents(FEAT) if i.kind == "reviewer"]

    async def verdict(self, agent_id=None, **kw):
        return await self.call("review_verdict_report", agent_id or self.reviewers[0], **{
            "pr": 7, "head_sha": HEAD, "verdict": "AUTO_OK", "reason": "docs only",
            "ceiling": "AUTO_OK_POSSIBLE", **kw})

    def row(self) -> dict:
        self.engine.status.mark_dirty()
        self.engine.status.flush()
        return self.engine.status.row(KEY)

    def lines(self, *kinds: str) -> list[str]:
        return [e["text"] for e in self.engine.overlay.entries(KEY)
                if e["kind"] in (kinds or ("reviewer", "verdict"))]


@pytest.fixture
def rig(monkeypatch):
    return Rig(monkeypatch)


async def reviewed(rig: Rig, **kw) -> dict:
    """A worker, a reviewer, and its verdict; the reviewer is stopped."""
    await rig.worker()
    await rig.step()
    out = (await rig.verdict(**kw))["verdict"]
    await rig.step(1)
    return out


# --- the summary ---


async def test_a_summary_is_kept_on_the_item_and_clipped(rig):
    a1 = await rig.worker(summary=False)
    out = await rig.call("status_report", a1, summary="x" * 2000,
                         artifact_url="https://example.test/page")
    assert len(out["summary"]["text"]) == 1500 and out["summary"]["text"].endswith("…")
    await rig.call("status_report", a1, note="waiting for CI", ball="others")
    row = rig.row()
    assert row["summary"]["artifact_url"] == "https://example.test/page"
    assert row["summary"]["agent"] == a1
    assert rig.engine.status.explain(KEY)["summary"] == row["summary"]
    # It is written with the overlay.
    assert json.loads(rig.engine.overlay._serialize())["summaries"][KEY]["agent"] == a1


async def test_a_bad_summary_is_refused(rig):
    a1 = await rig.worker(summary=False)
    for bad in ({"summary": 3}, {"summary": "ok", "artifact_url": "javascript:x"},
                {"note": "n", "artifact_url": "https://example.test"}):
        with pytest.raises(ValueError):
            await rig.call("status_report", a1, **bad)
    assert KEY not in rig.engine.overlay.summaries


# --- launch ---


async def test_a_reviewer_starts_in_the_same_worktree_with_its_own_notes(rig):
    a1 = await rig.worker()
    await rig.call("notes_append", a1, section="Goal", text="the worker's")
    await rig.step()
    [agent_id] = rig.reviewers
    info = rig.engine.get_agent(FEAT, agent_id)
    assert (info.kind, info.label, info.model) == ("reviewer", "Reviewer", "claude-sonnet-5-5")
    command = rig.engine.get_session(FEAT, agent_id).command
    assert "Review 7" in command and "claude-sonnet-5-5" in command
    assert "review_verdict_report" in command  # its own system prompt
    assert "the worker's" not in json.dumps(await rig.call("notes_get", agent_id))
    assert "the worker's" in json.dumps(await rig.call("notes_get", a1))
    assert rig.lines() == [f"reviewer started: agent {agent_id} on aaaaaaa"]
    row = rig.row()
    assert row["risk_review"]["state"] == "running"
    assert row["risk_review"]["agent_id"] == agent_id
    # The row's agents are the workers.
    assert [a["id"] for a in row["agents"]] == [a1]


async def test_the_notes_of_a_worker_that_ended_are_kept(rig):
    a1 = await rig.worker()
    await rig.call("notes_append", a1, section="Goal", text="the worker's")
    notes_id = (await rig.call("notes_get", a1))["notes_id"]
    _exit(rig, a1, stopped=False)
    await rig.step()
    [agent_id] = rig.reviewers
    assert (await rig.call("notes_get", agent_id))["notes_id"] != notes_id
    assert "the worker's" in rig.engine.notes.get(notes_id).text


@pytest.mark.parametrize("spoil, why", [
    (lambda r: r.engine.overlay.summaries.clear(), "has not reported a summary"),
    (lambda r: r.state("a1", "running"), "agent a1 is working"),
    (lambda r: r.state("a1", "waiting_for_approval"), "agent a1 is working"),
    (lambda r: r.engine.world.statuses.update({FEAT: GitStatus(dirty_count=1)}),
     "1 uncommitted file"),
    (lambda r: r.head(NEXT), "the worktree is at bbbbbbb"),
    (lambda r: setattr(r.engine.config.review.reviewer, "instruction", ""), "not set"),
    (lambda r: r.pr(is_draft=False), None),
    (lambda r: r.pr(author="someone"), None),
    (lambda r: r.pr(state="CLOSED"), None),
    (lambda r: setattr(r.engine.config.review.reviewer, "enabled", False), None),
])
async def test_each_launch_condition_holds_it_back(rig, spoil, why):
    await rig.worker()
    spoil(rig)
    await rig.step()
    assert rig.reviewers == []
    risk = rig.row().get("risk_review")
    if why is None:
        assert risk is None
    else:
        assert risk["state"] == "waiting" and why in risk["text"]


async def test_a_worker_with_background_work_is_not_done(rig):
    a1 = await rig.worker()
    await rig.call("status_report", a1, note="the build runs", ball="agent", until="30m")
    await rig.step()
    assert rig.reviewers == []
    await rig.step(1900)
    assert len(rig.reviewers) == 1


async def test_a_launch_refused_by_a_dirty_tree_is_tried_again(rig):
    await rig.worker()
    rig.engine.world.statuses[FEAT] = GitStatus(dirty_count=2)
    await rig.step()
    rig.engine.world.statuses.clear()
    await rig.step(5)
    assert rig.reviewers == []
    await rig.step(61)
    assert len(rig.reviewers) == 1


async def test_a_full_cap_holds_it_back_and_the_row_says_which(monkeypatch):
    rig = Rig(monkeypatch, config(orchestrator=OrchestratorConfig(max_concurrent_agents=1)))
    await rig.worker()
    await rig.step()
    await rig.step()
    assert rig.reviewers == []
    assert "max_concurrent_agents = 1" in rig.row()["risk_review"]["text"]
    assert len(rig.lines()) == 1 and rig.lines()[0].startswith("reviewer waits: no free")
    # No attempt was used up.
    assert rig.review.store.attempts == {}
    rig.engine.config.orchestrator.max_concurrent_agents = 2
    await rig.step()
    assert len(rig.reviewers) == 1
    # And the reviewer itself counts.
    assert rig.engine.spawn_caps.full(rig.engine) is not None


def _billing(rig: Rig) -> None:
    """The feat item is project billing's."""
    rig.engine.hierarchy.create("billing", level="project", title="Billing", kind="project",
                                base_branch="work/x")
    rig.engine.hierarchy.default_owner(KEY, "billing", "orch:billing")


@pytest.mark.parametrize("limits, project, says", [
    ({"orchestrator": OrchestratorConfig(max_spawns_per_day=1)}, None,
     "agents spawned 1 agents in the last 24 h"),
    ({"hierarchy": HierarchyConfig(enabled=True, share_max_spawns_per_day=1)}, "billing",
     "project 'billing' spawned 1 agents"),
])
async def test_a_full_daily_limit_does_not_stop_it(monkeypatch, limits, project, says):
    rig = Rig(monkeypatch, config(**limits))
    if project:
        _billing(rig)
    await rig.worker()
    caps = rig.engine.spawn_caps
    caps.done(caps.reserve(rig.engine, project))
    assert says in caps.full(rig.engine, project)
    await rig.step()
    assert len(rig.reviewers) == 1
    # Still full for a worker.
    with pytest.raises(SpawnCapRefused, match=says):
        caps.reserve(rig.engine, project)


async def test_it_leaves_the_daily_budget_to_the_workers(monkeypatch):
    rig = Rig(monkeypatch, config(
        orchestrator=OrchestratorConfig(max_spawns_per_day=2),
        hierarchy=HierarchyConfig(enabled=True, share_max_spawns_per_day=2)))
    _billing(rig)
    await rig.worker()
    await rig.step()
    assert len(rig.reviewers) == 1
    caps = rig.engine.spawn_caps
    assert (caps._spawns, caps._project_spawns["billing"]) == ([], [])
    assert (caps._pending, caps._project_pending["billing"], caps._reserved) == (0, 0, {})
    for _ in range(2):
        caps.done(caps.reserve(rig.engine, "billing"))
    with pytest.raises(SpawnCapRefused, match="max_spawns_per_day = 2"):
        caps.reserve(rig.engine, "billing")


async def test_a_full_project_share_of_running_agents_holds_it_back(monkeypatch):
    rig = Rig(monkeypatch, config(
        hierarchy=HierarchyConfig(enabled=True, share_max_concurrent_agents=2)))
    _billing(rig)
    await rig.worker()
    caps = rig.engine.spawn_caps
    slot = caps.reserve(rig.engine, "billing")  # another one, starting
    await rig.step()
    assert rig.reviewers == [] and rig.review.store.attempts == {}
    assert "project 'billing' runs 2 agents" in rig.row()["risk_review"]["text"]
    caps.release(slot)
    await rig.step()
    assert len(rig.reviewers) == 1
    # And it counts in the share: a worker waits for it.
    assert "project 'billing' runs 2 agents" in caps.full(rig.engine, "billing")


async def test_a_failed_reviewer_start_gives_back_no_workers_spawn(rig):
    caps = rig.engine.spawn_caps
    caps.clock = lambda: NOW  # all in the same instant
    caps.done(caps.reserve(rig.engine))
    reviewer = caps.reserve(rig.engine, daily=False)
    caps.reserve(rig.engine)
    caps.release(reviewer)
    assert (len(caps._spawns), caps._pending) == (2, 1)


# --- while it runs ---


async def test_the_workers_letters_wait_for_the_reviewer(rig):
    a1 = await rig.worker()
    await rig.step()
    mailbox = rig.engine.first_responder.mailbox
    assert not mailbox.ready((FEAT, a1))
    await rig.verdict()
    await rig.step(1)
    assert rig.reviewers == [] and mailbox.ready((FEAT, a1))


async def test_an_approval_ends_the_review_and_reaches_the_worker(rig):
    a1 = await rig.worker()
    await rig.step()
    await rig.call("owner_approve", key=KEY)
    await rig.step()
    assert rig.reviewers == []
    assert [(a, t.split(":")[0]) for a, t in rig.sent] == [(a1, "Owner approval")]


async def test_a_new_head_cancels_it_and_its_verdict(rig):
    await rig.worker()
    await rig.step()
    [r1] = rig.reviewers
    token = rig.token(r1)
    rig.pr(NEXT)
    # Reported before the engine's next pass: the PR is read again.
    with pytest.raises(ValueError, match="head is bbbbbbb now"):
        await rig.verdict(r1)
    # The worktree is not at the new head yet: no other one starts.
    await rig.step()
    assert rig.reviewers == [] and rig.review.runs == {}
    assert "reviewer stopped: new head bbbbbbb" in rig.lines()
    with pytest.raises(ValueError):
        await rig.methods.handlers["review_verdict_report"](
            {"caller": token, "pr": 7, "head_sha": HEAD, "verdict": "FULL", "reason": "r"})
    assert rig.review.store.records == {}
    rig.head(NEXT)
    await rig.step()
    assert len(rig.reviewers) == 1


async def test_a_commit_in_the_worktree_cancels_it(rig):
    await rig.worker()
    await rig.step()
    rig.head(NEXT)
    await rig.step()
    assert rig.reviewers == []
    assert rig.lines()[-1] == "reviewer stopped: new commit bbbbbbb in the worktree"


async def test_it_times_out_and_is_tried_once_more(monkeypatch):
    rig = Rig(monkeypatch, config(timeout_min=10))
    await rig.worker()
    await rig.step()
    [first] = rig.reviewers
    await rig.step(601)
    await rig.step()
    [second] = rig.reviewers
    assert second != first
    await rig.step(601)
    await rig.step()
    await rig.step()
    assert rig.reviewers == []
    risk = rig.row()["risk_review"]
    assert risk["state"] == "failed" and "no verdict in 10 min" in risk["text"]
    assert [t for t in rig.lines() if "started" in t] == [
        f"reviewer started: agent {first} on aaaaaaa",
        f"reviewer started again: agent {second} on aaaaaaa"]


def _exit(rig: Rig, agent_id: str, *, stopped: bool) -> None:
    """It ends by itself, or the user stops it."""
    if stopped:
        rig.engine.stop_agent(FEAT, agent_id, by="user")
    else:
        rig.engine._forget_agent(FEAT, agent_id, 0, stopped=False)


async def test_one_that_ends_without_a_verdict_gets_one_retry(rig):
    await rig.worker()
    for _ in range(2):
        await rig.step()
        [agent_id] = rig.reviewers
        _exit(rig, agent_id, stopped=False)
    # Not the user's news: the row says what comes next.
    assert rig.engine.actionables._exits == []
    await rig.step()
    assert rig.reviewers == []
    assert rig.row()["risk_review"]["text"] == "no reviewer: it ended without a verdict"


async def test_one_that_cannot_start_says_why_and_gives_its_slot_back(rig):
    await rig.worker()

    async def spawn_agent(*args, **kw):
        raise ValueError("no such CLI")

    rig.engine.spawn_agent = spawn_agent
    for _ in range(4):
        await rig.step()
    risk = rig.row()["risk_review"]
    assert (risk["state"], risk["text"]) == (
        "failed", "no reviewer: it could not start: no such CLI")
    assert len(rig.lines()) == 2
    caps = rig.engine.spawn_caps
    assert (caps._spawns, caps._pending) == ([], 0)


async def test_one_the_user_stopped_is_not_started_again(rig):
    await rig.worker()
    await rig.step()
    _exit(rig, rig.reviewers[0], stopped=True)
    await rig.step()
    assert rig.reviewers == []
    assert "stopped by hand" in rig.row()["risk_review"]["text"]


# --- the verdict ---


async def test_a_verdict_is_recorded_and_the_reviewer_stopped(rig):
    record = await reviewed(rig, critical_paths=[{"path": "a.py", "check": "the cap"}],
                            questions=[{"id": "Q1", "text": "Why?", "author_clearable": True}],
                            overrides=[{"check": "draft", "team_value": True,
                                        "stage_value": "ignored"}])
    assert rig.reviewers == []
    assert (record["key"], record["sha"], record["model"]) == (KEY, HEAD, "claude-sonnet-5-5")
    assert record["reviewer"]["agent_id"] and record["reviewer"]["session_id"]
    assert record["questions"][0]["author_clearable"] is True
    assert rig.lines("verdict") == ["verdict AUTO_OK (docs only)"]
    risk = rig.row()["risk_review"]
    assert (risk["state"], risk["seen_ok"]) == ("verdict", True)
    assert risk["verdict"]["overrides"] == record["overrides"] == [
        {"check": "draft", "team_value": "true", "stage_value": "ignored"}]
    assert (risk["verdict"]["critical_paths"], risk["verdict"]["questions"]) == (1, 1)
    assert rig.engine.status.explain(KEY)["risk_review"]["record"]["id"] == record["id"]
    # No second one on this head.
    await rig.step()
    await rig.step()
    assert rig.reviewers == []


async def test_a_new_head_makes_it_stale(rig):
    await reviewed(rig)
    rig.pr(NEXT)
    await rig.step()
    await rig.step()
    assert rig.lines("verdict")[1:] == ["verdict stale: new head bbbbbbb"]
    risk = rig.row()["risk_review"]
    assert risk["verdict"]["stale"] is True and risk["seen_ok"] is False


async def test_only_a_running_reviewers_token_may_report(rig):
    a1 = await rig.worker()
    await rig.step()
    [r1] = rig.reviewers
    params = {"pr": 7, "head_sha": HEAD, "verdict": "FULL", "reason": "r"}
    report = rig.methods.handlers["review_verdict_report"]
    with pytest.raises(ValueError, match="needs the token"):
        await report(params)
    with pytest.raises(ValueError):
        await report({**params, "caller": "tok-unknown"})
    with pytest.raises(ValueError, match="does not review its own work"):
        await report({**params, "caller": rig.token(a1)})
    with pytest.raises(ValueError, match="PR #7, not #8"):
        await rig.verdict(r1, pr=8)
    with pytest.raises(ValueError, match="not bbbbbbb"):
        await rig.verdict(r1, head_sha=NEXT)
    assert rig.review.store.records == {}
    await rig.verdict(r1)
    with pytest.raises(ValueError, match="recorded already"):
        await rig.verdict(r1)


async def test_a_reviewer_started_by_hand_cannot_report(rig):
    """The kind alone is not enough: the engine must have a run for it."""
    info = await rig.engine.spawn_agent(FEAT, "x", kind="reviewer")
    with pytest.raises(ValueError, match="cancelled"):
        await rig.verdict(info.agent_id)
    with pytest.raises(ValueError):
        await rig.methods.handlers["spawn_agent"]({"worktree_path": FEAT, "kind": "reviewer"})


async def test_a_reviewer_may_only_read_and_report(rig):
    await rig.worker()
    await rig.step()
    [r1] = rig.reviewers
    for method, params in (("owner_approve", {}), ("status_report", {"note": "x"}),
                           ("send_agent_input", {"worktree_path": FEAT, "text": "x"}),
                           ("spawn_agent", {"worktree_path": FEAT}),
                           ("status_gesture", {"key": KEY, "kind": "park"})):
        with pytest.raises(ValueError, match="not for a reviewer"):
            await rig.call(method, r1, **params)
    assert owner_review.REVIEWER_METHODS <= set(rig.methods.handlers)
    assert (await rig.call("status_list", r1))["rows"]


@pytest.mark.parametrize("bad, match", [
    ({"verdict": "OK"}, "verdict must be"),
    ({"reason": " "}, "reason"),
    ({"ceiling": None}, "ceiling must be"),
    ({"ceiling": "FULL"}, "lighter than the ceiling"),
    ({"gates": [{"gate": "billing", "ceiling": "FOCUSED"}]}, "gate billing"),
    ({"critical_paths": [{"path": "a.py"}]}, "check"),
    ({"questions": [{"id": "Q1", "text": "t", "author_clearable": "no"}]}, "boolean"),
    ({"missing": ["m"] * 51}, "at most 50"),
    ({"overrides": [{"team_value": "x"}]}, "check"),
])
async def test_a_malformed_verdict_is_refused(bad, match):
    good = {"verdict": "AUTO_OK", "reason": "r", "ceiling": "AUTO_OK_POSSIBLE"}
    assert check_verdict(good)["verdict"] == "AUTO_OK"
    with pytest.raises(ValueError, match=match):
        check_verdict({**good, **bad})


async def test_not_ready_ignores_the_ceiling():
    out = check_verdict({"verdict": "NOT_READY", "reason": "r", "ceiling": "FULL",
                         "missing": ["tests"]})
    assert out["missing"] == ["tests"]


async def test_verdicts_outlive_the_worktree_and_the_engine(rig, tmp_path, monkeypatch):
    monkeypatch.setattr(owner_review, "state_dir", lambda: tmp_path)
    path = verdicts_path("/tmp/repo")
    rig.review.store.open(path, NOW)
    record = await reviewed(rig)
    rig.engine.overlay.forget(KEY)
    again = VerdictStore()
    again.open(path, NOW)
    assert again.records[KEY][HEAD]["id"] == record["id"]
    assert again.attempts[KEY]["count"] == 1 and again.next_id == 2
    assert path.stat().st_mode & 0o077 == 0
    # Too old: dropped. Unreadable: starts empty.
    old = VerdictStore()
    old.open(path, NOW + owner_review.KEEP * 2)
    assert old.records == {} and old.next_id == 2
    path.write_text("{")
    broken = VerdictStore()
    broken.open(path, NOW)
    assert broken.records == {}
    path.write_text(json.dumps({"version": 1, "verdicts": {KEY: {HEAD: {"verdict": "x"}}}}))
    broken.open(path, NOW)
    assert broken.records == {}


# --- the facts ---


def fact(rig: Rig, name: str):
    rig.engine.status.mark_dirty()
    rig.engine.status.flush()
    return FACTS[name].row(RowContext(rig.engine.status.facts(KEY), rig.now, rig.now, 24))


async def test_the_facts_of_a_verdict(rig):
    assert fact(rig, "item.summary") is False
    assert (fact(rig, "pr.verdict"), fact(rig, "pr.verdict_stale")) == ("", False)
    assert fact(rig, "pr.verdict_paths") == 0
    await reviewed(rig, verdict="FOCUSED", ceiling="FOCUSED", critical_paths=[
        {"path": "a.py", "check": "x"}, {"path": "b.py", "check": "y"}])
    assert fact(rig, "item.summary") is True
    assert fact(rig, "pr.verdict_paths") == 2
    assert (fact(rig, "pr.verdict"), fact(rig, "pr.verdict_sha")) == ("FOCUSED", HEAD)
    rig.pr(NEXT)
    assert (fact(rig, "pr.verdict"), fact(rig, "pr.verdict_sha"),
            fact(rig, "pr.verdict_stale")) == ("", HEAD, True)
    assert fact(rig, "pr.verdict_paths") == 0
    rig.engine.worktree_service._pr_infos.clear()
    assert fact(rig, "pr.verdict") is UNKNOWN


async def test_a_rule_compares_the_verdict_in_upper_case(rig):
    await reviewed(rig, critical_paths=[{"path": "a.py", "check": "x"}])
    context = RowContext(rig.engine.status.facts(KEY), rig.now, rig.now, 24)

    def says(source: str):
        return compile_expr(source, ROW_ENV, "bool")(context)

    assert says('pr.verdict == "AUTO_OK" and pr.verdict_paths <= 1 and item.summary') is True
    assert says('pr.verdict == "auto_ok"') is False


async def test_base_is_project_reads_the_hierarchy_not_names(monkeypatch):
    rig = Rig(monkeypatch, config(hierarchy=HierarchyConfig(enabled=True)))
    rig.pr(base_ref="project-billing")
    assert fact(rig, "pr.base_is_project") is False  # a name says nothing
    records = rig.engine.hierarchy
    records.create("billing", level="project", title="Billing", kind="project",
                   base_branch="work/x")
    assert fact(rig, "pr.base_is_project") is False  # another branch
    rig.pr(base_ref="work/x")
    assert fact(rig, "pr.base_is_project") is True
    records.records["billing"].state = "retired"
    assert fact(rig, "pr.base_is_project") is False
    records.records["billing"].state = "active"
    rig.engine.config.hierarchy.enabled = False
    assert fact(rig, "pr.base_is_project") is False


# --- seen, and what the user did ---


async def test_seen_is_an_approval_marked_as_one_and_told_to_the_agent(rig):
    record = await reviewed(rig)
    out = await rig.call("owner_seen", key=KEY, sha=HEAD)
    assert (out["sha"], out["source"]) == (HEAD, "home")
    assert (out["seen_auto_ok"], out["verdict_id"]) == (True, record["id"])
    await rig.step()
    assert [t.split(":")[0] for _, t in rig.sent] == ["Owner approval"]
    assert any(t.startswith("seen by you") for t in rig.lines("owner_approval"))
    kept = rig.review.store.records[KEY][HEAD]["owner"]
    assert "seen" in kept and "approved" not in kept
    assert rig.row()["risk_review"]["seen_ok"] is False


async def test_seen_is_refused_without_an_auto_ok_of_this_head(rig):
    with pytest.raises(ValueError, match="no summary"):
        await rig.call("owner_seen", key=KEY)
    a1 = await rig.worker()
    with pytest.raises(ValueError, match="no verdict"):
        await rig.call("owner_seen", key=KEY)
    await rig.step()
    await rig.verdict()
    await rig.step(1)
    with pytest.raises(ValueError):  # the user's only
        await rig.call("owner_seen", a1, key=KEY)
    rig.engine.config.review.reviewer.enabled = False
    with pytest.raises(ValueError, match="is off"):
        await rig.call("owner_seen", key=KEY)
    rig.engine.config.review.reviewer.enabled = True
    rig.pr(NEXT)
    with pytest.raises(ValueError, match="verdict is of aaaaaaa"):
        await rig.call("owner_seen", key=KEY)
    assert rig.engine.overlay.owner_approvals == {}


async def test_seen_is_refused_for_another_verdict(rig):
    await reviewed(rig, verdict="FOCUSED", ceiling="FOCUSED")
    with pytest.raises(ValueError, match="FOCUSED, not AUTO_OK"):
        await rig.call("owner_seen", key=KEY)
    assert rig.engine.overlay.owner_approvals == {}


async def test_what_the_user_did_is_kept_with_the_verdict(rig):
    await reviewed(rig, verdict="FULL", ceiling="FULL")
    owner = rig.review.store.records[KEY][HEAD]["owner"]
    rig.review.comments_sent(FEAT)
    assert set(owner) == {"changes"}
    await rig.call("owner_approve", key=KEY)
    assert set(owner) == {"changes", "approved"}
    await rig.call("owner_approval_revoke", key=KEY)
    assert set(owner) == {"changes", "approved", "revoked"}


async def test_an_undone_seen_leaves_no_mark(rig):
    await reviewed(rig)
    await rig.call("owner_seen", key=KEY)
    await rig.call("owner_approval_revoke", key=KEY, undo=True)
    assert rig.review.store.records[KEY][HEAD]["owner"] == {}


# --- config and prompts ---


async def test_the_config_and_its_defaults(tmp_path):
    (tmp_path / ".lazyagent.toml").write_text(
        '[review.reviewer]\nenabled = true\ninstruction = "/x {pr.url}"\ntimeout_min = -1\n')
    got = load_config(tmp_path).review.reviewer
    assert got == ReviewerConfig(True, "/x {pr.url}", "claude-sonnet-5-5", 30)
    assert load_config(tmp_path / "none").review.reviewer.enabled is False


async def test_workers_are_told_about_the_summary_only_when_it_is_on():
    assert "summary" in compose_worker_preamble(config())
    assert "review_feedback" in compose_worker_preamble(config())
    assert compose_worker_preamble(config(enabled=False)) == compose_worker_preamble(Config())


async def test_the_instruction_keeps_other_braces():
    pr = PrInfo(7, "t", "OPEN", [], head_sha=HEAD, base_ref="dev", url="u")
    text = owner_review.fill("{pr.number} {pr.url} {pr.head_sha} {pr.base} {item.branch} {x}",
                             pr, "feat")
    assert text == f"7 u {HEAD} dev feat {{x}}"


# --- The worker's "resume last" ---


async def last(rig: Rig) -> str:
    """The command of a worker started with "resume last"."""
    info = await rig.engine.spawn_agent(FEAT, resume_mode=ResumeMode.RESUME_LAST)
    return rig.engine.get_session(FEAT, info.agent_id).command


def talks(rig: Rig, agent_id: str, conversation: str) -> None:
    """The agent's CLI says which conversation it is on."""
    rig.engine.get_session(FEAT, agent_id)._observer.conversation_id = conversation
    rig.engine._note_conversation(FEAT, agent_id)


async def test_resume_last_with_no_reviewer_is_the_clis_own(rig):
    a1 = await rig.worker()
    talks(rig, a1, "conv-worker")
    rig.engine.stop_agent(FEAT, a1)
    command = await last(rig)
    assert "--continue" in command and "conv-worker" not in command


async def test_resume_last_is_the_workers_conversation_not_the_reviewers(rig):
    a1 = await rig.worker()
    talks(rig, a1, "conv-worker")
    await rig.step()
    talks(rig, rig.reviewers[0], "conv-reviewer")
    await rig.verdict()
    await rig.step(1)
    # A /clear after the review: the new one.
    talks(rig, a1, "conv-cleared")
    rig.engine.stop_agent(FEAT, a1)
    command = await last(rig)
    assert "--resume conv-cleared" in command
    assert "--continue" not in command and "conv-reviewer" not in command


async def test_resume_last_finds_a_worker_that_ended_before_the_review(rig):
    a1 = await rig.worker()
    talks(rig, a1, "conv-worker")
    _exit(rig, a1, stopped=False)
    await rig.step()
    talks(rig, rig.reviewers[0], "conv-reviewer")
    assert "--resume conv-worker" in await last(rig)


async def test_resume_last_is_refused_when_only_the_reviewers_is_known(rig):
    a1 = await rig.worker()
    await rig.step()
    talks(rig, rig.reviewers[0], "conv-reviewer")
    rig.engine.stop_agent(FEAT, a1)
    with pytest.raises(ValueError, match="may be its reviewer's"):
        await last(rig)
    # A new worker's own conversation is the one from then on.
    a3 = (await rig.engine.spawn_agent(FEAT, "more")).agent_id
    talks(rig, a3, "conv-new")
    rig.engine.stop_agent(FEAT, a3)
    assert "--resume conv-new" in await last(rig)


async def test_the_workers_conversation_outlives_the_engine(tmp_path):
    store = VerdictStore()
    store.open(tmp_path / "v.json", NOW)
    store.workers[FEAT] = {"provider": "claude", "conversation": "conv-worker",
                           "fresh": False, "at": NOW}
    store.workers["/tmp/bad"] = {"provider": 3}
    store.save()
    again = VerdictStore()
    again.open(tmp_path / "v.json", NOW)
    assert list(again.workers) == [FEAT]
    assert again.workers[FEAT]["conversation"] == "conv-worker"


async def test_resume_last_of_a_provider_that_names_no_conversation(rig):
    rig.review.store.workers[FEAT] = {"provider": "codex", "conversation": None,
                                      "fresh": False, "at": NOW}
    with pytest.raises(ValueError, match="resume_mode=pick"):
        rig.review.worker_conversation(FEAT, "codex")
    # Another provider's last one is no reviewer's.
    assert rig.review.worker_conversation(FEAT, "claude") is None
    # A worker started since: it has the last one.
    rig.review.worker_started(FEAT, "a9", None)
    assert rig.review.worker_conversation(FEAT, "codex") is None
