"""Routing, mandate and caps per level (proposal 0015, phase H2b): a
worker's brief goes to its project's orchestrator, escalation climbs one
hop, a project orchestrator acts only within its scope and mandate, and
spawns into a project take from its share of the caps."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from lazyagent.config import Config, HierarchyConfig, OrchestratorConfig, load_config
from lazyagent.engine import projects
from lazyagent.engine.hierarchy import MAIN, session_key
from lazyagent.engine.methods import EngineMethods
from lazyagent.engine.registry import ORCHESTRATOR_KEY
from lazyagent.models import AgentState, AgentStatus
from tests.engine.fakes import add_session, make_engine, no_pty, worktree

pytestmark = pytest.mark.asyncio

NOW = 1_700_000_000.0
FEAT = "/tmp/repo-feat"
FIX = "/tmp/repo-fix"
DOCS = "/tmp/repo-docs"
FEAT_KEY, FIX_KEY, DOCS_KEY = "repo:feat", "repo:fix", "repo:docs"
BILLING_KEY = session_key("billing")

BRIEF = {
    "question": "Retries: fixed or exponential backoff?",
    "options": [{"key": "A", "label": "Exponential"}, {"key": "B", "label": "Fixed"}],
    "recommendation": "A",
    "tried": "fixed 2 s: 3 of 30 runs hit the 10 s limit",
    "evidence": [{"kind": "url", "url": "https://example.com/run/1"}],
    "reversible": "yes",
    "impact_if_wrong": "slower failures",
    "class": "quick",
}


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> float:
        return self.now


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


def _config(**hierarchy) -> Config:
    return Config(hierarchy=HierarchyConfig(enabled=True, **hierarchy))


def _engine(config: Config | None = None):
    """main, the project billing (owns feat) and the project docs (owns
    docs); fix is main's."""
    engine = make_engine(
        [worktree("/tmp/repo"), worktree(FEAT, "feat", is_main=False),
         worktree(FIX, "fix", is_main=False), worktree(DOCS, "docs", is_main=False)],
        config=config or _config(),
    )
    clock = Clock()
    engine.status.clock = clock
    engine.first_responder.presence.connected = lambda: True
    engine.head_sha = AsyncMock(return_value=None)
    store = engine.hierarchy
    store.create("billing", level="project", title="Billing")
    store.create("docs", level="project", title="Docs")
    store.default_owner(FEAT_KEY, "billing", "orch:billing")
    store.default_owner(DOCS_KEY, "docs", "orch:docs")
    store.default_owner(FIX_KEY, MAIN, "orchestrator")
    return engine, clock


def _agent(engine, path, agent_id, status="running", token=None):
    engine.registry.states.setdefault(path, {})[agent_id] = AgentState(
        status=AgentStatus(status), agent_id=agent_id)
    if agent_id not in engine.agent_ids(path):
        session = MagicMock()
        session.worktree_path, session.agent_id = path, agent_id
        session.running = True
        session.send_input = AsyncMock()
        add_session(engine, session, kind="orchestrator" if path == ORCHESTRATOR_KEY else "agent")
    engine._tokens[token or f"tok-{agent_id}"] = (path, agent_id)
    return engine.get_session(path, agent_id)


def _main(engine, status="waiting"):
    return _agent(engine, ORCHESTRATOR_KEY, "", status, token="tok-main")


def _billing(engine, status="waiting"):
    return _agent(engine, BILLING_KEY, "", status, token="tok-billing")


def _docs(engine, status="waiting"):
    return _agent(engine, session_key("docs"), "", status, token="tok-docs")


async def _ask(engine, agent="a1", **changes):
    result = await EngineMethods(engine).request_decision(
        {**BRIEF, **changes, "caller": f"tok-{agent}"})
    return result


def _row(engine, key=FEAT_KEY):
    return next(r for r in engine.status.list(include_done=True)["rows"] if r["key"] == key)


def _letters(engine, slot):
    return [x for x in engine.first_responder.mailbox._letters if x.slot == slot]


# --- Routing ---------------------------------------------------------------


async def test_a_workers_brief_reaches_its_projects_orchestrator_not_main():
    engine, _ = _engine()
    # Both busy: the wake line waits in the mailbox for its turn to end.
    _main(engine, "running")
    _billing(engine, "running")
    _agent(engine, FEAT, "a1")
    result = await _ask(engine)
    record = result["decision"]
    assert record["holder"] == "orchestrator"
    assert record["routed"]["holder_id"] == "billing"
    assert (record["routed"]["hops"], record["routed"]["escalates_at"]) == (0, NOW + 600)
    assert "orch:billing" in result["message"]
    # Its wake line goes to billing's session, none to main's.
    assert _letters(engine, (BILLING_KEY, "")) and not _letters(engine, (ORCHESTRATOR_KEY, ""))
    row = _row(engine)
    assert (row["state"], row["holder"]) == ("billing · looking", "orchestrator")
    assert row["routed"] == {"holder_id": "billing", "hops": 0, "escalates_at": NOW + 600}


async def test_mains_items_still_go_to_main():
    engine, _ = _engine()
    _main(engine)
    _billing(engine)
    _agent(engine, FIX, "a2")
    record = (await _ask(engine, "a2"))["decision"]
    assert record["routed"]["holder_id"] == MAIN
    assert _row(engine, FIX_KEY)["state"] == "orchestrator · looking"


async def test_a_project_not_running_skips_to_main():
    engine, _ = _engine()
    _main(engine)
    _agent(engine, FEAT, "a1")
    record = (await _ask(engine))["decision"]
    assert record["routed"]["holder_id"] == MAIN


async def test_off_the_brief_goes_to_main_as_before():
    engine, _ = _engine(Config())
    _main(engine)
    _agent(engine, FEAT, "a1")
    record = (await _ask(engine))["decision"]
    assert record["holder"] == "orchestrator"
    assert set(record["routed"]) == {"at", "mandate"}
    row = _row(engine)
    assert "routed" not in row and "owner" not in row


# --- Escalation ------------------------------------------------------------


async def test_escalation_climbs_one_hop_then_reaches_the_user():
    engine, _ = _engine()
    _main(engine, "running")
    _billing(engine, "running")
    _agent(engine, FEAT, "a1")
    did = (await _ask(engine))["decision"]["id"]
    methods = EngineMethods(engine)

    out = await methods.decision_escalate({"id": did, "note": "needs product input",
                                           "suggestion": "A", "caller": "tok-billing"})
    record = out["decision"]
    assert record["holder"] == "orchestrator"
    assert record["routed"]["holder_id"] == MAIN and record["routed"]["hops"] == 1
    assert _letters(engine, (ORCHESTRATOR_KEY, ""))
    steps = [e["text"] for e in engine.overlay.timeline[FEAT_KEY]]
    assert "escalated to orchestrator: needs product input (suggests A)" in steps
    # billing no longer holds it: it cannot escalate or answer it again.
    with pytest.raises(ValueError, match="held by orchestrator, not by you"):
        await methods.decision_escalate({"id": did, "note": "again", "caller": "tok-billing"})

    out = await methods.decision_escalate({"id": did, "note": "the user's call",
                                           "caller": "tok-main"})
    record = out["decision"]
    assert record["holder"] == "user"
    assert record["escalation"]["via"] == ["billing", MAIN]
    item = next(i for i in engine.actionables.flush() if i.get("decision_id") == did)
    assert item["detail"].startswith("billing › main · the user's call")


async def test_without_main_in_the_chain_a_project_escalates_to_the_user():
    engine, _ = _engine(_config(escalate_via_main=False))
    _main(engine)
    _billing(engine)
    _agent(engine, FEAT, "a1")
    did = (await _ask(engine))["decision"]["id"]
    out = await EngineMethods(engine).decision_escalate(
        {"id": did, "note": "yours", "caller": "tok-billing"})
    assert out["decision"]["holder"] == "user"
    assert out["decision"]["escalation"]["by"] == "orch:billing"


async def test_an_unanswered_brief_climbs_after_its_levels_window():
    engine, clock = _engine(_config(escalate_after_min={"project": 3, "part": 5}))
    _main(engine)
    _billing(engine)
    _agent(engine, FEAT, "a1")
    did = (await _ask(engine))["decision"]["id"]
    clock.now += 2 * 60
    engine.first_responder.check(clock.now)
    assert engine.overlay.decisions[did]["routed"]["holder_id"] == "billing"
    clock.now += 61
    engine.first_responder.check(clock.now)
    record = engine.overlay.decisions[did]
    assert record["routed"]["holder_id"] == MAIN and record["holder"] == "orchestrator"
    assert "escalated to orchestrator: orch:billing did not answer" in [
        e["text"] for e in engine.overlay.timeline[FEAT_KEY]]
    # Main's window ([orchestrator] escalate_after_min, 10) then the user.
    clock.now += 600
    engine.first_responder.check(clock.now)
    assert engine.overlay.decisions[did]["holder"] == "user"


async def test_a_holder_that_is_gone_hands_it_up():
    engine, clock = _engine()
    _main(engine)
    billing = _billing(engine)
    _agent(engine, FEAT, "a1")
    did = (await _ask(engine))["decision"]["id"]
    billing.running = False
    engine.first_responder.check(clock.now)
    assert engine.overlay.decisions[did]["routed"]["holder_id"] == MAIN


# --- Mandate ---------------------------------------------------------------


async def test_a_project_orchestrator_answers_within_its_mandate():
    engine, _ = _engine()
    _main(engine)
    _billing(engine)
    _agent(engine, FEAT, "a1")
    engine.first_responder.presence.set("away")
    did = (await _ask(engine, **{"class": "deep"}))["decision"]["id"]
    out = await EngineMethods(engine).decision_answer(
        {"id": did, "choice": "A", "reason": "the data says so", "caller": "tok-billing"})
    record = out["decision"]
    assert (record["state"], record["answered_by"]) == ("answered", "orchestrator")
    entry = next(
        e for e in engine.overlay.timeline[FEAT_KEY] if e.get("ref") == did
        and e["text"].startswith("decided"))
    assert entry["actor"] == "orch:billing"
    assert entry["text"].startswith("decided by orch:billing (away)")
    # Main's counts are untouched; billing's own are counted.
    today = engine.overlay.orchestrator
    assert today["decisions"] == 0 and today["orchs"]["billing"]["decisions"] == 1


async def test_outside_its_mandate_it_must_escalate():
    engine, _ = _engine()
    _main(engine)
    _billing(engine)
    _agent(engine, FEAT, "a1")
    engine.first_responder.presence.set("present")
    did = (await _ask(engine, reversible="partly"))["decision"]["id"]
    with pytest.raises(ValueError, match="Not within your mandate"):
        await EngineMethods(engine).decision_answer(
            {"id": did, "choice": "A", "reason": "r", "caller": "tok-billing"})


async def test_the_project_mandate_can_be_shortened():
    config = _config(project_away_allow=["answer_quick"])
    engine, _ = _engine(config)
    _main(engine)
    _billing(engine)
    _agent(engine, FEAT, "a1")
    engine.first_responder.presence.set("away")
    did = (await _ask(engine, **{"class": "deep"}))["decision"]["id"]
    with pytest.raises(ValueError, match="Not within your mandate"):
        await EngineMethods(engine).decision_answer(
            {"id": did, "choice": "A", "reason": "r", "caller": "tok-billing"})
    assert engine.first_responder.verdict("answer_reversible", FEAT_KEY)[0] == "allow"


async def test_a_not_reversible_brief_skips_the_chain():
    engine, _ = _engine()
    _main(engine)
    _billing(engine)
    _agent(engine, FEAT, "a1")
    record = (await _ask(engine, reversible="no"))["decision"]
    assert record["holder"] == "user"


# --- Scope -----------------------------------------------------------------


async def test_a_project_orchestrator_acts_only_on_its_own_items(monkeypatch):
    no_pty(monkeypatch)
    engine, _ = _engine()
    _main(engine)
    _billing(engine)
    _docs(engine)
    _agent(engine, DOCS, "a3")
    _agent(engine, FIX, "a2")
    methods = EngineMethods(engine)
    for call, params in [
        (methods.spawn_agent, {"worktree_path": DOCS, "instruction": "x"}),
        (methods.spawn_agent, {"worktree_path": FIX, "instruction": "x"}),
        (methods.stop_agent, {"worktree_path": DOCS}),
        (methods.send_agent_input, {"worktree_path": FIX, "text": "hi"}),
        (methods.read_agent_output, {"worktree_path": DOCS}),
        (methods.orchestrator_hold, {"key": DOCS_KEY, "note": "mine"}),
        (methods.ci_attest, {"key": FIX_KEY}),
    ]:
        with pytest.raises(ValueError, match="not in orch:billing's scope"):
            await call({**params, "caller": "tok-billing"})
    # Its own item: it spawns and holds there.
    out = await methods.spawn_agent({"worktree_path": FEAT, "instruction": "build",
                                     "caller": "tok-billing"})
    assert out["agent_id"]
    hold = await methods.orchestrator_hold({"key": FEAT_KEY, "note": "verifying",
                                            "caller": "tok-billing"})
    assert hold["hold"]["holder"] == "orch:billing"
    # docs' brief is not billing's to answer.
    did = (await _ask(engine, "a3"))["decision"]["id"]
    with pytest.raises(ValueError, match="held by docs, not by you"):
        await methods.decision_answer({"id": did, "choice": "A", "reason": "r",
                                       "caller": "tok-billing"})


async def test_it_never_deletes_and_creates_no_orchestrator():
    engine, _ = _engine()
    _billing(engine)
    methods = EngineMethods(engine)
    with pytest.raises(ValueError, match="never deletes"):
        await methods.remove_worktree({"worktree_path": FEAT, "caller": "tok-billing"})
    with pytest.raises(ValueError, match="creates no orchestrators"):
        await methods.orchestrator_create({"title": "Bugs", "caller": "tok-billing"})
    with pytest.raises(ValueError, match="owner's"):
        await methods.owner_approve({"caller": "tok-billing"})
    assert set(engine.hierarchy.records) == {MAIN, "billing", "docs"}


async def test_its_worktrees_start_from_its_base_branch():
    engine, _ = _engine()
    engine.hierarchy.create("pay", level="project", title="Pay", kind="project",
                            base_branch="pay-base")
    _agent(engine, session_key("pay"), "", "waiting", token="tok-pay")
    await EngineMethods(engine).create_worktree({"branch": "pay-api", "caller": "tok-pay"})
    assert engine.world.created[-1] == ("pay-api", "pay-base")
    assert engine.hierarchy.owner_id("repo:pay-api") == "pay"


# --- Engine holds ----------------------------------------------------------


async def test_a_main_spawned_workers_finished_work_is_held_for_the_owner():
    engine, _ = _engine()
    _main(engine)
    _billing(engine)
    _agent(engine, FEAT, "a1", "waiting")
    engine.registry.states[FEAT]["a1"].turned = True
    engine.overlay.set_spawned(FEAT_KEY, "a1", "orchestrator", NOW)
    engine.claims.auto_hold([{
        "work_item": FEAT_KEY, "kind": "done", "occurrence": "done:1", "agent_id": "a1",
        "worktree_path": FEAT, "id": "Done:x", "state": "agent finished"}], NOW)
    hold = engine.claims.holds[FEAT_KEY]
    assert (hold.holder, hold.holder_path) == ("orch:billing", BILLING_KEY)


async def test_a_gone_project_orchestrators_hold_goes_to_main():
    engine, clock = _engine()
    _main(engine)
    billing = _billing(engine)
    _agent(engine, FEAT, "a1", "waiting")
    await EngineMethods(engine).orchestrator_hold(
        {"key": FEAT_KEY, "note": "verifying", "caller": "tok-billing"})
    billing.running = False
    engine.claims.check(clock.now)
    hold = engine.claims.holds[FEAT_KEY]
    assert (hold.holder, hold.holder_path) == ("orchestrator", "")


# --- Caps ------------------------------------------------------------------


async def test_a_spawn_past_the_projects_share_is_refused_with_the_reason(monkeypatch):
    no_pty(monkeypatch)
    engine, _ = _engine()
    engine.hierarchy.update("billing", limits={"max_concurrent_agents": 1})
    _billing(engine)
    methods = EngineMethods(engine)
    await methods.spawn_agent({"worktree_path": FEAT, "instruction": "one",
                               "caller": "tok-billing"})
    with pytest.raises(ValueError, match=r"project 'billing' runs 1 agents \(its share: "
                                         r"max_concurrent_agents = 1"):
        await methods.spawn_agent({"worktree_path": FEAT, "instruction": "two",
                                   "caller": "tok-billing"})
    # Main's items are not billing's share.
    _main(engine)
    await methods.spawn_agent({"worktree_path": FIX, "instruction": "x", "caller": "tok-main"})
    # Nor is the user bound by it.
    await methods.spawn_agent({"worktree_path": FEAT, "instruction": "mine"})


async def test_spawns_a_day_per_project(monkeypatch):
    no_pty(monkeypatch)
    engine, _ = _engine(_config(share_max_spawns_per_day=2))
    _main(engine)
    methods = EngineMethods(engine)
    for _ in range(2):
        out = await methods.spawn_agent({"worktree_path": FEAT, "instruction": "x",
                                         "caller": "tok-main"})
        engine.stop_agent(FEAT, out["agent_id"])
    with pytest.raises(ValueError, match=r"project 'billing' spawned 2 agents in the last "
                                         r"24 h \(its share: max_spawns_per_day = 2"):
        await methods.spawn_agent({"worktree_path": FEAT, "instruction": "x",
                                   "caller": "tok-main"})
    # A failed spawn gives its share back.
    assert engine.spawn_caps._project_pending == {"billing": 0}


async def test_the_default_share_is_six_agents():
    assert HierarchyConfig().share_max_concurrent_agents == 6
    assert HierarchyConfig().share_max_spawns_per_day == 15
    engine, _ = _engine()
    assert projects.check_limits(engine, None) is None
    assert projects.check_limits(engine, {"agents": 4, "spawns_per_day": 15, "parts": 1}) == {
        "max_concurrent_agents": 4, "max_parts": 1}
    with pytest.raises(ValueError, match="over \\[hierarchy.shares\\] max_concurrent_agents = 6"):
        projects.check_limits(engine, {"agents": 7})
    with pytest.raises(ValueError, match="unknown"):
        projects.check_limits(engine, {"cpus": 2})
    with pytest.raises(ValueError, match="same limit"):
        projects.check_limits(engine, {"agents": 2, "max_concurrent_agents": 3})


async def test_limits_lower_the_part_cap():
    engine, _ = _engine()
    engine.hierarchy.update("billing", limits={"max_parts": 1})
    engine.hierarchy.create("billing.api", level="part", parent="billing", title="API")
    with pytest.raises(ValueError, match="1 parts already \\(its limits.max_parts\\)"):
        engine.hierarchy.create("billing.ui", level="part", parent="billing", title="UI")


async def test_orchestrator_list_counts_red_items():
    engine, _ = _engine()
    out = await EngineMethods(engine).orchestrator_list({})
    assert out["root"]["total"]["red"] == 0
    assert out["limits"]["shares"] == {"max_concurrent_agents": 6, "max_spawns_per_day": 15}


async def test_config_reads_the_h2b_keys(tmp_path):
    (tmp_path / ".lazyagent.toml").write_text(
        "[hierarchy]\nenabled = true\nescalate_via_main = false\n"
        "escalate_after_min = { project = 4, part = 2, main = 99 }\n"
        "[hierarchy.shares]\nmax_concurrent_agents = 3\nmax_spawns_per_day = 9\n"
        "[hierarchy.mandate.project]\naway_allow = [\"answer_quick\", \"nonsense\"]\n")
    config = load_config(tmp_path).hierarchy
    assert config.escalate_via_main is False
    assert config.escalate_after_min == {"project": 4, "part": 2}
    assert (config.share_max_concurrent_agents, config.share_max_spawns_per_day) == (3, 9)
    assert config.project_away_allow == ["answer_quick"]
    assert OrchestratorConfig().escalate_after_min == 10


async def test_mains_own_escalation_reads_as_before():
    engine, _ = _engine()
    _main(engine, "running")
    _agent(engine, FIX, "a2")
    did = (await _ask(engine, "a2"))["decision"]["id"]
    out = await EngineMethods(engine).decision_escalate(
        {"id": did, "note": "yours", "caller": "tok-main"})
    assert out["decision"]["holder"] == "user"
    assert "via" not in out["decision"]["escalation"]
