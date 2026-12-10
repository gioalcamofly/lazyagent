"""Auto-delegation under the hierarchy (proposal 0015, phase H5b-2): a
project's mechanical fix runs on behalf of its owner orchestrator (its
share of the caps, its mandate, its finished turns held for it), what
fails twice reaches the owner orchestrator before the user, and a project's
integration branch is kept in step with its base (``base_sync``). Main's
items, and everything with the hierarchy off, stay as they were."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from lazyagent.config import Config, HierarchyConfig, InboxConfig, OrchestratorConfig
from lazyagent.engine.autodelegate import BEHIND_POLL, MAX_ATTEMPTS
from lazyagent.engine.hierarchy import MAIN, session_key
from lazyagent.engine.registry import ORCHESTRATOR_KEY
from lazyagent.models import AgentState, AgentStatus, PrInfo
from tests.engine.fake_gh import SHA_A, FakeGh, failed_log, jobs_json, run_json
from tests.engine.fakes import add_session, make_engine, worktree
from tests.engine.test_actions import _hub

pytestmark = pytest.mark.asyncio

NOW = 1_700_000_000.0
FEAT, FIX, API, BASE = "/tmp/repo-feat", "/tmp/repo-fix", "/tmp/repo-api", "/tmp/repo-billing"
FEAT_KEY, FIX_KEY, API_KEY, BASE_KEY = "repo:feat", "repo:fix", "repo:api", "repo:billing-base"
BILLING = session_key("billing")


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> float:
        return self.now


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


def _engine(kinds=("conflict_with_base",), enabled=True, conflict=(FEAT, FIX), **hierarchy):
    """main; the real project billing (base branch billing-base, its
    integration worktree BASE) owns feat, api and billing-base; fix is
    main's."""
    engine = make_engine(
        [worktree("/tmp/repo"), worktree(FEAT, "feat", is_main=False),
         worktree(FIX, "fix", is_main=False), worktree(API, "api", is_main=False),
         worktree(BASE, "billing-base", is_main=False)],
        config=Config(inbox=InboxConfig(auto_delegate=list(kinds)),
                      hierarchy=HierarchyConfig(enabled=enabled, **hierarchy)),
    )
    clock = Clock()
    engine.status.clock = clock
    engine.first_responder.presence.connected = lambda: False  # away
    engine.head_sha = AsyncMock(return_value=None)
    engine.autodelegate.teammate = AsyncMock(return_value=False)
    engine.autodelegate.count_behind = AsyncMock(return_value=0)
    store = engine.hierarchy
    store.create("billing", level="project", title="Billing", kind="project",
                 base_branch="billing-base")
    for key in (FEAT_KEY, API_KEY, BASE_KEY):
        store.default_owner(key, "billing", "orch:billing")
    store.default_owner(FIX_KEY, MAIN, "orchestrator")
    for path in conflict:
        branch = path.rsplit("-", 1)[1]
        engine.worktree_service._pr_infos[path] = PrInfo(
            7, branch, "OPEN", [], mergeable="CONFLICTING")
    return engine, clock


def _agent(engine, path, agent_id, status="waiting"):
    engine.registry.states.setdefault(path, {})[agent_id] = AgentState(
        status=AgentStatus(status), agent_id=agent_id)
    if agent_id not in engine.agent_ids(path):
        session = MagicMock()
        session.worktree_path, session.agent_id = path, agent_id
        session.running = True
        session.send_input = AsyncMock()
        kind = "orchestrator" if path in (ORCHESTRATOR_KEY, BILLING) else "agent"
        add_session(engine, session, kind=kind)
    return engine.get_session(path, agent_id)


def _spawner(engine, monkeypatch, agent_id="s1"):
    spawned: list[tuple[str, str]] = []

    async def spawn(path, instruction=None, **kw):
        spawned.append((path, instruction))
        _agent(engine, path, agent_id, "running")
        return engine.get_agent(path, agent_id)

    monkeypatch.setattr(engine, "spawn_agent", spawn)
    return spawned


async def _pass(engine):
    engine.status.flush()
    await engine.wait_idle()
    engine.status.flush()
    await engine.wait_idle()


def _sent(session):
    return [c.args[0] for c in session.send_input.await_args_list]


def _letters(engine, slot):
    return [x for x in engine.first_responder.mailbox._letters if x.slot == slot]


async def _fail_twice(engine, path, agent):
    """Two attempts sent to ``agent`` on ``path``, each worked on and failed."""
    for _ in range(MAX_ATTEMPTS):
        await _pass(engine)
        _agent(engine, path, agent, "running")
        await _pass(engine)
        _agent(engine, path, agent, "waiting")
    await _pass(engine)


# --- The owner's share --------------------------------------------------------


async def test_a_red_ci_on_a_projects_branch_is_fixed_by_an_agent_spawned_for_its_owner(
        monkeypatch):
    gh = FakeGh([run_json(11, "feat", SHA_A)])
    gh.jobs[11] = jobs_json(("unit", "Run pytest"))
    gh.logs[11] = failed_log("unit", "Run pytest", ["boom"])
    engine, clock = _engine(kinds=("ci_red",), conflict=())
    hub = _hub(gh, clock=clock)
    engine.actions = hub
    await hub.poll(["feat"])
    spawned = _spawner(engine, monkeypatch)
    await _pass(engine)
    [(path, text)] = spawned
    assert path == FEAT and text.startswith(
        "lazyagent auto-delegation (attempt 1 of 2): branch feat has red CI")
    # Counted against billing's share, and its turns are held for orch:billing.
    caps = engine.spawn_caps
    assert len(caps._project_spawns["billing"]) == 1 and caps._project_pending["billing"] == 0
    assert engine.overlay.spawners(FEAT_KEY)["s1"] == ("orch:billing", BILLING)
    attempt = engine.autodelegate.attempts[(FEAT_KEY, "ci_failed")]
    assert attempt["tries"][0].endswith("spawned agent s1 with the brief for orch:billing")


async def test_a_project_at_its_share_is_not_over_spawned(monkeypatch):
    engine, _ = _engine()
    engine.hierarchy.update("billing", limits={"max_concurrent_agents": 1})
    # api, also billing's, runs its one agent.
    _agent(engine, API, "x1", "running")
    spawned = _spawner(engine, monkeypatch)
    # fix is main's: spawned (no project share); feat waits for billing's.
    del engine.worktree_service._pr_infos[FIX]
    await _pass(engine)
    await _pass(engine)
    assert spawned == []
    attempt = engine.autodelegate.attempts[(FEAT_KEY, "conflict")]
    assert attempt["count"] == 0 and "project 'billing' runs 1 agents" in attempt["capped"]
    assert engine.autodelegate.skipped[FEAT_KEY] == "auto-delegation waiting for a free agent slot"

    # Billing's slot frees: the attempt runs, as the first.
    engine._forget_agent(API, "x1", 0, stopped=True)
    await _pass(engine)
    assert [p for p, _ in spawned] == [FEAT]
    assert engine.autodelegate.attempts[(FEAT_KEY, "conflict")]["count"] == 1


async def test_mains_items_take_no_project_share_and_are_not_held_for_a_project(monkeypatch):
    engine, _ = _engine()
    del engine.worktree_service._pr_infos[FEAT]
    spawned = _spawner(engine, monkeypatch)
    await _pass(engine)
    [(path, _)] = spawned
    assert path == FIX
    assert engine.spawn_caps._project_spawns == {}
    assert engine.overlay.spawners(FIX_KEY) == {}


async def test_a_spawn_outside_the_owners_mandate_goes_to_it_at_once(monkeypatch):
    engine, _ = _engine(project_away_allow=["relay"])
    del engine.worktree_service._pr_infos[FIX]
    _agent(engine, BILLING, "", "running")
    spawned = _spawner(engine, monkeypatch)
    await _pass(engine)
    await _pass(engine)
    assert spawned == []
    [brief] = engine.decisions.list()
    assert "no agent spawned: spawn worker is not within orch:billing's mandate" in \
        brief["brief"]["tried"]
    assert brief["holder"] == "orchestrator" and brief["routed"]["holder_id"] == "billing"


# --- Give-up goes to the owner orchestrator -------------------------------------


async def test_what_fails_twice_reaches_the_project_orchestrator_not_the_user():
    engine, clock = _engine()
    del engine.worktree_service._pr_infos[FIX]
    _agent(engine, BILLING, "", "running")  # busy: its wake line waits
    agent = _agent(engine, FEAT, "a1")
    await _fail_twice(engine, FEAT, "a1")
    assert len(_sent(agent)) == MAX_ATTEMPTS
    [brief] = engine.decisions.list()
    assert brief["source"] == "auto_delegate"
    assert brief["holder"] == "orchestrator"
    assert brief["routed"]["holder_id"] == "billing" and brief["routed"]["hops"] == 0
    assert _letters(engine, (BILLING, "")) and not _letters(engine, (ORCHESTRATOR_KEY, ""))
    # Not in the user's inbox while billing holds it.
    assert not any(i["kind"] == "decision" for i in engine.actionables.list()["items"])

    # Billing does not answer in its window: one hop up (main is not running,
    # so the user).
    clock.now = brief["routed"]["escalates_at"]
    await _pass(engine)
    [brief] = engine.decisions.list()
    assert brief["holder"] == "user"
    assert brief["escalation"]["note"] == "orch:billing did not answer"
    # The row names who passed it up, as an agent's brief that climbed.
    engine.status.flush()
    row = next(r for r in engine.status.list()["rows"] if r["key"] == FEAT_KEY)
    assert row["escalated"] == {"by": "billing", "via": ["billing"]}


async def test_a_red_ci_that_climbs_through_its_project_says_who_escalated_it():
    """Home's "CI red · ⇡ escalated by billing": the give-up brief of a red
    CI climbs billing → main → the user, and the row carries the fact."""
    gh = FakeGh([run_json(11, "feat", SHA_A)])
    gh.jobs[11] = jobs_json(("unit", "Run pytest"))
    gh.logs[11] = failed_log("unit", "Run pytest", ["boom"])
    engine, clock = _engine(kinds=("ci_red",), conflict=())
    engine.actions = _hub(gh, clock=clock)
    await engine.actions.poll(["feat"])
    _agent(engine, BILLING, "", "running")
    _agent(engine, ORCHESTRATOR_KEY, "", "running")
    _agent(engine, FEAT, "a1")
    await _fail_twice(engine, FEAT, "a1")
    [brief] = engine.decisions.list()
    assert brief["routed"]["holder_id"] == "billing"
    clock.now = brief["routed"]["escalates_at"]
    await _pass(engine)
    [brief] = engine.decisions.list()
    assert brief["routed"]["holder_id"] == MAIN  # one hop: main holds it now
    engine.status.flush()
    row = next(r for r in engine.status.list()["rows"] if r["key"] == FEAT_KEY)
    assert "escalated" not in row  # not the user's yet
    clock.now = brief["routed"]["escalates_at"]
    await _pass(engine)
    [brief] = engine.decisions.list()
    assert brief["holder"] == "user"
    engine.status.flush()
    row = next(r for r in engine.status.list()["rows"] if r["key"] == FEAT_KEY)
    assert row["state"].startswith("CI red")
    assert row["escalated"] == {"by": "billing", "via": ["billing", MAIN]}


async def test_the_project_orchestrator_can_answer_the_engines_brief():
    engine, clock = _engine()
    del engine.worktree_service._pr_infos[FIX]
    _agent(engine, BILLING, "", "running")
    _agent(engine, FEAT, "a1")
    await _fail_twice(engine, FEAT, "a1")
    [brief] = engine.decisions.list()
    record = await engine.first_responder.answer(
        brief["id"], "Rebase on billing-base, keep their app.py", reason="their side is newer",
        by="orchestrator", now=clock.now, orch_id="billing")
    assert record["state"] == "answered" and record["answer"]["reason"] == "their side is newer"


async def test_mains_give_up_stays_the_users():
    engine, _ = _engine()
    del engine.worktree_service._pr_infos[FEAT]
    _agent(engine, BILLING, "", "running")
    _agent(engine, FIX, "a1")
    await _fail_twice(engine, FIX, "a1")
    [brief] = engine.decisions.list()
    assert (brief["holder"], brief.get("routed")) == ("user", None)


async def test_with_no_orchestrator_alive_on_the_chain_it_is_the_users():
    engine, _ = _engine()
    del engine.worktree_service._pr_infos[FIX]
    _agent(engine, FEAT, "a1")
    await _fail_twice(engine, FEAT, "a1")
    [brief] = engine.decisions.list()
    assert brief["holder"] == "user"


# --- Hierarchy off: unchanged -----------------------------------------------------


async def test_hierarchy_off_unchanged(monkeypatch):
    engine, _ = _engine(kinds=("conflict_with_base", "base_sync"), enabled=False)
    del engine.worktree_service._pr_infos[FIX]
    engine.autodelegate.count_behind = AsyncMock(return_value=5)
    _agent(engine, BILLING, "", "running")
    spawned = _spawner(engine, monkeypatch)
    await _pass(engine)
    [(path, text)] = spawned
    assert path == FEAT and text.endswith("ask with request_decision if it needs a choice.")
    assert engine.spawn_caps._project_spawns == {}
    assert engine.overlay.spawners(FEAT_KEY) == {}
    engine.autodelegate.count_behind.assert_not_called()
    assert engine.autodelegate.attempts.keys() == {(FEAT_KEY, "conflict")}


async def test_hierarchy_off_the_give_up_is_the_users():
    engine, _ = _engine(enabled=False)
    del engine.worktree_service._pr_infos[FIX]
    _agent(engine, BILLING, "", "running")
    _agent(engine, FEAT, "a1")
    await _fail_twice(engine, FEAT, "a1")
    [brief] = engine.decisions.list()
    assert (brief["holder"], brief.get("routed")) == ("user", None)


# --- base_sync ------------------------------------------------------------------


async def test_an_integration_branch_behind_its_base_goes_to_the_project_worker():
    engine, clock = _engine(kinds=("base_sync",), conflict=())
    engine.autodelegate.count_behind = AsyncMock(return_value=3)
    worker = _agent(engine, BASE, "w1")
    await _pass(engine)
    await _pass(engine)
    [text] = _sent(worker)
    assert text.startswith(
        "lazyagent auto-delegation (attempt 1 of 2): branch billing-base, your project's "
        "base branch, has fallen behind its base (3 commits behind main).")
    assert "Open no PR" in text
    engine.autodelegate.count_behind.assert_awaited_with(BASE, "main")

    # The worker merges (it runs: the item goes), the base is in: cleared.
    _agent(engine, BASE, "w1", "running")
    await _pass(engine)
    engine.autodelegate.count_behind.return_value = 0
    clock.now += BEHIND_POLL
    _agent(engine, BASE, "w1", "waiting")
    await _pass(engine)
    await _pass(engine)
    assert len(_sent(worker)) == 1
    assert engine.decisions.list() == []


async def test_only_real_projects_integration_branches_are_synced():
    engine, _ = _engine(kinds=("base_sync",), conflict=())
    engine.hierarchy.update("billing", base_branch=None)
    engine.autodelegate.count_behind = AsyncMock(return_value=3)
    worker = _agent(engine, BASE, "w1")
    await _pass(engine)
    await _pass(engine)
    worker.send_input.assert_not_called()
    engine.autodelegate.count_behind.assert_not_called()


async def test_a_base_sync_the_worker_cannot_finish_reaches_the_project_orchestrator():
    engine, clock = _engine(kinds=("base_sync",), conflict=())
    engine.autodelegate.count_behind = AsyncMock(return_value=2)
    _agent(engine, BILLING, "", "running")
    worker = _agent(engine, BASE, "w1")
    await _fail_twice(engine, BASE, "w1")
    assert len(_sent(worker)) == MAX_ATTEMPTS
    [brief] = engine.decisions.list()
    assert brief["item_kind"] == "base_behind"
    assert brief["routed"]["holder_id"] == "billing"


async def test_the_global_caps_still_bind_a_projects_spawn(monkeypatch):
    """The global caps still bind a project's auto-delegated spawn."""
    engine, _ = _engine()
    engine.config.orchestrator = OrchestratorConfig(max_concurrent_agents=1)
    del engine.worktree_service._pr_infos[FIX]
    _agent(engine, "/tmp/repo", "x1", "running")
    spawned = _spawner(engine, monkeypatch)
    await _pass(engine)
    assert spawned == []
    assert "max_concurrent_agents = 1" in \
        engine.autodelegate.attempts[(FEAT_KEY, "conflict")]["capped"]
