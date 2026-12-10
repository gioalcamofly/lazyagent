"""The model a spawned agent runs on: an alias from the provider's ordered
tier list (``[agents.models]``), capped at a ceiling (``[agents]
model_ceiling``).

The engine never picks a model: the caller does, and this module only
checks it. A request above the ceiling is clamped down, never refused; an
unknown alias is refused with the valid ones.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# "default" (or no model): the CLI's own default; no flag is passed.
MODEL_DEFAULT = "default"

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    try:
        import tomli as tomllib  # type: ignore[no-redef]
    except ImportError:
        tomllib = None  # type: ignore[assignment]

# The tier lists, lowest first, when [agents.models] names none for a provider.
# Claude and Gemini: the CLIs' own aliases (each follows the newest model of
# its family). Codex has no aliases: full model ids, ordered from its models
# page's wording (most efficient first, "for demanding work" last); a newer
# one goes in [agents.models], not here.
DEFAULT_MODEL_TIERS: dict[str, list[str]] = {
    "claude": ["haiku", "sonnet", "opus"],
    "codex": [
        "gpt-6-luna", "gpt-6.1-terra", "gpt-6.1-sol", "gpt-6.2-sol", "gpt-6.2-astra",
    ],
    "gemini": ["flash-lite", "flash", "pro"],
}


@dataclass(frozen=True)
class ModelChoice:
    """What a spawn runs on. ``model`` None: the CLI's default (no flag).
    ``clamped_from``: the alias asked for, when it was above the ceiling.
    ``ceiling``: the ceiling's tier, None when it could not be resolved
    (then nothing is clamped and ``note`` says so)."""

    model: str | None
    clamped_from: str | None = None
    ceiling: str | None = None
    note: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"model": self.model or MODEL_DEFAULT}
        if self.clamped_from:
            out["clamped_from"] = self.clamped_from
        if self.ceiling:
            out["model_ceiling"] = self.ceiling
        if self.note:
            out["model_note"] = self.note
        return out


def claude_settings_path(env: Mapping[str, str] | None = None) -> Path:
    """The user's Claude Code settings file (``$CLAUDE_CONFIG_DIR`` or
    ``~/.claude``)."""
    source = os.environ if env is None else env
    base = source.get("CLAUDE_CONFIG_DIR")
    root = Path(base) if base else _home(source) / ".claude"
    return root / "settings.json"


def codex_config_path(env: Mapping[str, str] | None = None) -> Path:
    """The user's Codex config (``$CODEX_HOME/config.toml``, else
    ``~/.codex/config.toml``)."""
    source = os.environ if env is None else env
    base = source.get("CODEX_HOME")
    return (Path(base) if base else _home(source) / ".codex") / "config.toml"


def gemini_settings_path(env: Mapping[str, str] | None = None) -> Path:
    """The user's Gemini CLI settings (``$GEMINI_CLI_HOME/.gemini`` or
    ``~/.gemini``, ``settings.json``)."""
    source = os.environ if env is None else env
    base = source.get("GEMINI_CLI_HOME")
    return (Path(base) if base else _home(source)) / ".gemini" / "settings.json"


def _home(env: Mapping[str, str]) -> Path:
    return Path(env.get("HOME") or Path.home())


def _settings_model(path: Path) -> str | None:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    model = data.get("model") if isinstance(data, dict) else None
    return model if isinstance(model, str) and model.strip() else None


def gemini_settings_model(path: Path) -> str | None:
    """``model.name`` in a Gemini CLI settings file."""
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    model = data.get("model") if isinstance(data, dict) else None
    name = model.get("name") if isinstance(model, dict) else None
    return name.strip() if isinstance(name, str) and name.strip() else None


def codex_config_defaults(path: Path) -> dict[str, str]:
    """The top-level ``model`` and ``model_reasoning_effort`` of a Codex
    config. Empty when the file is missing or unreadable. Profiles
    (``--profile``, a file of their own) are not read: lazyagent passes
    none."""
    if tomllib is None:
        return {}
    try:
        data = tomllib.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return {
        key: value.strip()
        for key in CODEX_CARRIED_KEYS
        if isinstance(value := data.get(key), str) and value.strip()
    }


# What a spawned Codex keeps from the user's config: lazyagent points
# CODEX_HOME at a config of its own (agent_providers), so these are copied
# there for the CLI default to stay the user's.
CODEX_CARRIED_KEYS = ("model", "model_reasoning_effort")


def _flag_model(
    args: Sequence[str],
    flags: Sequence[str] = ("--model",),
    *,
    config_flag: bool = False,
) -> str | None:
    """The value of a model flag (``--model x``, ``--model=x``, ``-m x``) in
    an argument list; with ``config_flag`` (Codex) also ``-c model=x``."""
    for i, arg in enumerate(args):
        nxt = args[i + 1] if i + 1 < len(args) else None
        if arg in flags and nxt is not None:
            return nxt
        for flag in flags:
            if flag.startswith("--") and arg.startswith(flag + "="):
                return arg.split("=", 1)[1]
        if config_flag and arg in ("-c", "--config") and nxt is not None:
            key, _, value = nxt.partition("=")
            if key.strip() == "model" and value.strip():
                return value.strip().strip("'\"")
    return None


def cli_default_model(
    provider: str,
    *,
    args: Sequence[str] = (),
    env: Mapping[str, str] | None = None,
    settings_path: Path | None = None,
) -> str | None:
    """The model the provider's CLI starts on with no model flag of ours.
    None when nothing sets one (the CLI's built-in default, which changes
    with its releases, so it is not guessed here).

    - Claude Code: ``--model`` in ``args``, else ``ANTHROPIC_MODEL``, else
      ``model`` in its settings.
    - Codex: ``-m`` / ``--model`` / ``-c model=`` in ``args``, else
      ``model`` in ``$CODEX_HOME/config.toml``.
    - Gemini CLI: ``-m`` / ``--model`` in ``args``, else ``GEMINI_MODEL``,
      else ``model.name`` in its settings.

    ``settings_path`` overrides the provider's settings or config file."""
    source = os.environ if env is None else env
    if provider == "claude":
        flag = _flag_model(args)
        if flag:
            return flag
        value = source.get("ANTHROPIC_MODEL")
        if value and value.strip():
            return value.strip()
        return _settings_model(settings_path or claude_settings_path(source))
    if provider == "codex":
        flag = _flag_model(args, ("-m", "--model"), config_flag=True)
        if flag:
            return flag
        path = settings_path or codex_config_path(source)
        return codex_config_defaults(path).get("model")
    if provider == "gemini":
        flag = _flag_model(args, ("-m", "--model"))
        if flag:
            return flag
        value = source.get("GEMINI_MODEL")
        if value and value.strip():
            return value.strip()
        return gemini_settings_model(settings_path or gemini_settings_path(source))
    return None


def ceiling_for(setting: str | Mapping[str, str], provider: str) -> str:
    """The ``[agents] model_ceiling`` of one provider: the string for
    every provider, or its entry in a per-provider table ("default" when the
    table leaves it out)."""
    if isinstance(setting, str):
        return setting
    return setting.get(provider, MODEL_DEFAULT)


def tier_of(model: str | None, tiers: Sequence[str]) -> str | None:
    """The tier alias a model name stands for: the alias itself, or a full
    model id naming it (``claude-sonnet-4-5`` → sonnet, ``opus[1m]`` → opus,
    ``gemini-2.5-flash-lite`` → flash-lite, not flash). A tier matches when
    its words appear in a row in the name; one inside a longer match does
    not count. None when no tier, or more than one, matches."""
    if not model:
        return None
    name = model.strip().lower()
    lowered = {t.lower(): t for t in tiers}
    if name in lowered:
        return lowered[name]
    words = _words(name)
    matches = [t for t in tiers if _contains(words, _words(t.lower()))]
    longest = [
        t for t in matches
        if not any(
            u != t and _contains(_words(u.lower()), _words(t.lower())) for u in matches
        )
    ]
    return longest[0] if len(longest) == 1 else None


def _words(name: str) -> list[str]:
    return [w for w in re.split(r"[^a-z0-9]+", name) if w]


def _contains(words: list[str], part: list[str]) -> bool:
    n = len(part)
    return n > 0 and any(words[i:i + n] == part for i in range(len(words) - n + 1))


def choose_model(
    requested: str | None,
    tiers: Sequence[str],
    ceiling_setting: str,
    cli_default: str | None,
) -> ModelChoice:
    """The model a spawn runs on.

    ``requested``: an alias in ``tiers`` (lowest first), ``"default"`` or
    None (both: the CLI default, no flag). ``ceiling_setting``: ``"default"``
    (the CLI's default, ``cli_default``) or an alias that pins it. Unknown
    alias: ValueError listing the valid ones."""
    if requested is None or requested == MODEL_DEFAULT:
        return ModelChoice(None)
    if not tiers:
        raise ValueError("This provider has no model tiers ([agents.models])")
    if requested not in tiers:
        raise ValueError(
            f"Unknown model {requested!r}. Must be one of: "
            f"{', '.join([*tiers, MODEL_DEFAULT])}"
        )
    if ceiling_setting == MODEL_DEFAULT:
        ceiling = tier_of(cli_default, tiers)
        source = f"the CLI default ({cli_default})" if cli_default else "the CLI default (unset)"
    else:
        ceiling = ceiling_setting if ceiling_setting in tiers else None
        source = f"model_ceiling {ceiling_setting!r}"
    if ceiling is None:
        return ModelChoice(
            requested,
            note=f"ceiling not resolved to a tier ({source}): not clamped",
        )
    if tiers.index(requested) > tiers.index(ceiling):
        return ModelChoice(ceiling, clamped_from=requested, ceiling=ceiling)
    return ModelChoice(requested, ceiling=ceiling)
