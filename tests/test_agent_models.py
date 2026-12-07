"""The model a spawned agent runs on ([agents.models], [agents]
model_ceiling): the choice and its clamp, the CLI default the ceiling
follows, the config, the command line, and the engine, MCP and restore
paths."""

from __future__ import annotations

import dataclasses
import json
import shlex

import pytest

from lazyagent import mcp_server
from lazyagent.agent_models import (
    DEFAULT_MODEL_TIERS,
    choose_model,
    cli_default_model,
    tier_of,
)
from lazyagent.agent_providers import get_agent_provider
from lazyagent.config import load_config
from lazyagent.engine.manifest import Entry
from tests.test_mcp_notes import engine  # noqa: F401  (fixture)

TIERS = ["haiku", "sonnet", "opus"]


def _argv(command: str) -> list[str]:
    script = shlex.split(command)[2]
    return shlex.split(script.rpartition(" && exec ")[2])


# --- Choice ---------------------------------------------------------------


def test_no_model_or_default_is_the_cli_default():
    assert choose_model(None, TIERS, "sonnet", None).model is None
    assert choose_model("default", TIERS, "sonnet", None).model is None


def test_within_the_ceiling_is_kept():
    choice = choose_model("haiku", TIERS, "sonnet", None)
    assert (choice.model, choice.clamped_from, choice.ceiling) == ("haiku", None, "sonnet")


def test_above_the_ceiling_is_clamped_and_says_so():
    choice = choose_model("opus", TIERS, "sonnet", None)
    assert choice.to_dict() == {
        "model": "sonnet", "clamped_from": "opus", "model_ceiling": "sonnet"
    }


def test_an_unknown_alias_lists_the_valid_ones():
    with pytest.raises(ValueError, match="Unknown model 'gpt'.*haiku, sonnet, opus, default"):
        choose_model("gpt", TIERS, "sonnet", None)


def test_the_default_ceiling_follows_the_cli_default():
    assert choose_model("opus", TIERS, "default", "claude-haiku-4-5").model == "haiku"
    assert choose_model("opus", TIERS, "default", "opus[1m]").clamped_from is None


def test_an_unresolved_ceiling_does_not_clamp_and_says_so():
    for cli_default in (None, "some-other-model"):
        choice = choose_model("opus", TIERS, "default", cli_default)
        assert (choice.model, choice.clamped_from) == ("opus", None)
        assert "not clamped" in choice.note
    assert "not clamped" in choose_model("opus", TIERS, "turbo", None).note


def test_tier_of():
    assert tier_of("sonnet", TIERS) == "sonnet"
    assert tier_of("claude-sonnet-4-5-20250929", TIERS) == "sonnet"
    assert tier_of("gpt-5", TIERS) is None
    assert tier_of(None, TIERS) is None


def test_the_cli_default_precedence(tmp_path):
    settings = tmp_path / "claude" / "settings.json"
    settings.parent.mkdir()
    settings.write_text(json.dumps({"model": "haiku"}))
    env = {"CLAUDE_CONFIG_DIR": str(settings.parent)}
    assert cli_default_model("claude", env=env) == "haiku"
    env["ANTHROPIC_MODEL"] = "sonnet"
    assert cli_default_model("claude", env=env) == "sonnet"
    assert cli_default_model("claude", args=["--model", "opus"], env=env) == "opus"
    assert cli_default_model("claude", args=["--model=opus"], env=env) == "opus"
    assert cli_default_model("claude", env={"HOME": str(tmp_path / "none")}) is None
    assert cli_default_model("codex", env=env) is None


# --- Config ---------------------------------------------------------------


def test_config_defaults(tmp_path):
    agent = load_config(tmp_path).agent
    assert agent.model_ceiling == "default"
    assert agent.models == DEFAULT_MODEL_TIERS


def test_config_reads_the_ceiling_and_tiers(tmp_path, caplog):
    (tmp_path / ".lazyagent.toml").write_text(
        '[agents]\nmodel_ceiling = "sonnet"\n'
        '[agents.models]\nclaude = ["haiku", "sonnet", "opus", "mythic"]\ncodex = "bad"\n'
    )
    agent = load_config(tmp_path).agent
    assert agent.model_ceiling == "sonnet"
    assert agent.models["claude"] == ["haiku", "sonnet", "opus", "mythic"]
    assert "codex" not in agent.models
    assert "ignoring [agents.models] codex" in caplog.text


# --- Command line ---------------------------------------------------------


def test_claude_gets_the_model_flag(tmp_path):
    claude = get_agent_provider("claude")
    base = claude.build_command(str(tmp_path), runtime_context=_ctx(claude, tmp_path))
    assert "--model" not in _argv(base)
    argv = _argv(claude.build_command(
        str(tmp_path), runtime_context=_ctx(claude, tmp_path), model="haiku"
    ))
    assert argv[argv.index("--model") + 1] == "haiku"
    # A resume keeps it.
    argv = _argv(claude.build_command(
        str(tmp_path), runtime_context=_ctx(claude, tmp_path), model="haiku",
        resume_conversation="conv-1",
    ))
    assert argv[1:3] == ["--resume", "conv-1"]
    assert argv[argv.index("--model") + 1] == "haiku"


def _ctx(provider, path):
    from lazyagent.agent_providers import ProviderRuntimeContext

    return ProviderRuntimeContext(provider.name, str(path), provider.observation_mode)


# --- Engine, MCP, restore -------------------------------------------------

pytestmark_asyncio = pytest.mark.asyncio


def _with_model_flag(running) -> None:
    provider = running._provider("claude")
    flagged = dataclasses.replace(provider, model_flag="--model")
    running._provider = lambda name: flagged


def _model_flag(running, path, agent_id) -> str | None:
    words = _argv(running.get_session(path, agent_id).command)
    return words[words.index("--model") + 1] if "--model" in words else None


@pytestmark_asyncio
async def test_haiku_runs_with_model_haiku(engine):  # noqa: F811
    _with_model_flag(engine)
    feat = engine.feat
    result = await mcp_server.spawn_agent(feat, model="haiku")
    assert result["model"] == "haiku" and "clamped_from" not in result
    assert _model_flag(engine, feat, result["agent_id"]) == "haiku"
    listed = await mcp_server.list_agents(feat)
    assert {a["agent_id"]: a["model"] for a in listed["agents"]} == {
        result["agent_id"]: "haiku"
    }


@pytestmark_asyncio
async def test_no_model_leaves_the_command_unchanged(engine):  # noqa: F811
    _with_model_flag(engine)
    feat = engine.feat
    plain = await mcp_server.spawn_agent(feat)
    named = await mcp_server.spawn_agent(feat, model="default")
    assert "model" not in plain and "model" not in named
    for agent_id in (plain["agent_id"], named["agent_id"]):
        assert _model_flag(engine, feat, agent_id) is None


@pytestmark_asyncio
async def test_opus_above_a_sonnet_ceiling_is_clamped(engine):  # noqa: F811
    _with_model_flag(engine)
    engine.config.agent.model_ceiling = "sonnet"
    feat = engine.feat
    result = await mcp_server.spawn_agent(feat, model="opus")
    assert (result["model"], result["clamped_from"]) == ("sonnet", "opus")
    assert _model_flag(engine, feat, result["agent_id"]) == "sonnet"


@pytestmark_asyncio
async def test_the_default_ceiling_reads_anthropic_model(engine, monkeypatch):  # noqa: F811
    _with_model_flag(engine)
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-haiku-4-5")
    result = await mcp_server.spawn_agent(engine.feat, model="opus")
    assert (result["model"], result["clamped_from"]) == ("haiku", "opus")


@pytestmark_asyncio
async def test_an_unresolved_ceiling_is_said(engine):  # noqa: F811
    _with_model_flag(engine)
    result = await mcp_server.spawn_agent(engine.feat, model="opus")
    assert result["model"] == "opus" and "not clamped" in result["model_note"]


@pytestmark_asyncio
async def test_an_unknown_alias_is_an_error(engine):  # noqa: F811
    _with_model_flag(engine)
    with pytest.raises(RuntimeError, match="Unknown model 'gpt'.*haiku, sonnet, opus"):
        await mcp_server.spawn_agent(engine.feat, model="gpt")
    assert engine.agents_payload(engine.feat) == []


@pytestmark_asyncio
async def test_a_provider_without_models_refuses_one(engine):  # noqa: F811
    with pytest.raises(ValueError, match="not supported"):
        await engine.spawn_agent(engine.feat, model="haiku")


@pytestmark_asyncio
async def test_status_rows_show_the_model(engine):  # noqa: F811
    _with_model_flag(engine)
    feat = engine.feat
    info = await engine.spawn_agent(feat, model="haiku")
    rows = (await mcp_server.status_list())["rows"]
    agents = [a for row in rows if row.get("worktree_path") == feat for a in row["agents"]]
    assert {a["id"]: a["model"] for a in agents} == {info.agent_id: "haiku"}


def test_the_manifest_round_trips_the_model():
    entry = Entry(id="e1", worktree_path="/w", agent_id="a1", kind="agent",
                  provider="claude", model="haiku")
    assert Entry.from_dict(json.loads(json.dumps(entry.to_dict()))).model == "haiku"
    data = entry.to_dict()
    del data["model"]
    assert Entry.from_dict(data).model is None, "an older engine's entry"
    assert Entry.from_dict({**data, "model": 3}).model is None


@pytestmark_asyncio
async def test_a_restore_keeps_the_model(engine):  # noqa: F811
    _with_model_flag(engine)
    feat = engine.feat
    agent = await engine.spawn_agent(feat, model="haiku")
    plain = await engine.spawn_agent(feat)
    manifest = engine.manifest
    assert manifest.get(feat, agent.agent_id).model == "haiku"
    for info in (agent, plain):
        entry = manifest.get(feat, info.agent_id)
        engine.stop_agent(feat, info.agent_id)
        entry.conversation_id = f"conv-{info.agent_id}"
        manifest.restorable[entry.id] = entry
    offered = {e["agent_id"]: e["model"]
               for e in (await mcp_server.list_restorable())["agents"]}
    assert offered == {agent.agent_id: "haiku", plain.agent_id: None}
    result = await engine.restore_agents(env=None)
    assert result["failed"] == []
    assert _model_flag(engine, feat, agent.agent_id) == "haiku"
    assert _model_flag(engine, feat, plain.agent_id) is None
    assert engine.get_agent(feat, agent.agent_id).model == "haiku"


@pytestmark_asyncio
async def test_a_restore_with_a_removed_alias_uses_the_cli_default(engine, caplog):  # noqa: F811
    _with_model_flag(engine)
    feat = engine.feat
    agent = await engine.spawn_agent(feat, model="haiku")
    entry = engine.manifest.get(feat, agent.agent_id)
    engine.stop_agent(feat, agent.agent_id)
    entry.conversation_id = "conv-x"
    engine.manifest.restorable[entry.id] = entry
    engine.config.agent.models = {"claude": ["sonnet", "opus"]}
    result = await engine.restore_agents(env=None)
    assert result["failed"] == []
    (restored,) = result["restored"]
    assert "model" not in restored
    assert "'haiku' is not in [agents.models]" in restored["model_note"]
    assert _model_flag(engine, feat, agent.agent_id) is None
    assert engine.manifest.get(feat, agent.agent_id).model is None
    assert "restored on the CLI's default" in caplog.text
