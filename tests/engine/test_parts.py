"""Part orchestrators (proposal 0015, phase H6): a part is a session under
its project, in a folder under the project's; it owns the worktrees it
creates and spawns within its project's share; it creates no orchestrator;
its briefs climb to its project; a restart restores it. ``part_mode =
"subagent"`` (experimental) makes it a subagent file instead of a
session."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from lazyagent.config import Config, HierarchyConfig, load_config
from lazyagent.engine import hierarchy as hierarchy_mod
from lazyagent.engine import projects
from lazyagent.engine.engine import Engine
from lazyagent.engine.hierarchy import MAIN, SUBAGENT, session_key
from lazyagent.engine.methods import EngineMethods
from lazyagent.engine.registry import ORCHESTRATOR_KEY
from lazyagent.models import AgentState, AgentStatus
from tests.engine.fakes import add_session, make_engine, no_pty, worktree
from tests.engine.test_projects import _claude_like, _until

REPO = "/tmp/repo"
FEAT = "/tmp/repo-feat"
BASE = "billing-rework"
BILLING_KEY = session_key("billing")
API = "billing.api"
API_KEY = session_key(API)
NOW = 1_700_000_000.0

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


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


@pytest.fixture
def pty(monkeypatch):
    no_pty(monkeypatch)


def _config(**values) -> Config:
    return Config(hierarchy=HierarchyConfig(enabled=True, **values))


async def _project(config: Config | None = None) -> tuple[Engine, EngineMethods]:
    """A real project billing (its session runs; no worker)."""
    engine = make_engine([worktree(REPO, "main"), worktree(FEAT, "feat", is_main=False)],
                         config=config or _config())
    engine.hierarchy.max_parts_per_project = engine.config.hierarchy.max_parts_per_project
    methods = EngineMethods(engine)
    await methods.orchestrator_create({"title": "Billing rework", "id": "billing",
                                       "kind": "project", "base_branch": BASE,
                                       "project_worker": False})
    engine._tokens["tok-billing"] = (BILLING_KEY, "")
    return engine, methods


def _part(**more) -> dict:
    return {"title": "Invoices API", "level": "part", "parent": "billing", "id": "api",
            "scope": "the invoices endpoints", **more}


# --- Create -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_part_is_a_session_in_a_folder_under_its_projects(pty):
    engine, methods = await _project()
    result = await methods.orchestrator_create(_part())

    record = engine.hierarchy.get(API)
    assert (record.level, record.parent, record.kind, record.base_branch, record.mode) == (
        "part", "billing", "project", BASE, None)
    assert result["orchestrator"]["path"] == ["billing", "api"]
    assert result["orchestrator"]["created_by"] == "user"
    assert (result["worktree"], result["worker"]) == (None, None)

    folder = Path(result["folder"])
    assert folder == Path(engine.hierarchy.get("billing").folder) / "parts" / "api"
    assert {p.name for p in folder.iterdir()} == {
        "MANDATE.md", "PLAN.md", "NOTES.md", "AGENTS.md", "CLAUDE.md"}
    assert os.readlink(folder / "CLAUDE.md") == "AGENTS.md"
    mandate = (folder / "MANDATE.md").read_text()
    assert "# Mandate: Invoices API (orch:billing.api)" in mandate
    assert "part of the project Billing rework (orch:billing)" in mandate
    assert "**You never edit the repository**" in mandate
    assert "you create none, and you move nothing" in mandate
    assert "Answer quick, reversible briefs only" in mandate
    assert "it goes to orch:billing" in mandate and "longer than 5 min" in mandate
    assert "scope: the invoices endpoints" in mandate

    # Its session: in its folder, the repo as an extra directory.
    assert result["session"]["key"] == API_KEY
    assert engine.has_agent(API_KEY)
    command = engine.get_session(API_KEY, "").command
    assert f"cd {folder}" in command and "--add-dir" in command and REPO in command
    assert "part orchestrator" in command
    assert f'create_worktree(base_branch=\\"{BASE}\\")' in command or BASE in command

    # The tree.
    tree = (await methods.orchestrator_list({}))["root"]
    billing = next(c for c in tree["children"] if c["id"] == "billing")
    assert [c["id"] for c in billing["children"]] == [API]


@pytest.mark.asyncio
async def test_the_project_mandate_offers_parts(pty):
    engine, _ = await _project()
    mandate = (Path(engine.hierarchy.get("billing").folder) / "MANDATE.md").read_text()
    assert "you may create up to 2 part orchestrators" in mandate
    assert "parts come in a later phase" not in mandate
    command = engine.get_session(BILLING_KEY, "").command
    assert "level=" in command and "part" in command


@pytest.mark.asyncio
async def test_who_may_create_a_part(pty):
    engine, methods = await _project()
    await methods.orchestrator_create({"title": "Bugs", "id": "bugs", "project_worker": False})
    engine._tokens["tok-bugs"] = (session_key("bugs"), "")

    # The project creates its own part (parent defaults to itself).
    out = await methods.orchestrator_create({"title": "API", "level": "part",
                                             "caller": "tok-billing"})
    assert out["orchestrator"]["id"] == API
    assert out["orchestrator"]["created_by"] == "orch:billing"
    # Not under another project.
    with pytest.raises(ValueError, match="creates parts only under itself"):
        await methods.orchestrator_create({"title": "UI", "level": "part", "parent": "billing",
                                           "caller": "tok-bugs"})
    # Not a project.
    with pytest.raises(ValueError, match="creates no orchestrators but its own parts"):
        await methods.orchestrator_create({"title": "Docs", "caller": "tok-billing"})

    # A part cannot create an orchestrator: neither a part nor a project.
    engine._tokens["tok-api"] = (API_KEY, "")
    for params in ({"title": "Deeper", "level": "part", "parent": "billing"},
                   {"title": "Docs"}):
        with pytest.raises(ValueError, match="a part creates no orchestrators"):
            await methods.orchestrator_create({**params, "caller": "tok-api"})

    # A worker cannot either; main can, in any project.
    engine._tokens["tok-worker"] = (FEAT, "a1")
    with pytest.raises(ValueError, match="Only the user or the main orchestrator"):
        await methods.orchestrator_create({**_part(id="ui"), "caller": "tok-worker"})
    engine._tokens["tok-main"] = (ORCHESTRATOR_KEY, "")
    out = await methods.orchestrator_create({"title": "Triage", "level": "part",
                                             "parent": "orch:bugs", "caller": "tok-main"})
    assert (out["orchestrator"]["id"], out["orchestrator"]["created_by"]) == (
        "bugs.triage", "orchestrator")
    assert set(engine.hierarchy.records) == {MAIN, "billing", "bugs", API, "bugs.triage"}


@pytest.mark.asyncio
async def test_a_part_takes_only_its_own_params(pty):
    engine, methods = await _project()
    for params, match in [
        (_part(base_branch="x"), "a part takes no base_branch"),
        (_part(kind="pseudo"), "its project's kind"),
        (_part(id="api.v2"), "<project>.<part>"),
        (_part(parent="main"), "is none"),
    ]:
        with pytest.raises(ValueError, match=match):
            await methods.orchestrator_create(params)
    # billing.api or api: the same id.
    out = await methods.orchestrator_create(_part(id="billing.api"))
    assert out["orchestrator"]["id"] == API
    with pytest.raises(ValueError, match="exists"):
        await methods.orchestrator_create(_part())


@pytest.mark.asyncio
async def test_the_projects_part_limit(pty):
    engine, methods = await _project(_config(max_parts_per_project=1))
    await methods.orchestrator_create(_part())
    with pytest.raises(ValueError, match=r"has 1 parts already \(\[hierarchy\] "
                                         r"max_parts_per_project\)"):
        await methods.orchestrator_create(_part(id="ui", title="UI"))
    assert engine.hierarchy.get("billing.ui") is None
    assert not (Path(engine.hierarchy.get("billing").folder) / "parts" / "ui").exists()
    assert not engine.has_agent(session_key("billing.ui"))


@pytest.mark.asyncio
async def test_a_failed_session_leaves_no_part(pty, monkeypatch):
    engine, methods = await _project()
    monkeypatch.setattr(engine, "spawn_agent", AsyncMock(side_effect=OSError("no pty")))
    with pytest.raises(OSError):
        await methods.orchestrator_create(_part())
    assert engine.hierarchy.get(API) is None


# --- A part owns worktrees, within its project's share ---------------------


@pytest.mark.asyncio
async def test_a_part_owns_worktrees_and_spawns_within_its_projects_share(pty):
    engine, methods = await _project()
    await methods.orchestrator_create(_part())
    engine._tokens["tok-api"] = (API_KEY, "")

    created = await methods.create_worktree({"branch": "api-invoices", "caller": "tok-api"})
    # From the project's base branch, owned by the part.
    assert engine.world.created[-1] == ("api-invoices", BASE)
    key = "repo:api-invoices"
    assert engine.hierarchy.owner_id(key) == API
    assert engine.hierarchy.owners[key]["by"] == "orch:billing.api"
    out = await methods.spawn_agent({"worktree_path": created["path"], "caller": "tok-api",
                                     "instruction": "build the endpoint"})
    # Its worker's finished turns are held for the part.
    assert engine.overlay.spawners(key) == {out["agent_id"]: ("orch:billing.api", API_KEY)}
    # The project's subtree holds it; the part's own scope too.
    assert engine.hierarchy.in_subtree("billing", key)
    assert hierarchy_mod.project_agents(engine, "billing") == 1

    # The project's share binds the part.
    engine.hierarchy.update("billing", limits={"max_concurrent_agents": 1})
    with pytest.raises(ValueError, match=r"project 'billing' runs 1 agents"):
        await methods.spawn_agent({"worktree_path": created["path"], "caller": "tok-api",
                                   "instruction": "another"})


@pytest.mark.asyncio
async def test_a_part_acts_only_on_its_own_items(pty):
    engine, methods = await _project()
    await methods.orchestrator_create(_part())
    engine._tokens["tok-api"] = (API_KEY, "")
    # billing's own item is not the part's.
    engine.hierarchy.default_owner("repo:feat", "billing", "orch:billing")
    with pytest.raises(ValueError, match="not in orch:billing.api's scope"):
        await methods.spawn_agent({"worktree_path": FEAT, "instruction": "x",
                                   "caller": "tok-api"})
    with pytest.raises(ValueError, match="never deletes"):
        await methods.remove_worktree({"worktree_path": FEAT, "caller": "tok-api"})
    # The project acts on its part's items.
    engine.hierarchy.default_owner("repo:feat", API, "orch:billing.api")
    engine.hierarchy.owners["repo:feat"]["owner"] = API
    out = await methods.spawn_agent({"worktree_path": FEAT, "instruction": "x",
                                     "caller": "tok-billing"})
    assert out["agent_id"]


def test_a_part_moves_nothing_but_onto_itself():
    store = hierarchy_mod.Hierarchy()
    store.create("billing", level="project", title="Billing")
    store.create(API, level="part", parent="billing", title="API")
    store.default_owner("repo:api", API, "orch:billing.api")
    assert store.can_move(API, "repo:api", API) == (True, "item")
    assert not store.can_move(API, "repo:api", "billing")[0]
    assert not store.can_move(API, f"orch:{API}", "billing")[0]


# --- Routing: the part first, then its project -----------------------------


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> float:
        return self.now


def _routing(config: Config | None = None):
    """main, billing and its part billing.api (owns feat), all running."""
    engine = make_engine([worktree(REPO), worktree(FEAT, "feat", is_main=False)],
                         config=config or _config())
    clock = Clock()
    engine.status.clock = clock
    engine.first_responder.presence.connected = lambda: True
    engine.head_sha = AsyncMock(return_value=None)
    store = engine.hierarchy
    store.create("billing", level="project", title="Billing")
    store.create(API, level="part", parent="billing", title="API")
    store.default_owner("repo:feat", API, "orch:billing.api")
    for path, token in ((ORCHESTRATOR_KEY, "tok-main"), (BILLING_KEY, "tok-billing"),
                        (API_KEY, "tok-api")):
        _agent(engine, path, "", "running", token)
    _agent(engine, FEAT, "a1")
    return engine, clock


def _agent(engine, path, agent_id, status="running", token=None):
    engine.registry.states.setdefault(path, {})[agent_id] = AgentState(
        status=AgentStatus(status), agent_id=agent_id)
    session = MagicMock()
    session.worktree_path, session.agent_id = path, agent_id
    session.running = True
    session.send_input = AsyncMock()
    add_session(engine, session, kind="orchestrator" if path == ORCHESTRATOR_KEY else "agent")
    engine._tokens[token or f"tok-{agent_id}"] = (path, agent_id)
    return session


async def _ask(engine, **changes):
    return (await EngineMethods(engine).request_decision(
        {**BRIEF, **changes, "caller": "tok-a1"}))["decision"]


def _letters(engine, key):
    return [x for x in engine.first_responder.mailbox._letters if x.slot == (key, "")]


@pytest.mark.asyncio
async def test_a_brief_from_a_parts_worker_reaches_the_part_then_climbs_to_the_project():
    engine, clock = _routing()
    record = await _ask(engine)
    assert record["routed"]["holder_id"] == API
    # The part's window: escalate_after_min.part (5 min).
    assert record["routed"]["escalates_at"] == NOW + 300
    assert _letters(engine, API_KEY) and not _letters(engine, BILLING_KEY)
    row = next(r for r in engine.status.list(include_done=True)["rows"]
               if r["key"] == "repo:feat")
    assert row["owner"]["path"] == ["billing", "api"]
    assert row["state"] == "billing.api · looking"

    out = await EngineMethods(engine).decision_escalate(
        {"id": record["id"], "note": "a project call", "caller": "tok-api"})
    assert out["decision"]["routed"]["holder_id"] == "billing"
    assert out["decision"]["routed"]["hops"] == 1
    assert _letters(engine, BILLING_KEY)
    assert "escalated to billing: a project call" in [
        e["text"] for e in engine.overlay.timeline["repo:feat"]]


@pytest.mark.asyncio
async def test_an_unanswered_brief_climbs_from_the_part_after_five_minutes():
    engine, clock = _routing()
    did = (await _ask(engine))["id"]
    clock.now += 4 * 60
    engine.first_responder.check(clock.now)
    assert engine.overlay.decisions[did]["routed"]["holder_id"] == API
    clock.now += 61
    engine.first_responder.check(clock.now)
    assert engine.overlay.decisions[did]["routed"]["holder_id"] == "billing"


@pytest.mark.asyncio
async def test_a_part_not_running_skips_to_its_project():
    engine, _ = _routing()
    engine.get_session(API_KEY, "").running = False
    assert (await _ask(engine))["routed"]["holder_id"] == "billing"


@pytest.mark.asyncio
async def test_a_part_answers_quick_briefs_only_by_default():
    engine, _ = _routing()
    engine.first_responder.presence.set("away")
    methods = EngineMethods(engine)
    deep = await _ask(engine, **{"class": "deep"})
    with pytest.raises(ValueError, match="Not within your mandate"):
        await methods.decision_answer({"id": deep["id"], "choice": "A", "reason": "r",
                                       "caller": "tok-api"})
    # Its project may answer the same kind of brief.
    assert "answer_reversible" in engine.first_responder.away_allowed("billing")
    assert "answer_reversible" not in engine.first_responder.away_allowed(API)

    engine2, _ = _routing()
    quick = await _ask(engine2)
    out = await EngineMethods(engine2).decision_answer(
        {"id": quick["id"], "choice": "A", "reason": "r", "caller": "tok-api"})
    assert out["decision"]["state"] == "answered"


@pytest.mark.asyncio
async def test_the_part_mandate_follows_the_config():
    engine, _ = _routing(_config(part_away_allow=["answer_quick", "answer_reversible"]))
    allowed = engine.first_responder.away_allowed(API)
    assert "answer_reversible" in allowed and "answer_partly" not in allowed
    # Never wider than the project's.
    engine, _ = _routing(_config(project_away_allow=["answer_quick"],
                                 part_away_allow=["answer_quick", "answer_reversible"]))
    assert engine.first_responder.away_allowed(API) == ("answer_quick",)


def test_config_reads_the_h6_keys(tmp_path):
    (tmp_path / ".lazyagent.toml").write_text(
        '[hierarchy]\nenabled = true\npart_mode = "subagent"\n'
        '[hierarchy.mandate.part]\naway_allow = ["answer_quick", "relay", "bogus"]\n')
    config = load_config(str(tmp_path)).hierarchy
    assert config.part_mode == "subagent"
    assert config.part_away_allow == ["answer_quick", "relay"]
    (tmp_path / ".lazyagent.toml").write_text('[hierarchy]\npart_mode = "teams"\n')
    assert load_config(str(tmp_path)).hierarchy.part_mode == "session"


# --- Restore ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_restart_restores_the_part(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    provider = _claude_like(tmp_path)
    manifest = tmp_path / "state" / "m.manifest.json"
    engines: list[Engine] = []

    def start():
        engine = make_engine([worktree(str(repo))], repo_root=str(repo), provider=provider,
                             config=_config())
        engine.open_manifest(manifest)
        engines.append(engine)
        return engine

    try:
        first = start()
        methods = EngineMethods(first)
        await methods.orchestrator_create({"title": "Billing", "id": "billing",
                                           "project_worker": False})
        created = await methods.orchestrator_create(
            {"title": "API", "level": "part", "parent": "billing"})
        assert first.has_agent(API_KEY)
        await first.stop()

        second = start()
        offered = {e.worktree_path: e for e in second.list_restorable()}
        assert set(offered) == {BILLING_KEY, API_KEY}
        assert (offered[API_KEY].orch_id, offered[API_KEY].kind) == (API, "orchestrator")
        result = await second.restore_agents()
        assert result["failed"] == []
        assert second.has_agent(API_KEY) and second.has_agent(BILLING_KEY)
        session = second.get_session(API_KEY, "")
        assert f"cd {created['folder']}" in session.command
        assert second.hierarchy.get(API).parent == "billing"
        await _until(lambda: "your turn>" in session.screen_text())
    finally:
        for engine in engines:
            await engine.stop()


# --- part_mode = "subagent" (experimental) ---------------------------------


@pytest.mark.asyncio
async def test_a_subagent_part_has_no_session(pty):
    engine, methods = await _project(_config(part_mode="subagent"))
    result = await methods.orchestrator_create(_part(model="haiku"))
    record = engine.hierarchy.get(API)
    assert record.mode == SUBAGENT
    assert result["session"] is None and not engine.has_agent(API_KEY)
    assert result["orchestrator"]["mode"] == "subagent"
    path = Path(engine.hierarchy.get("billing").folder) / ".claude" / "agents" / "api.md"
    assert result["subagent"] == {"name": "api", "path": str(path), "experimental": True}
    text = path.read_text()
    assert text.startswith("---\nname: api\n") and "model: haiku" in text
    assert "subagent of the project orchestrator's session" in text
    assert "a **subagent** of the project orchestrator's session" in (
        Path(result["folder"]) / "MANDATE.md").read_text()
    # The project orchestrator hears of it.
    assert any(x.tag == f"part-created:{API}" for x in _letters(engine, BILLING_KEY))
    # Never alive: its items' briefs go to its project.
    assert not hierarchy_mod.alive(engine, API)
    engine.hierarchy.default_owner("repo:feat", API, "orch:billing")
    assert hierarchy_mod.responders(engine, "repo:feat") == ["billing"]


@pytest.mark.asyncio
async def test_off_a_part_is_refused():
    engine = make_engine([worktree(REPO, "main")])
    with pytest.raises(ValueError, match="enabled"):
        await EngineMethods(engine).orchestrator_create(_part())
