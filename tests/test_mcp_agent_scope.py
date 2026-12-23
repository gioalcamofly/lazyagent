"""Whose agents the MCP agent tools act on (proposal 0015): the tools of
lazyagent.mcp_server, over the legacy IPC socket, as the MCP server of the
session that calls would run them (real PTYs, the fake agent)."""

from __future__ import annotations

import json

import pytest
import pytest_asyncio

from lazyagent import mcp_server
from lazyagent.agent_providers import AGENT_TOKEN_ENV, MCP_SERVER_NAME
from lazyagent.config import Config, HierarchyConfig
from lazyagent.engine.hierarchy import MAIN, session_key
from lazyagent.engine.methods import EngineMethods
from lazyagent.engine.registry import ORCHESTRATOR_KEY
from tests.engine.fakes import hooked_fake_agent_provider, hooks_dir, make_engine, worktree

pytestmark = pytest.mark.asyncio

BILLING_KEY = session_key("billing")
API_KEY = session_key("billing.api")
DOCS_KEY = session_key("docs")
OWNERS = {"feat": "billing", "docs": "docs", "fix": MAIN}


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(mcp_server, "_cached_client", None)


def _as(engine, key, monkeypatch) -> None:
    """Call as ``key``'s session; None: a session lazyagent did not spawn."""
    monkeypatch.setenv("LAZYAGENT_SOCKET", engine.socket_path)
    monkeypatch.setattr(mcp_server, "_cached_client", None)
    if key is None:
        monkeypatch.delenv(AGENT_TOKEN_ENV, raising=False)
        return
    [agent_id] = engine.agent_ids(key)
    config = json.loads(
        (hooks_dir(engine.get_session(key, agent_id)) / "mcp-config.json").read_text())
    monkeypatch.setenv(
        AGENT_TOKEN_ENV, config["mcpServers"][MCP_SERVER_NAME]["env"][AGENT_TOKEN_ENV])


@pytest_asyncio.fixture
async def setup(tmp_path):
    """``(engine, paths, restart)``: main, the projects billing (owns feat;
    has the part billing.api) and docs (owns docs); fix is main's. An agent
    runs in each worktree. ``restart()``: the engine that follows it."""
    paths = {name: str(tmp_path / f"repo-{name}") for name in OWNERS}
    repo = tmp_path / "repo"
    for path in (repo, *paths.values()):
        (tmp_path / path).mkdir()
    worktrees = [worktree(str(repo), "main"),
                 *(worktree(path, name, is_main=False) for name, path in paths.items())]
    provider = hooked_fake_agent_provider(tmp_path)
    engines = []

    async def start():
        engine = make_engine(
            list(worktrees), repo_root=str(repo), provider=provider,
            config=Config(hierarchy=HierarchyConfig(enabled=True, project_worker=False)))
        engine.open_manifest(tmp_path / "manifest.json")
        engines.append(engine)
        await engine.start()
        return engine

    async def restart():
        await engines[-1].stop()
        return await start()

    engine = await start()
    try:
        methods = EngineMethods(engine)
        for name in ("billing", "docs"):
            await methods.orchestrator_create(
                {"title": name, "id": name, "kind": "pseudo", "project_worker": False})
        await methods.orchestrator_create(
            {"title": "API", "id": "api", "level": "part", "parent": "billing"})
        await methods.spawn_agent({"worktree_path": str(repo), "kind": "orchestrator"})
        for name, owner in OWNERS.items():
            engine.hierarchy.default_owner(f"repo:{name}", owner, "user")
            await engine.spawn_agent(paths[name])
        yield engine, paths, restart
    finally:
        await engines[-1].stop()


async def _all_three(path: str) -> None:
    await mcp_server.read_agent_output(path)
    sent = await mcp_server.send_agent_input(path, "go on", confirm=False)
    assert sent["status"] == "sent"
    assert (await mcp_server.stop_agent(path))["status"] == "stopped"


def _tools(path: str):
    return [
        lambda: mcp_server.read_agent_output(path),
        lambda: mcp_server.send_agent_input(path, "go on", confirm=False),
        lambda: mcp_server.stop_agent(path),
    ]


@pytest.mark.parametrize("name", ["docs", "fix"])
async def test_a_project_orchestrator_is_refused_on_anothers_agent(setup, monkeypatch, name):
    engine, paths, _ = setup
    _as(engine, BILLING_KEY, monkeypatch)
    for call in _tools(paths[name]):
        with pytest.raises(RuntimeError, match=(
                f"repo:{name} is not in orch:billing's scope "
                rf"\(owned by orch:{OWNERS[name]}\)")):
            await call()
    assert len(engine.agent_ids(paths[name])) == 1


async def test_its_own_agent_is_its_to_drive_and_the_stop_is_in_its_name(setup, monkeypatch):
    engine, paths, _ = setup
    _as(engine, BILLING_KEY, monkeypatch)
    await _all_three(paths["feat"])
    assert engine.agent_ids(paths["feat"]) == []
    last = [e for e in engine.overlay.timeline["repo:feat"] if e["kind"] == "agent"][-1]
    assert last["actor"] == "orch:billing"


async def test_a_project_drives_its_parts_session_and_no_other(setup, monkeypatch):
    engine, _, _ = setup
    _as(engine, BILLING_KEY, monkeypatch)
    for key, whose in ((DOCS_KEY, "docs"), (ORCHESTRATOR_KEY, MAIN)):
        for call in _tools(key):
            with pytest.raises(RuntimeError, match=f"is orch:{whose}'s session"):
                await call()
    # A part does not reach up to its project.
    _as(engine, API_KEY, monkeypatch)
    with pytest.raises(RuntimeError, match="is orch:billing's session"):
        await mcp_server.stop_agent(BILLING_KEY)
    _as(engine, BILLING_KEY, monkeypatch)
    await _all_three(API_KEY)


@pytest.mark.parametrize("caller", [ORCHESTRATOR_KEY, None], ids=["main", "user"])
async def test_main_and_the_user_drive_any_agent(setup, monkeypatch, caller):
    engine, paths, _ = setup
    _as(engine, caller, monkeypatch)
    for path in (*paths.values(), DOCS_KEY):
        await _all_three(path)
    last = [e for e in engine.overlay.timeline["repo:docs"] if e["kind"] == "agent"][-1]
    assert last["actor"] == ("orchestrator" if caller else "user")


async def test_restorable_agents_are_scoped_too(setup, monkeypatch):
    _, paths, restart = setup
    engine = await restart()
    ids = {e.worktree_path: e.id for e in engine.list_restorable()}
    await engine.restore_agents([ids[BILLING_KEY]])
    _as(engine, BILLING_KEY, monkeypatch)
    for tool in (mcp_server.restore_agents, mcp_server.dismiss_restorable):
        with pytest.raises(RuntimeError, match="name the agents"):
            await tool()
        with pytest.raises(RuntimeError, match=r"owned by orch:docs\)"):
            await tool(ids=[ids[paths["docs"]]])
        with pytest.raises(RuntimeError, match="is orch:docs's session"):
            await tool(ids=[ids[DOCS_KEY]])
    result = await mcp_server.restore_agents(ids=[ids[paths["feat"]]])
    assert [r["worktree_path"] for r in result["restored"]] == [paths["feat"]]
    assert await mcp_server.dismiss_restorable(ids=[ids[API_KEY]]) == {
        "dismissed": [ids[API_KEY]]}
    # The user names none: all that is left.
    _as(engine, None, monkeypatch)
    dismissed = (await mcp_server.dismiss_restorable())["dismissed"]
    assert {ids[paths["docs"]], ids[paths["fix"]], ids[DOCS_KEY]} <= set(dismissed)


# --- a token whose agent is gone ---


async def test_a_gone_agents_token_is_refused(setup, monkeypatch):
    _, paths, restart = setup
    engine = await restart()
    ids = {e.worktree_path: e.id for e in engine.list_restorable()}
    await engine.restore_agents([ids[BILLING_KEY], ids[paths["feat"]]])
    _as(engine, BILLING_KEY, monkeypatch)
    [agent_id] = engine.agent_ids(BILLING_KEY)
    engine.stop_agent(BILLING_KEY, agent_id)
    left = {e.id for e in engine.list_restorable()}
    calls = [
        *_tools(paths["feat"]),
        mcp_server.restore_agents,
        mcp_server.dismiss_restorable,
        lambda: mcp_server.restore_agents(ids=[ids[paths["docs"]]]),
        lambda: mcp_server.dismiss_restorable(ids=[ids[paths["docs"]]]),
    ]
    for call in calls:
        with pytest.raises(RuntimeError, match="Unknown caller token: its agent is gone"):
            await call()
    assert len(engine.agent_ids(paths["feat"])) == 1
    assert {e.id for e in engine.list_restorable()} == left


async def test_a_gone_agents_token_still_passes_with_the_hierarchy_off(setup, monkeypatch):
    engine, paths, _ = setup
    engine.config.hierarchy.enabled = False
    monkeypatch.setenv("LAZYAGENT_SOCKET", engine.socket_path)
    monkeypatch.setenv(AGENT_TOKEN_ENV, "gone")
    await _all_three(paths["feat"])
    last = [e for e in engine.overlay.timeline["repo:feat"] if e["kind"] == "agent"][-1]
    assert last["actor"] == "engine"


# --- session notes ---


async def _write_notes(path: str) -> list[str]:
    """Both writing tools on ``path``'s agent; who each write was by."""
    added = await mcp_server.notes_append("Decisions", "use sqlite", worktree_path=path)
    replaced = await mcp_server.notes_replace_section(
        "Pending", "- [ ] tests", if_rev=added["rev"], worktree_path=path)
    text = (await mcp_server.notes_read(worktree_path=path))["text"]
    assert "- use sqlite" in text and "- [ ] tests" in text
    return [added["by"], replaced["by"]]


async def test_a_project_writes_the_notes_of_its_workers_and_parts(setup, monkeypatch):
    engine, paths, _ = setup
    engine.hierarchy.own("repo:docs", "billing.api", "user")
    _as(engine, BILLING_KEY, monkeypatch)
    for path in (paths["feat"], paths["docs"], API_KEY):
        assert await _write_notes(path) == ["orchestrator"] * 2
    assert await _write_notes(BILLING_KEY) == ["agent"] * 2
    # A part: its own items.
    _as(engine, API_KEY, monkeypatch)
    added = await mcp_server.notes_append("Doubts", "which db?", worktree_path=paths["docs"])
    assert added["by"] == "orchestrator"


async def test_a_project_is_refused_on_anothers_notes(setup, monkeypatch):
    engine, paths, _ = setup
    refused = {
        paths["docs"]: r"owned by orch:docs\)",
        paths["fix"]: r"owned by orch:main\)",
        DOCS_KEY: "is orch:docs's session",
        ORCHESTRATOR_KEY: "is orch:main's session",
    }
    _as(engine, BILLING_KEY, monkeypatch)
    for path, match in refused.items():
        with pytest.raises(RuntimeError, match=match):
            await mcp_server.notes_append("Decisions", "x", worktree_path=path)
        with pytest.raises(RuntimeError, match=match):
            await mcp_server.notes_replace_section("Decisions", "x", 0, worktree_path=path)
        assert (await mcp_server.notes_read(worktree_path=path))["empty"]
    # A part does not reach up to its project.
    _as(engine, API_KEY, monkeypatch)
    with pytest.raises(RuntimeError, match="is orch:billing's session"):
        await mcp_server.notes_append("Decisions", "x", worktree_path=BILLING_KEY)


@pytest.mark.parametrize("caller", [ORCHESTRATOR_KEY, None], ids=["main", "user"])
async def test_main_and_the_user_write_any_notes(setup, monkeypatch, caller):
    engine, paths, _ = setup
    _as(engine, caller, monkeypatch)
    for path in (*paths.values(), DOCS_KEY):
        assert await _write_notes(path) == ["orchestrator" if caller else "user"] * 2


async def test_a_worker_still_writes_only_its_own_notes(setup, monkeypatch):
    engine, paths, _ = setup
    _as(engine, paths["feat"], monkeypatch)
    with pytest.raises(RuntimeError, match="may only write its own notes"):
        await mcp_server.notes_append("Decisions", "x", worktree_path=paths["docs"])
