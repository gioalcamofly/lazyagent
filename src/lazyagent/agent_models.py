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
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# "default" (or no model): the CLI's own default; no flag is passed.
MODEL_DEFAULT = "default"

# The tier lists, lowest first, when [agents.models] names none for a provider.
DEFAULT_MODEL_TIERS: dict[str, list[str]] = {"claude": ["haiku", "sonnet", "opus"]}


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
    root = Path(base) if base else Path(source.get("HOME") or Path.home()) / ".claude"
    return root / "settings.json"


def _settings_model(path: Path) -> str | None:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    model = data.get("model") if isinstance(data, dict) else None
    return model if isinstance(model, str) and model.strip() else None


def _flag_model(args: Sequence[str]) -> str | None:
    """The value of ``--model`` (or ``--model=x``) in an argument list."""
    for i, arg in enumerate(args):
        if arg == "--model" and i + 1 < len(args):
            return args[i + 1]
        if arg.startswith("--model="):
            return arg.split("=", 1)[1]
    return None


def cli_default_model(
    provider: str,
    *,
    args: Sequence[str] = (),
    env: Mapping[str, str] | None = None,
    settings_path: Path | None = None,
) -> str | None:
    """The model the provider's CLI starts on with no ``--model`` of ours:
    for Claude Code, ``--model`` in ``args``, else ``ANTHROPIC_MODEL``, else
    the user's settings ``model``. None when nothing sets one (or for
    providers this does not know yet)."""
    if provider != "claude":
        return None
    flag = _flag_model(args)
    if flag:
        return flag
    source = os.environ if env is None else env
    value = source.get("ANTHROPIC_MODEL")
    if value and value.strip():
        return value.strip()
    return _settings_model(settings_path or claude_settings_path(env))


def tier_of(model: str | None, tiers: Sequence[str]) -> str | None:
    """The tier alias a model name stands for: the alias itself, or a full
    model id naming it (``claude-sonnet-4-5`` → sonnet, ``opus[1m]`` → opus).
    None when no tier matches."""
    if not model:
        return None
    name = model.strip().lower()
    if name in tiers:
        return name
    words = set(re.split(r"[^a-z0-9]+", name))
    matches = [t for t in tiers if t.lower() in words]
    return matches[-1] if len(matches) == 1 else None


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
