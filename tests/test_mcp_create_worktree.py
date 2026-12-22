"""Who owns a worktree made with the MCP create_worktree tool (proposal 0015):
the tools of lazyagent.mcp_server, over the legacy IPC socket, with the env
the engine gives the MCP server of the session that calls."""

from __future__ import annotations

import asyncio
import json
import subprocess

import pytest
import pytest_asyncio

from lazyagent import mcp_server
from lazyagent.agent_providers import AGENT_TOKEN_ENV, MCP_SERVER_NAME
from lazyagent.config import Config, HierarchyConfig, WorktreeConfig
from lazyagent.engine.hierarchy import MAIN, session_key
from lazyagent.engine.methods import EngineMethods
from lazyagent.worktree_manager import WorktreeManager
from tests.engine.fakes import (
    World,
    hooked_fake_agent_provider,
    hooks_dir,
    make_engine,
    worktree,
)

pytestmark = pytest.mark.asyncio

BILLING_KEY = session_key("billing")


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


def _use(engine, key, monkeypatch) -> None:
    """Run the MCP tools as the MCP server of ``key``'s session would."""
    config = json.loads(
        (hooks_dir(engine.get_session(key, "")) / "mcp-config.json").read_text())
    env = config["mcpServers"][MCP_SERVER_NAME]["env"]
    monkeypatch.setenv(AGENT_TOKEN_ENV, env[AGENT_TOKEN_ENV])
    monkeypatch.setenv("LAZYAGENT_SOCKET", engine.socket_path)
    monkeypatch.setattr(mcp_server, "_cached_client", None)


async def _project(engine, **more) -> None:
    await EngineMethods(engine).orchestrator_create(
        {"title": "Billing", "id": "billing", "instruction": "start", **more})


async def test_a_project_orchestrators_worktree_is_its_own_also_once_restored(
    tmp_path, monkeypatch
):
    repo = tmp_path / "repo"
    repo.mkdir()
    provider = hooked_fake_agent_provider(tmp_path)
    worktrees = [worktree(str(repo), "main")]

    def start():
        engine = make_engine(list(worktrees), repo_root=str(repo), provider=provider,
                             config=Config(hierarchy=HierarchyConfig(enabled=True)))
        engine.open_manifest(tmp_path / "manifest.json")
        return engine

    first = start()
    await first.start()
    try:
        await _project(first)
        _use(first, BILLING_KEY, monkeypatch)
        created = await mcp_server.create_worktree("billing-api")
        assert first.hierarchy.owner_id("repo:billing-api") == "billing"
        assert first.hierarchy.owners["repo:billing-api"]["by"] == "orch:billing"
        # In its scope: it can start its worker there.
        await mcp_server.spawn_agent(created["path"], instruction="build it")
    finally:
        await first.stop()

    second = start()
    await second.start()
    try:
        result = await second.restore_agents()
        assert BILLING_KEY in [r["worktree_path"] for r in result["restored"]]
        _use(second, BILLING_KEY, monkeypatch)
        await mcp_server.create_worktree("billing-ui", base_branch="main")
        assert second.hierarchy.owner_id("repo:billing-ui") == "billing"
    finally:
        await second.stop()


# --- A custom create command (real git): slow, or failing half way ---


class GitWorld(World):
    """The real git."""

    def manager(self, repo_path: str) -> WorktreeManager:
        return WorktreeManager(repo_path)


def _git(cwd, *args) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=cwd, check=True, capture_output=True)


@pytest_asyncio.fixture
async def custom(tmp_path, monkeypatch):
    """``custom(create)``: an engine with that create command and billing's
    session as the caller of the MCP tools."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "commit", "--allow-empty", "-m", "first")
    engines = []

    async def make(create: str):
        engine = make_engine(
            world=GitWorld([worktree(str(repo), "main")]), repo_root=str(repo),
            provider=hooked_fake_agent_provider(tmp_path),
            config=Config(hierarchy=HierarchyConfig(enabled=True, project_worker=False)))
        engines.append(engine)
        await engine.start()
        await _project(engine)  # its own worker worktree: with plain git
        engine.config.worktree = WorktreeConfig(create=create)
        _use(engine, BILLING_KEY, monkeypatch)
        return engine

    yield make
    for engine in engines:
        await engine.stop()


ADD = "git worktree add -q -b {branch} {path} {base}"


async def test_the_owner_is_known_while_the_bootstrap_still_runs(custom, tmp_path):
    """The caller's tool call timed out; the worktree is there already, and
    the orchestrator goes on with it."""
    go = tmp_path / "go"
    engine = await custom(f"{ADD} && while [ ! -e {go} ]; do sleep 0.02; done")
    call = asyncio.create_task(mcp_server.create_worktree("slow"))
    path = tmp_path / "repo-slow"
    for _ in range(250):
        if (path / ".git").exists():
            break
        await asyncio.sleep(0.02)
    call.cancel()
    await asyncio.gather(call, return_exceptions=True)
    try:
        engine.refresh_worktrees()
        assert engine.hierarchy.owner_id("repo:slow") == "billing"
        await mcp_server.spawn_agent(str(path), instruction="build it")
    finally:
        go.touch()


async def test_a_failed_bootstrap_that_left_the_worktree_keeps_its_owner(custom):
    engine = await custom(f"{ADD} && exit 3")
    with pytest.raises(RuntimeError, match="WORKTREE_ERROR"):
        await mcp_server.create_worktree("half")
    assert engine.hierarchy.owner_id("repo:half") == "billing"


async def test_a_create_that_made_nothing_records_nothing(custom):
    engine = await custom("exit 3")
    before = dict(engine.hierarchy.owners)
    with pytest.raises(RuntimeError, match="WORKTREE_ERROR"):
        await mcp_server.create_worktree("none")
    assert engine.hierarchy.owners == before


async def test_a_failed_create_takes_no_worktree_that_was_there(custom, tmp_path):
    engine = await custom(ADD)
    _git(tmp_path / "repo", "worktree", "add", "-b", "theirs", str(tmp_path / "repo-theirs"))
    engine.refresh_worktrees()
    with pytest.raises(RuntimeError, match="WORKTREE_ERROR"):
        await mcp_server.create_worktree("theirs")
    assert engine.hierarchy.owner_id("repo:theirs") == MAIN


async def test_an_unknown_token_is_refused_before_anything_is_made(custom, monkeypatch):
    engine = await custom(ADD)
    monkeypatch.setenv(AGENT_TOKEN_ENV, "stale")
    with pytest.raises(RuntimeError, match="Unknown caller token"):
        await mcp_server.create_worktree("lost")
    engine.refresh_worktrees()
    assert "lost" not in [wt.branch for wt in engine.worktrees]
    assert "repo:lost" not in engine.hierarchy.owners
