"""The model a spawned agent runs on ([agents.models], [agents]
model_ceiling): the choice and its clamp, the CLI default the ceiling
follows, the config, the command line, and the engine, MCP and restore
paths."""

from __future__ import annotations

import dataclasses
import json
import pathlib
import shlex

import pytest

from lazyagent import mcp_server
from lazyagent.agent_models import (
    DEFAULT_MODEL_TIERS,
    ceiling_for,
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


def test_tier_of_prefers_the_longest_match():
    gemini = DEFAULT_MODEL_TIERS["gemini"]
    assert tier_of("gemini-2.5-flash-lite", gemini) == "flash-lite"
    assert tier_of("gemini-2.5-flash", gemini) == "flash"
    assert tier_of("gemini-3-pro-preview", gemini) == "pro"
    assert tier_of("auto", gemini) is None
    codex = DEFAULT_MODEL_TIERS["codex"]
    for model in codex:
        assert tier_of(model, codex) == model
        assert tier_of(model.upper(), codex) == model
    # Two tiers, neither inside the other: ambiguous.
    assert tier_of("flash-pro", gemini) is None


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
    assert cli_default_model("aider", env=env) is None


def test_the_codex_cli_default(tmp_path):
    home = tmp_path / "codex"
    home.mkdir()
    env = {"HOME": str(tmp_path / "none"), "CODEX_HOME": str(home)}
    assert cli_default_model("codex", env=env) is None
    (home / "config.toml").write_text(
        'model = "gpt-6.2-sol"\nmodel_reasoning_effort = "high"\n'
        '[mcp_servers.x]\nmodel = "not this one"\n'
    )
    assert cli_default_model("codex", env=env) == "gpt-6.2-sol"
    for args in (["-m", "o3"], ["--model", "o3"], ["--model=o3"], ["-c", "model=o3"],
                 ["-c", 'model="o3"']):
        assert cli_default_model("codex", args=args, env=env) == "o3", args
    (home / "config.toml").write_text("not toml [")
    assert cli_default_model("codex", env=env) is None
    # Without CODEX_HOME: ~/.codex.
    (tmp_path / "h" / ".codex").mkdir(parents=True)
    (tmp_path / "h" / ".codex" / "config.toml").write_text('model = "gpt-6.2-sol"\n')
    assert cli_default_model("codex", env={"HOME": str(tmp_path / "h")}) == "gpt-6.2-sol"


def test_the_gemini_cli_default(tmp_path):
    home = tmp_path / "g"
    (home / ".gemini").mkdir(parents=True)
    settings = home / ".gemini" / "settings.json"
    env = {"HOME": str(home)}
    assert cli_default_model("gemini", env=env) is None
    settings.write_text(json.dumps({"model": {"name": "gemini-2.5-flash"}}))
    assert cli_default_model("gemini", env=env) == "gemini-2.5-flash"
    settings.write_text(json.dumps({"model": "gemini-2.5-pro"}))  # not a documented shape
    assert cli_default_model("gemini", env=env) is None
    env["GEMINI_MODEL"] = "flash-lite"
    assert cli_default_model("gemini", env=env) == "flash-lite"
    assert cli_default_model("gemini", args=["-m", "pro"], env=env) == "pro"
    assert cli_default_model("gemini", args=["-c", "model=pro"], env=env) == "flash-lite"
    other = tmp_path / "other"
    (other / ".gemini").mkdir(parents=True)
    (other / ".gemini" / "settings.json").write_text(json.dumps({"model": {"name": "pro"}}))
    assert cli_default_model("gemini", env={"HOME": str(home), "GEMINI_CLI_HOME": str(other)}) == "pro"


def test_codex_and_gemini_clamp_to_their_cli_default():
    codex = DEFAULT_MODEL_TIERS["codex"]
    choice = choose_model(codex[-1], codex, "default", codex[1])
    assert (choice.model, choice.clamped_from) == (codex[1], codex[-1])
    gemini = DEFAULT_MODEL_TIERS["gemini"]
    choice = choose_model("pro", gemini, "default", "gemini-2.5-flash")
    assert (choice.model, choice.clamped_from) == ("flash", "pro")
    assert choose_model("flash-lite", gemini, "default", "gemini-2.5-flash").clamped_from is None


def test_ceiling_for():
    assert ceiling_for("sonnet", "codex") == "sonnet"
    table = {"claude": "sonnet", "gemini": "flash"}
    assert ceiling_for(table, "gemini") == "flash"
    assert ceiling_for(table, "codex") == "default"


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
    assert agent.models["codex"] == DEFAULT_MODEL_TIERS["codex"], "a bad list keeps the default"
    assert agent.models["gemini"] == DEFAULT_MODEL_TIERS["gemini"]
    assert "ignoring [agents.models] codex" in caplog.text


def test_config_reads_a_ceiling_per_provider(tmp_path, caplog):
    (tmp_path / ".lazyagent.toml").write_text(
        '[agents]\nmodel_ceiling = { claude = "sonnet", gemini = "flash" }\n'
        '[agents.models]\ngemini = ["flash", "pro"]\n'
    )
    agent = load_config(tmp_path).agent
    assert agent.model_ceiling == {"claude": "sonnet", "gemini": "flash"}
    assert agent.models["gemini"] == ["flash", "pro"]
    (tmp_path / ".lazyagent.toml").write_text('[agents]\nmodel_ceiling = { claude = 3 }\n')
    assert load_config(tmp_path).agent.model_ceiling == "default"
    assert "ignoring [agents] model_ceiling" in caplog.text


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


def test_codex_and_gemini_get_the_model_flag(tmp_path):
    for name, model in (("codex", "gpt-6.2-sol"), ("gemini", "flash")):
        provider = get_agent_provider(name)
        ctx = _ctx(provider, tmp_path)
        assert "-m" not in _argv(provider.build_command(str(tmp_path), runtime_context=ctx))
        argv = _argv(provider.build_command(str(tmp_path), runtime_context=ctx, model=model))
        assert argv[argv.index("-m") + 1] == model, name
    # A Codex resume: the subcommand first, then the flag.
    codex = get_agent_provider("codex")
    argv = _argv(codex.build_command(
        str(tmp_path), runtime_context=_ctx(codex, tmp_path), model="gpt-6.2-sol",
        resume_conversation="conv-1",
    ))
    assert argv[:3] == ["codex", "resume", "conv-1"]
    assert argv[argv.index("-m") + 1] == "gpt-6.2-sol"
    gemini = get_agent_provider("gemini")
    argv = _argv(gemini.build_command(
        str(tmp_path), runtime_context=_ctx(gemini, tmp_path), model="pro",
        resume_conversation="conv-2", instruction="go",
    ))
    assert argv[1:3] == ["--resume", "conv-2"]
    assert argv[argv.index("-m") + 1] == "pro" and argv[-2:] == ["-i", "go"]


def test_codex_keeps_the_users_model_in_its_own_home(tmp_path):
    user = tmp_path / "user-codex"
    user.mkdir()
    (user / "config.toml").write_text(
        'model = "gpt-6.2-sol"\nmodel_reasoning_effort = "high"\napproval_policy = "never"\n'
    )
    codex = get_agent_provider("codex")
    ctx = codex.build_runtime_context(
        str(tmp_path), socket_path="/tmp/sock", env={"CODEX_HOME": str(user)}
    )
    own = ctx.env_overrides["CODEX_HOME"]
    assert own != str(user)
    from lazyagent.agent_models import tomllib

    config = tomllib.loads((tmp_path / own / "config.toml").read_text())
    assert config["model"] == "gpt-6.2-sol"
    assert config["model_reasoning_effort"] == "high"
    assert "approval_policy" not in config
    assert "lazyagent" in json.dumps(config["mcp_servers"])
    # The ceiling reads the same file.
    assert cli_default_model("codex", env={"CODEX_HOME": str(user)}) == "gpt-6.2-sol"
    # Nothing to carry: only the MCP server.
    bare = codex.build_runtime_context(
        str(tmp_path), socket_path="/tmp/sock", env={"HOME": str(tmp_path / "none")}
    )
    config = tomllib.loads((tmp_path / bare.env_overrides["CODEX_HOME"] / "config.toml").read_text())
    assert "model" not in config


def test_gemini_keeps_the_users_model_in_its_own_home(tmp_path):
    user = tmp_path / "user"
    (user / ".gemini").mkdir(parents=True)
    (user / ".gemini" / "settings.json").write_text(
        json.dumps({"model": {"name": "gemini-2.5-flash"}, "theme": "x"})
    )
    gemini = get_agent_provider("gemini")
    ctx = gemini.build_runtime_context(
        str(tmp_path), socket_path="/tmp/sock", env={"HOME": str(user)}
    )
    own = pathlib.Path(ctx.env_overrides["GEMINI_CLI_HOME"]) / ".gemini" / "settings.json"
    settings = json.loads(own.read_text())
    assert settings["model"] == {"name": "gemini-2.5-flash"}
    assert "theme" not in settings and "mcpServers" in settings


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
async def test_a_codex_spawn_is_clamped_to_its_config_model(engine, tmp_path, monkeypatch):  # noqa: F811
    _with_model_flag(engine)
    home = tmp_path / "codex-home"
    home.mkdir()
    (home / "config.toml").write_text('model = "gpt-6.2-sol"\n')
    monkeypatch.setenv("CODEX_HOME", str(home))
    codex = DEFAULT_MODEL_TIERS["codex"]
    choice = engine.model_choice("codex", codex[-1])
    assert (choice.model, choice.clamped_from) == ("gpt-6.2-sol", codex[-1])
    # A per-provider ceiling pins it; claude keeps its own.
    engine.config.agent.model_ceiling = {"codex": codex[0], "claude": "sonnet"}
    assert engine.model_choice("codex", codex[1]).model == codex[0]
    assert engine.model_choice("claude", "opus").model == "sonnet"
    with pytest.raises(ValueError, match="Unknown model 'opus'.*gpt-"):
        engine.model_choice("codex", "opus")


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


@pytestmark_asyncio
async def test_a_codex_restore_keeps_the_model(engine):  # noqa: F811
    _with_model_flag(engine)
    feat = engine.feat
    agent = await engine.spawn_agent(feat, provider_name="codex", model="gpt-6-luna")
    entry = engine.manifest.get(feat, agent.agent_id)
    assert (entry.provider, entry.model) == ("codex", "gpt-6-luna")
    engine.stop_agent(feat, agent.agent_id)
    entry.conversation_id = "conv-codex"
    engine.manifest.restorable[entry.id] = entry
    result = await engine.restore_agents(env=None)
    assert result["failed"] == []
    assert _model_flag(engine, feat, agent.agent_id) == "gpt-6-luna"
