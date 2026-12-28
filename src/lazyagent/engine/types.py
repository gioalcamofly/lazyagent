"""The plain values the engine hands its clients (standard library only).

They live apart from :mod:`lazyagent.engine.engine` so a client that talks
to a remote engine can build and use them without importing the engine.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

__all__ = [
    "AGENT_KIND",
    "ORCHESTRATOR_KIND",
    "REVIEWER_KIND",
    "SHELL_KIND",
    "AgentInfo",
    "ConfigView",
    "CreatedWorktree",
]

AGENT_KIND = "agent"
ORCHESTRATOR_KIND = "orchestrator"
SHELL_KIND = "shell"
# Reads a worker's draft PR in the worker's worktree (engine/owner_review.py).
REVIEWER_KIND = "reviewer"


@dataclass(frozen=True)
class AgentInfo:
    """Who an agent is; the ``agent.spawned`` payload."""

    worktree_path: str
    agent_id: str
    session_id: str
    label: str
    session_name: str
    kind: str
    # The mode it was spawned in (agent_providers.PERMISSION_MODES).
    permission_mode: str = "cli"
    # The model alias it was started with (None: the CLI's default), the
    # alias asked for when it was clamped to the ceiling, and a note when
    # the ceiling could not be resolved (agent_models.ModelChoice).
    model: str | None = None
    clamped_from: str | None = None
    model_note: str | None = None

    def to_dict(self) -> dict[str, str]:
        # The model fields only when set: absent is the CLI's default.
        return {
            k: v
            for k, v in asdict(self).items()
            if v is not None or k not in _OPTIONAL_MODEL_FIELDS
        }


_OPTIONAL_MODEL_FIELDS = frozenset({"model", "clamped_from", "model_note"})


@dataclass(frozen=True)
class ConfigView:
    """The read-only part of the config that clients need (modals)."""

    agent_provider: str
    default_branch: str
    has_custom_create: bool
    has_custom_remove: bool
    # [agents] permission_mode, "cli" when not configured: what a spawn
    # dialog preselects.
    permission_mode: str = "cli"


@dataclass(frozen=True)
class CreatedWorktree:
    """A new worktree. With ``job_id`` set a custom command created it, and
    ``path`` is predicted from the naming convention."""

    path: str
    branch: str
    job_id: str | None = None
