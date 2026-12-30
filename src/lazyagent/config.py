from __future__ import annotations

import logging
import os
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lazyagent.agent_models import DEFAULT_MODEL_TIERS
from lazyagent.agent_providers import (
    CROSS_SESSION_INBOUND_VALUES,
    DEFAULT_AGENT_PROVIDER,
    PERMISSION_MODES,
    normalize_provider_name,
)
from lazyagent.engine.notes import DEFAULT_SECTIONS as NOTES_SECTIONS
from lazyagent.engine.notes import MODES as NOTES_MODES

if sys.version_info >= (3, 11):
    import tomllib
else:
    try:
        import tomli as tomllib  # type: ignore[no-redef]
    except ImportError:
        tomllib = None  # type: ignore[assignment]

log = logging.getLogger(__name__)

CONFIG_FILENAME = ".lazyagent.toml"
# The user's own, under $XDG_CONFIG_HOME/lazyagent: only the keys that make
# sense for every repo ([agents] permission_mode, [inbox] hang_seconds);
# the repo's wins.
GLOBAL_CONFIG_FILENAME = "config.toml"


DEFAULT_BRANCH = "master"


@dataclass
class WorktreeConfig:
    """Custom worktree create/remove command templates."""

    create: str | None = None
    remove: str | None = None


@dataclass
class AgentConfig:
    """Configuration for agent process selection."""

    provider: str = DEFAULT_AGENT_PROVIDER
    # Claude's crossSessionInbound for spawned agents: "accept", "hold" or
    # "refuse". None leaves Claude Code's own setting alone.
    cross_session_inbound: str | None = None
    # [agents] worker_preamble: the fixed lines a worker is spawned with
    # (worker_prompt.py). None: the default text; "": none.
    worker_preamble: str | None = None
    # [agents] permission_mode (agent_providers.PERMISSION_MODES) agents are
    # spawned in when the spawn names none. None: not configured, the
    # spawning path's own default (cli; bypass for MCP's spawn_agent).
    permission_mode: str | None = None
    # [agents] model_ceiling: the highest tier spawn_agent's model may ask
    # for; "default" is the CLI's own default at spawn time (agent_models).
    # A table sets it per provider (a provider it leaves out: "default").
    model_ceiling: str | dict[str, str] = "default"
    # [agents.models]: per provider, its model aliases lowest tier first.
    models: dict[str, list[str]] = field(
        default_factory=lambda: {k: list(v) for k, v in DEFAULT_MODEL_TIERS.items()}
    )


@dataclass
class OrchestratorConfig:
    """Configuration for the orchestrator agent."""

    prompt_file: str | None = None
    agent_instruction_template: str | None = None
    # Caps on spawn_agent calls made with an agent token (the orchestrator's
    # included); 0 turns a cap off.
    max_spawns_per_day: int = 30
    max_concurrent_agents: int = 8
    # Pass to orchestrator: how long a claim lasts (seconds).
    claim_ttl_s: int = 7200
    # The done and review items of agents the orchestrator spawned are held
    # for it this long first (minutes; 0: off), then go to the user.
    hold_spawned_ttl_min: int = 60
    # First responder (engine/orchestrator.py): a routed item the
    # orchestrator neither answered nor escalated goes to the user after
    # this long; the user counts as present while a client reported input
    # this recently.
    escalate_after_min: int = 10
    away_after_min: int = 15
    # Caps on the orchestrator's own answers; past one, items go to the
    # user (To sit down with) for the rest of the day.
    max_decisions_per_item_day: int = 3
    max_decisions_day: int = 20
    # Only shorten the mandate (never-alone actions are fixed in code):
    # the actions allowed while the user is away (None: every one) and the
    # outward kinds the orchestrator may do as its instructions say.
    away_allow: list[str] | None = None
    allow_outward: list[str] = field(
        default_factory=lambda: ["tracker", "github_comment", "pr_create"]
    )


@dataclass
class StatusConfig:
    """The work-item projection (``lazyagent status``, proposal 0013)."""

    # A row with nothing but a branch older than this collapses into "stale".
    stale_days: int = 14
    # No agent and no change for this long: "stalled".
    stalled_hours: int = 24
    # The ticket key in a branch name (a regex; its first group, else the
    # whole match) that links a feeder's work item to its branch; None:
    # models.TICKET_PATTERN (ABC-123).
    ticket_pattern: str | None = None
    # Open work items per feeder source (work_items_upsert); 0: no cap.
    max_open_per_source: int = 50
    # GitHub Actions runs (engine/actions.py): one conditional REST call per
    # repo this often, in seconds; 0 turns CI tracking off.
    actions_poll_s: int = 60
    # The open PRs where someone asked you for a review (engine/
    # review_requests.py): one GraphQL search per PR poll; false: off.
    review_requests: bool = True


# Below this, actions_poll_s would spend the rate limit for nothing.
MIN_ACTIONS_POLL_S = 15


@dataclass
class InboxConfig:
    """The inbox (proposal 0013, I4)."""

    # "To sit down with" (deep items): the number shown against it; never
    # enforced by refusing briefs.
    deep_max: int = 5
    # Open decision briefs per agent; a third is refused (0: no limit).
    max_briefs_per_agent: int = 2
    # Opt-in auto-delegation of stalled items (engine/autodelegate.py): the
    # kinds it acts on, to whom (owner or orchestrator), and how many
    # delegations a day.
    auto_delegate: list[str] = field(default_factory=list)
    auto_delegate_target: str = "owner"
    auto_delegate_max_per_day: int = 10
    # Failing checks auto-delegation leaves alone (check, workflow or job
    # names; fnmatch globs): a red made only of these is not delegated.
    auto_delegate_skip_checks: list[str] = field(default_factory=list)
    # The permission mode of an agent auto-delegation spawns when the
    # worktree has none on record (else that agent's mode): bypass.
    auto_delegate_skip_permissions: bool = True
    # An agent working with no output this long (and no CPU used, where
    # /proc tells) "may hang" (at least HANG_SECONDS_MIN); the repo's, else
    # the global config.toml's. None: $LAZYAGENT_HANG_SECONDS, else 600.
    hang_seconds: int | None = None
    # Tell a branch's agent when the user approves its PR's head in Home or
    # with `lazyagent pr approve`, or takes that back
    # (engine/approval_delivery.py).
    approvals_to_agent: bool = True
    # Restore that agent first when it is not running, or start a new one
    # when there is none (within the [orchestrator] caps, once per approval).
    approvals_wake_agent: bool = True


HANG_SECONDS_MIN = 60

DEFAULT_REVIEWER_MODEL = "claude-sonnet-5-5"


@dataclass
class ReviewerConfig:
    """``[review.reviewer]``: the agent that reads a PR before its owner
    does (engine/owner_review.py)."""

    enabled: bool = False
    # What it is started with; none, and no reviewer starts. Placeholders:
    # {pr.number} {pr.url} {pr.head_sha} {pr.base} {item.branch}, and on a
    # delta review {review.since} and {review.previous} (else empty).
    instruction: str = ""
    # A model alias or a full model id, passed to the CLI as it is: this is
    # the owner's own choice, so [agents] model_ceiling does not clamp it.
    model: str = DEFAULT_REVIEWER_MODEL
    # Stopped without a verdict after this long.
    timeout_min: int = 30


@dataclass
class ReviewConfig:
    """``[review]``."""

    reviewer: ReviewerConfig = field(default_factory=ReviewerConfig)


@dataclass
class EngineConfig:
    """How the engine starts."""

    # Bring back, at engine start, the agents the previous engine ran when
    # it ended (the restart manifest); otherwise they are only offered.
    restore_on_start: bool = False


NOTES_MAX_BYTES_RANGE = (1024, 65536)


@dataclass
class NotesConfig:
    """Per-agent session notes (proposal 0011)."""

    enabled: bool = True
    # Who may write: manual, propose or free. Until propose mode lands (N6)
    # "propose" behaves as "manual".
    mode: str = "propose"
    max_bytes: int = 8192
    # How long an orphan (its agent ended without a stop) is kept.
    orphan_days: int = 7
    sections: list[str] = field(default_factory=lambda: list(NOTES_SECTIONS))


@dataclass
class HierarchyConfig:
    """``[hierarchy]`` (proposal 0015): main, project and part orchestrators.
    Off by default: no ``owner`` on the rows, ``orchestrator_list`` says it
    is off, nothing written."""

    enabled: bool = False
    max_projects: int = 6
    max_parts_per_project: int = 2
    # Where project folders live (MANDATE.md, BRIEF.md, ...); "" is the
    # engine's state dir (``<state>/projects``).
    projects_dir: str = ""
    # orchestrator_create starts one long-lived worker per project for small
    # changes.
    project_worker: bool = True
    # Escalation (phase H2b): a project's escalation climbs to main (false:
    # straight to the user); how long a project (part) orchestrator holds a
    # routed brief before it climbs one hop on its own (main's window stays
    # [orchestrator] escalate_after_min).
    escalate_via_main: bool = True
    escalate_after_min: dict[str, int] = field(
        default_factory=lambda: {"project": 10, "part": 5}
    )
    # [hierarchy.shares]: each project's share of the spawn caps (agent
    # tokens only, as the global caps; those still bind). A project's
    # orchestrator_create ``limits`` can only lower them.
    share_max_concurrent_agents: int = 6
    share_max_spawns_per_day: int = 15
    # [hierarchy.mandate.project] away_allow: shortens, for project
    # orchestrators, what [orchestrator] away_allow leaves (None: the same).
    project_away_allow: list[str] | None = None
    # [hierarchy.mandate.part] away_allow: shortens it again for part
    # orchestrators (phase H6). None: the part default, which drops
    # answer_reversible and answer_partly (a part answers quick briefs only).
    part_away_allow: list[str] | None = None
    # How a part runs (phase H6): "session" (its own lazyagent session) or
    # "subagent" (experimental: a Claude subagent of its project's session).
    part_mode: str = "session"


@dataclass
class Config:
    """Application configuration loaded from .lazyagent.toml."""

    worktree: WorktreeConfig = field(default_factory=WorktreeConfig)
    agent: AgentConfig = field(default_factory=AgentConfig)
    orchestrator: OrchestratorConfig = field(default_factory=OrchestratorConfig)
    engine: EngineConfig = field(default_factory=EngineConfig)
    notes: NotesConfig = field(default_factory=NotesConfig)
    status: StatusConfig = field(default_factory=StatusConfig)
    inbox: InboxConfig = field(default_factory=InboxConfig)
    hierarchy: HierarchyConfig = field(default_factory=HierarchyConfig)
    review: ReviewConfig = field(default_factory=ReviewConfig)
    default_branch: str = DEFAULT_BRANCH

    @property
    def has_custom_create(self) -> bool:
        return self.worktree.create is not None

    @property
    def has_custom_remove(self) -> bool:
        return self.worktree.remove is not None


def global_config_path() -> Path:
    """``$XDG_CONFIG_HOME/lazyagent/config.toml``."""
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "lazyagent" / GLOBAL_CONFIG_FILENAME


def _permission_mode(data: object, where: object) -> str | None:
    """``[agents] permission_mode`` of a parsed file; a bad value is
    ignored with a warning (None)."""
    agents = data.get("agents") if isinstance(data, dict) else None
    if not isinstance(agents, dict) or "permission_mode" not in agents:
        return None
    mode = agents["permission_mode"]
    if mode in PERMISSION_MODES:
        return mode
    log.warning(
        "%s: ignoring [agents] permission_mode %r (one of: %s)",
        where,
        mode,
        ", ".join(PERMISSION_MODES),
    )
    return None


def _valid_hang_seconds(value: object) -> bool:
    return type(value) is int and value >= HANG_SECONDS_MIN


def _global_hang_seconds(data: object, where: object) -> int | None:
    """The global file's ``[inbox] hang_seconds``; a bad value is ignored
    with a warning (None)."""
    inbox = data.get("inbox") if isinstance(data, dict) else None
    if not isinstance(inbox, dict) or "hang_seconds" not in inbox:
        return None
    value = inbox["hang_seconds"]
    if _valid_hang_seconds(value):
        return value
    log.warning(
        "%s: ignoring [inbox] hang_seconds %r (a whole number of seconds, at least %d)",
        where,
        value,
        HANG_SECONDS_MIN,
    )
    return None


def _apply_global(config: Config) -> Config:
    """The global config.toml's keys where the repo's file sets none."""
    path = global_config_path()
    data = _read_toml(path)
    if config.agent.permission_mode is None:
        config.agent.permission_mode = _permission_mode(data, path)
    if config.inbox.hang_seconds is None:
        config.inbox.hang_seconds = _global_hang_seconds(data, path)
    return config


def load_config(repo_root: str | Path) -> Config:
    """Load configuration from .lazyagent.toml in repo root, over the
    user's global config.toml (its ``[agents] permission_mode`` and
    ``[inbox] hang_seconds``).

    Returns default Config if file is missing or tomllib is unavailable.
    """
    config_path = Path(repo_root) / CONFIG_FILENAME
    if not config_path.exists() or tomllib is None:
        return _apply_global(Config())

    with open(config_path, "rb") as f:
        data = tomllib.load(f)

    wt_data = data.get("worktree", {})
    worktree_config = WorktreeConfig(
        create=wt_data.get("create"),
        remove=wt_data.get("remove"),
    )
    agent_data = data.get("agent", {})
    provider = normalize_provider_name(agent_data.get("provider"))
    cross_session_inbound = agent_data.get("cross_session_inbound")
    if cross_session_inbound not in CROSS_SESSION_INBOUND_VALUES:
        cross_session_inbound = None
    # [agents] as the plan names it; [agent] (this file's older table) too.
    agents_data = data.get("agents", {})
    worker_preamble = None
    for table in (agents_data, agent_data):
        if isinstance(table, dict) and isinstance(table.get("worker_preamble"), str):
            worker_preamble = table["worker_preamble"]
            break
    orch_data = data.get("orchestrator", {})
    orchestrator_config = OrchestratorConfig(
        prompt_file=orch_data.get("prompt_file"),
        agent_instruction_template=orch_data.get("agent_instruction_template"),
    )
    for name in ("max_spawns_per_day", "max_concurrent_agents"):
        value = orch_data.get(name)
        if type(value) is int and value >= 0:
            setattr(orchestrator_config, name, value)
    claim_ttl_s = orch_data.get("claim_ttl_s")
    if type(claim_ttl_s) is int and 60 <= claim_ttl_s <= 86400:
        orchestrator_config.claim_ttl_s = claim_ttl_s
    _first_responder_config(orchestrator_config, orch_data)
    engine_data = data.get("engine", {})
    engine_config = EngineConfig(
        restore_on_start=engine_data.get("restore_on_start") is True
    )
    default_branch = data.get("default_branch", DEFAULT_BRANCH)
    return _apply_global(Config(
        worktree=worktree_config,
        agent=AgentConfig(
            provider=provider,
            cross_session_inbound=cross_session_inbound,
            worker_preamble=worker_preamble,
            permission_mode=_permission_mode(data, config_path),
            **_model_config(agents_data, config_path),
        ),
        orchestrator=orchestrator_config,
        engine=engine_config,
        notes=_notes_config(data.get("notes", {})),
        status=_status_config(data.get("status", {})),
        inbox=_inbox_config(data.get("inbox", {})),
        hierarchy=_hierarchy_config(data.get("hierarchy", {})),
        review=_review_config(data.get("review", {})),
        default_branch=default_branch,
    ))


def _review_config(data: object) -> ReviewConfig:
    """``[review.reviewer]``; a missing or invalid value keeps its default."""
    config = ReviewConfig()
    table = data.get("reviewer") if isinstance(data, dict) else None
    if not isinstance(table, dict):
        return config
    reviewer = config.reviewer
    reviewer.enabled = table.get("enabled") is True
    for name in ("instruction", "model"):
        value = table.get(name)
        if isinstance(value, str) and value.strip():
            setattr(reviewer, name, value.strip())
    timeout = table.get("timeout_min")
    if type(timeout) is int and timeout > 0:
        reviewer.timeout_min = timeout
    return config


def _hierarchy_config(data: object) -> HierarchyConfig:
    """``[hierarchy]``; a missing or invalid value keeps its default."""
    config = HierarchyConfig()
    if not isinstance(data, dict):
        return config
    if isinstance(data.get("enabled"), bool):
        config.enabled = data["enabled"]
    for name in ("max_projects", "max_parts_per_project"):
        value = data.get(name)
        if type(value) is int and value >= 0:
            setattr(config, name, value)
    if isinstance(data.get("projects_dir"), str):
        config.projects_dir = data["projects_dir"].strip()
    if isinstance(data.get("project_worker"), bool):
        config.project_worker = data["project_worker"]
    if isinstance(data.get("escalate_via_main"), bool):
        config.escalate_via_main = data["escalate_via_main"]
    if data.get("part_mode") in ("session", "subagent"):
        config.part_mode = data["part_mode"]
    windows = data.get("escalate_after_min")
    if isinstance(windows, dict):
        for level in ("project", "part"):
            value = windows.get(level)
            if type(value) is int and value > 0:
                config.escalate_after_min[level] = value
    shares = data.get("shares")
    if isinstance(shares, dict):
        for name in ("max_concurrent_agents", "max_spawns_per_day"):
            value = shares.get(name)
            if type(value) is int and value >= 0:
                setattr(config, f"share_{name}", value)
    mandate = data.get("mandate")
    from lazyagent.engine.orchestrator import AWAY_ACTIONS

    for level in ("project", "part"):
        section = mandate.get(level) if isinstance(mandate, dict) else None
        allow = section.get("away_allow") if isinstance(section, dict) else None
        if isinstance(allow, list):
            setattr(config, f"{level}_away_allow", [a for a in allow if a in AWAY_ACTIONS])
    return config


def _model_config(agents: object, where: object) -> dict[str, Any]:
    """``[agents] model_ceiling`` and ``[agents.models]``; a bad value is
    logged and the default kept."""
    out: dict[str, Any] = {}
    if not isinstance(agents, dict):
        return out
    ceiling = agents.get("model_ceiling")
    if isinstance(ceiling, str) and ceiling.strip():
        out["model_ceiling"] = ceiling.strip()
    elif isinstance(ceiling, dict) and all(
        isinstance(v, str) and v.strip() for v in ceiling.values()
    ):
        out["model_ceiling"] = {k: v.strip() for k, v in ceiling.items()}
    elif ceiling is not None:
        log.warning("%s: ignoring [agents] model_ceiling %r", where, ceiling)
    models = agents.get("models")
    if isinstance(models, dict):
        tiers = {k: list(v) for k, v in DEFAULT_MODEL_TIERS.items()}
        for provider, aliases in models.items():
            if (
                isinstance(aliases, list)
                and aliases
                and all(isinstance(a, str) and a for a in aliases)
                and len(set(aliases)) == len(aliases)
            ):
                tiers[provider] = list(aliases)
            else:
                log.warning(
                    "%s: ignoring [agents.models] %s %r (a list of distinct aliases)",
                    where, provider, aliases,
                )
        out["models"] = tiers
    elif models is not None:
        log.warning("%s: ignoring [agents.models] %r", where, models)
    return out


def _first_responder_config(config: OrchestratorConfig, data: object) -> None:
    """``[orchestrator]``'s first-responder keys; a missing or invalid value
    keeps its default. The lists can only name known actions / kinds
    (engine/orchestrator.py): unknown names are dropped."""
    from lazyagent.engine.orchestrator import AWAY_ACTIONS, OUTWARD_KINDS

    if not isinstance(data, dict):
        return
    for name in ("escalate_after_min", "away_after_min"):
        value = data.get(name)
        if type(value) is int and value > 0:
            setattr(config, name, value)
    for name in ("max_decisions_per_item_day", "max_decisions_day", "hold_spawned_ttl_min"):
        value = data.get(name)
        if type(value) is int and value >= 0:
            setattr(config, name, value)
    away_allow = data.get("away_allow")
    if isinstance(away_allow, list):
        config.away_allow = [a for a in away_allow if a in AWAY_ACTIONS]
    allow_outward = data.get("allow_outward")
    if isinstance(allow_outward, list):
        config.allow_outward = [k for k in allow_outward if k in OUTWARD_KINDS]


def _inbox_config(data: object) -> InboxConfig:
    """``[inbox]``; a missing or invalid value keeps its default."""
    config = InboxConfig()
    if not isinstance(data, dict):
        return config
    deep_max = data.get("deep_max")
    if type(deep_max) is int and deep_max > 0:
        config.deep_max = deep_max
    briefs = data.get("max_briefs_per_agent")
    if type(briefs) is int and briefs >= 0:
        config.max_briefs_per_agent = briefs
    from lazyagent.engine.autodelegate import TARGETS, is_kind

    auto = data.get("auto_delegate")
    if isinstance(auto, list):
        config.auto_delegate = [k for k in auto if is_kind(k)]
    target = data.get("auto_delegate_target")
    if target in TARGETS:
        config.auto_delegate_target = target
    per_day = data.get("auto_delegate_max_per_day")
    if type(per_day) is int and per_day >= 0:
        config.auto_delegate_max_per_day = per_day
    bypass = data.get("auto_delegate_skip_permissions")
    if isinstance(bypass, bool):
        config.auto_delegate_skip_permissions = bypass
    hang = data.get("hang_seconds")
    if _valid_hang_seconds(hang):
        config.hang_seconds = hang
    if isinstance(data.get("approvals_to_agent"), bool):
        config.approvals_to_agent = data["approvals_to_agent"]
    if isinstance(data.get("approvals_wake_agent"), bool):
        config.approvals_wake_agent = data["approvals_wake_agent"]
    skip = data.get("auto_delegate_skip_checks")
    if isinstance(skip, list):
        config.auto_delegate_skip_checks = [
            p.strip() for p in skip if isinstance(p, str) and p.strip()
        ]
    return config


def _status_config(data: object) -> StatusConfig:
    """``[status]``; a missing or invalid value keeps its default."""
    config = StatusConfig()
    if not isinstance(data, dict):
        return config
    for name in ("stale_days", "stalled_hours"):
        value = data.get(name)
        if type(value) is int and value > 0:
            setattr(config, name, value)
    value = data.get("max_open_per_source")
    if type(value) is int and value >= 0:
        config.max_open_per_source = value
    value = data.get("actions_poll_s")
    if type(value) is int and (value == 0 or value >= MIN_ACTIONS_POLL_S):
        config.actions_poll_s = value
    if isinstance(data.get("review_requests"), bool):
        config.review_requests = data["review_requests"]
    pattern = data.get("ticket_pattern")
    if isinstance(pattern, str) and pattern:
        try:
            re.compile(pattern)
            config.ticket_pattern = pattern
        except re.error:
            log.warning("[status] ticket_pattern is not a valid regex: %r", pattern)
    return config


def _notes_config(data: object) -> NotesConfig:
    """``[notes]``; a missing or invalid value keeps its default."""
    config = NotesConfig()
    if not isinstance(data, dict):
        return config
    if isinstance(data.get("enabled"), bool):
        config.enabled = data["enabled"]
    if data.get("mode") in NOTES_MODES:
        config.mode = data["mode"]
    low, high = NOTES_MAX_BYTES_RANGE
    max_bytes = data.get("max_bytes")
    if type(max_bytes) is int and low <= max_bytes <= high:
        config.max_bytes = max_bytes
    orphan_days = data.get("orphan_days")
    if type(orphan_days) is int and orphan_days >= 0:
        config.orphan_days = orphan_days
    sections = data.get("sections")
    if (
        isinstance(sections, list)
        and sections
        and all(isinstance(s, str) and s.strip() and "\n" not in s for s in sections)
    ):
        config.sections = [s.strip() for s in sections]
    return config


def format_command(
    template: str,
    *,
    branch: str = "",
    name: str = "",
    base: str = "",
    path: str = "",
    repo: str = "",
    force: str = "",
    extra: str = "",
) -> str:
    """Expand placeholders and ~ in a command template.

    Placeholders: {branch}, {name}, {base}, {path}, {repo}, {force}, {extra}

    **Security note:** the result is sent verbatim to a shell (``bash -c``
    or pasted into a terminal). Substituted values are NOT shell-quoted —
    template authors are responsible for placement. In particular:

    - Do NOT embed placeholders inside double quotes; a value containing
      ``"`` or ``$`` will break the surrounding quoting and can execute
      arbitrary shell. Single-quote (``'{branch}'``) or use ``{branch}``
      bare and rely on the value not containing whitespace.
    - When values can come from an LLM (via the MCP ``extra`` param or
      a branch name that passed through the orchestrator), prefer
      template designs that don't depend on quoting at all (e.g. pass
      values via env vars: ``BRANCH={branch} ./create-worktree.sh``).

    This is intentional: locking values would break templates that already
    rely on shell expansion (``{path}`` interpolating ``~``, ``{extra}``
    expanding to multiple flags, etc.).
    """
    expanded = os.path.expanduser(template)
    return expanded.format(
        branch=branch,
        name=name,
        base=base,
        path=path,
        repo=repo,
        force=force,
        extra=extra,
    ).strip()


_TABLE = __import__("re").compile(r"^\s*\[\[?\s*([^\]]+?)\s*\]\]?\s*(#.*)?$")


def _toml_value(value: object) -> str:
    import json

    if isinstance(value, list):
        return "[" + ", ".join(json.dumps(v) for v in value) + "]"
    return json.dumps(value)


def _trailing_comment(rest: str) -> str:
    """The comment after a one-line value (``rest``: what follows ``=``),
    as ``"  # ..."``; "" when there is none. A ``#`` inside a string is
    not one: the value before a comment must parse on its own."""
    for i, ch in enumerate(rest):
        if ch != "#":
            continue
        if tomllib is None:
            if not rest[:i].strip().startswith(("\"", "'", "[")):
                return "  #" + rest[i + 1 :]
            return ""
        try:
            tomllib.loads("x =" + rest[:i])
        except ValueError:
            continue
        return "  #" + rest[i + 1 :]
    return ""


def set_table_keys(text: str, table: str, values: dict[str, object]) -> str:
    """``text`` (a TOML file) with ``values`` set in ``[table]``: each key's
    line is replaced in place (a multi-line array too), a missing key goes
    after the table's last key, a missing table at the end. Every other
    line, comments included, stays as it was. Raises ValueError when the
    table is defined some other way (dotted keys, an inline table)."""
    lines = text.splitlines()
    start = next(
        (i for i, line in enumerate(lines)
         if (m := _TABLE.match(line)) and m.group(1) == table and not line.lstrip().startswith("[[")),
        None,
    )
    if start is None:
        if tomllib is not None and table in tomllib.loads(text):
            raise ValueError(
                f"[{table}] is not a plain table in {CONFIG_FILENAME}: edit it by hand"
            )
        block = ["", f"[{table}]"] if text.strip() else [f"[{table}]"]
        block += [f"{k} = {_toml_value(v)}" for k, v in values.items()]
        return "\n".join(lines + block) + "\n"
    end = next((i for i in range(start + 1, len(lines)) if _TABLE.match(lines[i])), len(lines))
    pending = dict(values)
    i = start + 1
    last_key = start
    while i < end:
        stripped = lines[i].strip()
        name = stripped.split("=", 1)[0].strip() if "=" in stripped else None
        if name and not stripped.startswith("#"):
            span = 1
            rest = stripped.split("=", 1)[1]
            if rest.strip().startswith("[") and rest.count("[") > rest.count("]"):
                depth = rest.count("[") - rest.count("]")
                while depth > 0 and i + span < end:
                    depth += lines[i + span].count("[") - lines[i + span].count("]")
                    span += 1
            if name in pending:
                comment = _trailing_comment(rest) if span == 1 else ""
                lines[i : i + span] = [f"{name} = {_toml_value(pending.pop(name))}{comment}"]
                end -= span - 1
                span = 1
            last_key = i + span - 1
            i += span
            continue
        i += 1
    if pending:
        lines[last_key + 1 : last_key + 1] = [f"{k} = {_toml_value(v)}" for k, v in pending.items()]
    return "\n".join(lines) + "\n"


def write_inbox_config(
    repo_root: str | Path, auto_delegate: list[str], auto_delegate_target: str,
    skip_checks: list[str] | None = None,
) -> None:
    """Write ``[inbox] auto_delegate`` / ``auto_delegate_target`` (and
    ``auto_delegate_skip_checks`` when given) in the repo's
    ``.lazyagent.toml`` (created when missing), keeping the rest of the
    file. The result is parsed back before it replaces the file."""
    from lazyagent.engine.notes import _atomic_write

    path = Path(repo_root) / CONFIG_FILENAME
    text = path.read_text() if path.exists() else ""
    keys: dict[str, object] = {
        "auto_delegate": list(auto_delegate), "auto_delegate_target": auto_delegate_target,
    }
    if skip_checks is not None:
        keys["auto_delegate_skip_checks"] = list(skip_checks)
    new = set_table_keys(text, "inbox", keys)
    if tomllib is not None:
        data = tomllib.loads(new)
        inbox = data.get("inbox", {})
        if any(inbox.get(k) != v for k, v in keys.items()):
            raise ValueError(f"could not write [inbox] in {CONFIG_FILENAME} safely")
    _atomic_write(path, new.encode())


def unset_table_key(text: str, table: str, key: str) -> str:
    """``text`` without ``key`` in ``[table]`` (its lines, a multi-line array
    too); every other line stays. Unchanged when either is missing."""
    lines = text.splitlines()
    start = next(
        (i for i, line in enumerate(lines)
         if (m := _TABLE.match(line)) and m.group(1) == table and not line.lstrip().startswith("[[")),
        None,
    )
    if start is None:
        return text
    end = next((i for i in range(start + 1, len(lines)) if _TABLE.match(lines[i])), len(lines))
    for i in range(start + 1, end):
        stripped = lines[i].strip()
        if stripped.startswith("#") or "=" not in stripped or stripped.split("=", 1)[0].strip() != key:
            continue
        rest = stripped.split("=", 1)[1]
        span = 1
        depth = rest.count("[") - rest.count("]") if rest.strip().startswith("[") else 0
        while depth > 0 and i + span < end:
            depth += lines[i + span].count("[") - lines[i + span].count("]")
            span += 1
        del lines[i : i + span]
        return "\n".join(lines) + "\n"
    return text


@dataclass(frozen=True)
class SettingSpec:
    """A setting of the Settings page: ``[table] name``, either one of
    ``choices`` or (no choices) a whole number of at least ``minimum``;
    ``default`` gives its value when no file sets it."""

    table: str
    name: str
    default: Callable[[], object]
    choices: tuple[str, ...] = ()
    minimum: int | None = None

    @property
    def type(self) -> str:
        return "choice" if self.choices else "int"

    def valid(self, value: object) -> bool:
        if self.choices:
            return value in self.choices
        return type(value) is int and (self.minimum is None or value >= self.minimum)

    def expected(self) -> str:
        if self.choices:
            return f"one of: {', '.join(self.choices)}"
        return f"a whole number, at least {self.minimum}"


def _hang_seconds_default() -> int:
    from lazyagent.engine.session import env_hang_seconds

    return int(env_hang_seconds())


# The settings the desktop's Settings page edits (settings_get /
# settings_set), by key. The repo's .lazyagent.toml wins over the global
# config.toml.
SETTINGS: dict[str, SettingSpec] = {
    "agents.permission_mode": SettingSpec(
        "agents", "permission_mode", lambda: PERMISSION_MODES[0], choices=PERMISSION_MODES
    ),
    "inbox.hang_seconds": SettingSpec(
        "inbox", "hang_seconds", _hang_seconds_default, minimum=HANG_SECONDS_MIN
    ),
}
SETTING_SCOPES = ("global", "repo")


def setting_path(repo_root: str | Path, scope: str) -> Path:
    """The file a scope's settings live in."""
    return global_config_path() if scope == "global" else Path(repo_root) / CONFIG_FILENAME


def _read_toml(path: Path) -> dict:
    if tomllib is None or not path.is_file():
        return {}
    try:
        with open(path, "rb") as f:
            return tomllib.load(f)
    except (OSError, ValueError) as e:
        log.warning("ignoring %s: %s", path, e)
        return {}


def read_setting(repo_root: str | Path, key: str) -> dict[str, object]:
    """A setting as each scope has it (None: not set there, or an invalid
    value), and the one in force with its source (repo, global or
    default)."""
    spec = SETTINGS[key]
    found: dict[str, object] = {}
    for scope in SETTING_SCOPES:
        data = _read_toml(setting_path(repo_root, scope)).get(spec.table)
        value = data.get(spec.name) if isinstance(data, dict) else None
        found[scope] = value if spec.valid(value) else None
    source = next((s for s in ("repo", "global") if found[s] is not None), "default")
    default = spec.default()
    setting: dict[str, object] = {
        "key": key,
        "type": spec.type,
        "value": found[source] if source != "default" else default,
        "source": source,
        "global": found["global"],
        "repo": found["repo"],
        "default": default,
        "choices": list(spec.choices),
    }
    if spec.minimum is not None:
        setting["min"] = spec.minimum
    return setting


def write_setting(repo_root: str | Path, key: str, value: object, scope: str) -> None:
    """Set ``key`` in the scope's file (created, with its folder, when
    missing), or remove it there when ``value`` is None, keeping every
    other line, comments included. The result is parsed back before it
    replaces the file."""
    from lazyagent.engine.notes import _atomic_write

    if not isinstance(key, str) or key not in SETTINGS:
        raise ValueError(f"Unknown setting {key!r}. One of: {', '.join(SETTINGS)}")
    if scope not in SETTING_SCOPES:
        raise ValueError(f"scope must be one of {', '.join(SETTING_SCOPES)}")
    spec = SETTINGS[key]
    table, name = spec.table, spec.name
    if value is not None and not spec.valid(value):
        raise ValueError(f"Invalid {key}: {value!r}. Must be {spec.expected()}")
    path = setting_path(repo_root, scope)
    text = path.read_text() if path.exists() else ""
    if value is None:
        new = unset_table_key(text, table, name)
        if new == text:
            return
    else:
        new = set_table_keys(text, table, {name: value})
    if tomllib is not None:
        data = tomllib.loads(new).get(table, {})
        if (data.get(name) if isinstance(data, dict) else None) != value:
            raise ValueError(f"could not write [{table}] {name} in {path} safely")
    path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(path, new.encode())
