"""The request methods every engine server exposes, independent of the wire.

:class:`EngineMethods` implements the ten methods the legacy NDJSON IPC
server has always answered (``list_worktrees`` … ``list_events``) on top of
the :class:`~lazyagent.engine.engine.Engine`'s public API. Both servers call
it: :mod:`lazyagent.ipc` (legacy envelope) and :mod:`lazyagent.engine.server`
(protocol v1), so the two cannot drift apart.

A method returns its result or raises; :func:`classify` maps the exception
to the error code both protocols share.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from lazyagent import diagnostics as diag
from lazyagent.agent_events import STATUS_GROUPS, make_filter, resolve_statuses
from lazyagent.agent_providers import (
    PERMISSION_BYPASS,
    ResumeMode,
    check_permission_mode,
)
from lazyagent.engine import actions, approvals, artifact_pages
from lazyagent.engine import hierarchy as hierarchy_mod
from lazyagent.engine import overlay as overlay_mod
from lazyagent.engine.claims import HOLDER, NOTHING_TO_RELEASE, slot_holder
from lazyagent.engine.events import ENGINE_RESTORED, REVIEW_REPLIED
from lazyagent.engine.notes import MODES as NOTES_MODES
from lazyagent.engine.notes import Notes, NotesConflict, NotesStore
from lazyagent.engine.owner_review import REVIEWER_METHODS
from lazyagent.engine.registry import ORCHESTRATOR_KEY
from lazyagent.engine.reviews import check_comment_id
from lazyagent.engine.rule_runs import ENDS
from lazyagent.engine.status import clip_words
from lazyagent.engine.types import AGENT_KIND, ORCHESTRATOR_KIND, REVIEWER_KIND
from lazyagent.models import AgentStatus
from lazyagent.worktree_manager import WorktreeManagerError

if TYPE_CHECKING:
    from lazyagent.engine.engine import Engine

log = logging.getLogger(__name__)

Handler = Callable[[dict], Awaitable[Any]]

# notes.updated ``by``: who wrote. Also the caller roles (Caller.role).
USER_BY = "user"
AGENT_BY = "agent"
ORCHESTRATOR_BY = "orchestrator"

_DAY = 86400.0
# question_answer: the user's answer, one paragraph.
QUESTION_TEXT_CHARS = 2000

# How long a spawn may take before the caller is told it timed out.
_OP_TIMEOUT = 30.0


def _env_seconds(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value >= 0 else default


# How long send_agent_input waits for the agent to start working on the text
# before reporting the delivery as unconfirmed.
_INPUT_CONFIRM_TIMEOUT = _env_seconds("LAZYAGENT_INPUT_CONFIRM_TIMEOUT", 5.0)

# An agent sitting on one of these is showing a dialog: input sent to it
# answers the dialog rather than starting a new turn.
_BLOCKED_STATUSES = STATUS_GROUPS["blocked"]


def classify(error: Exception) -> tuple[str, str, Any]:
    """``(code, message, data)`` for an exception a method raised; ``data``
    is None unless the error carries detail (v1 sends it as ``error.data``,
    the legacy socket only the code and message)."""
    if isinstance(error, NotesConflict):
        return "CONFLICT", str(error), {"rev": error.rev, "text": error.text}
    if isinstance(error, WorktreeManagerError):
        return "WORKTREE_ERROR", str(error), None
    if isinstance(error, ValueError):
        return "VALIDATION_ERROR", str(error), None
    # Distinct from the builtin before Python 3.11.
    if isinstance(error, (TimeoutError, asyncio.TimeoutError)):
        return "TIMEOUT", "Operation timed out", None
    return "INTERNAL_ERROR", str(error), None


def check_env(env: Any) -> dict[str, str] | None:
    """A client's ``env`` param, checked: ``None`` or a str → str map."""
    if env is not None and not (
        isinstance(env, dict)
        and all(isinstance(k, str) and isinstance(v, str) for k, v in env.items())
    ):
        raise ValueError("env must be an object of string values")
    return env


def _decision_id(params: dict) -> str:
    decision_id = params.get("id")
    if not isinstance(decision_id, str) or not decision_id:
        raise ValueError("id is required: a decision id (e.g. d3)")
    return decision_id


def _item_id(params: dict) -> str:
    item_id = params.get("id")
    if not isinstance(item_id, str) or not item_id:
        raise ValueError("id must be an actionable's id")
    return item_id


class SpawnCapRefused(ValueError):
    """A spawn refused by ``max_spawns_per_day`` or ``max_concurrent_agents``:
    a full cap, not a failure of what asked for it (auto-delegation waits for
    a free slot, engine/autodelegate.py)."""


def running_agents(engine: Engine) -> int:
    """The agents ``[orchestrator] max_concurrent_agents`` counts: those
    running in worktrees, reviewers included. An orchestrator's session (main's, a project's or
    a part's: proposal 0015) is never one, wherever its key."""
    return sum(
        1 for wt in engine.worktrees for info in engine.list_agents(wt.path)
        if info.kind in (AGENT_KIND, REVIEWER_KIND)
    )


class SpawnCaps:
    """``[orchestrator] max_spawns_per_day`` / ``max_concurrent_agents``,
    applied to the spawns asked for with an agent token. One per engine:
    every server's methods share it. With ``[hierarchy] enabled``, a spawn
    into a project's item also takes from that project's share
    (``[hierarchy.shares]``, lowered by the project's ``limits``).

    ``daily=False`` (a reviewer, engine/owner_review.py) leaves out the two
    limits a day, the global one and the share's: they neither refuse the
    spawn nor count it. The limits on running agents apply to every spawn."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self.clock = clock
        self._spawns: list[float] = []
        # Spawns checked but not started yet: they count as running.
        self._pending = 0
        # Per project: its spawns' times and its pending ones.
        self._project_spawns: dict[str, list[float]] = {}
        self._project_pending: dict[str, int] = {}
        # Each spawn not started yet, by its time, and its project.
        self._reserved: dict[float, str | None] = {}

    def reserve(self, engine: Engine, project: str | None = None, *,
                daily: bool = True) -> float:
        """Take one spawn from the caps (and from ``project``'s share), or
        raise :class:`SpawnCapRefused` (a ``ValueError``: a
        VALIDATION_ERROR) saying which one is full. Give it back with
        :meth:`release` when the spawn fails, :meth:`done` when it starts."""
        full = self.full(engine, project, daily=daily)
        if full is not None:
            raise SpawnCapRefused(full)
        # Unique, so that release() never gives back another spawn's.
        at = self.clock()
        while at in self._reserved or at in self._spawns:
            at += 1e-6
        self._reserved[at] = project
        self._pending += 1
        if daily:
            self._spawns.append(at)
        if project is not None:
            if daily:
                self._project_spawns.setdefault(project, []).append(at)
            self._project_pending[project] = self._project_pending.get(project, 0) + 1
        return at

    def full(self, engine: Engine, project: str | None = None, *,
             daily: bool = True) -> str | None:
        """Why a spawn would be refused now (which cap is full), or None;
        takes nothing."""
        config = engine.config.orchestrator
        now = self.clock()
        self._spawns = [t for t in self._spawns if now - t < _DAY]
        cap = config.max_spawns_per_day
        if daily and cap and len(self._spawns) >= cap:
            return (
                f"spawn refused: agents spawned {len(self._spawns)} agents in "
                f"the last 24 h (max_spawns_per_day = {cap} in [orchestrator] "
                "of .lazyagent.toml). Ask the user to spawn it."
            )
        cap = config.max_concurrent_agents
        running = self._pending + running_agents(engine)
        if cap and running >= cap:
            return (
                f"spawn refused: {running} agents are running "
                f"(max_concurrent_agents = {cap} in [orchestrator] of "
                ".lazyagent.toml). Stop one first, or ask the user."
            )
        if project is not None:
            return self._project_full(engine, project, now, daily)
        return None

    def _project_full(self, engine: Engine, project: str, now: float,
                      daily: bool) -> str | None:
        share = hierarchy_mod.shares(engine, project)
        spawns = [t for t in self._project_spawns.get(project, ()) if now - t < _DAY]
        self._project_spawns[project] = spawns
        cap = share["max_spawns_per_day"]
        if daily and cap and len(spawns) >= cap:
            return (
                f"spawn refused: project {project!r} spawned {len(spawns)} agents in the "
                f"last 24 h (its share: max_spawns_per_day = {cap}, [hierarchy.shares] or "
                "the project's limits). Ask the user to spawn it."
            )
        cap = share["max_concurrent_agents"]
        running = self._project_pending.get(project, 0) + \
            hierarchy_mod.project_agents(engine, project)
        if cap and running >= cap:
            return (
                f"spawn refused: project {project!r} runs {running} agents (its share: "
                f"max_concurrent_agents = {cap}, [hierarchy.shares] or the project's "
                "limits). Stop one of them first, or ask the user."
            )
        return None

    def done(self, reserved: float | None = None) -> None:
        self._pending -= 1
        project = self._reserved.pop(reserved, None) if reserved is not None else None
        if project is not None:
            self._project_pending[project] -= 1

    def release(self, reserved: float) -> None:
        self._pending -= 1
        if reserved in self._spawns:
            self._spawns.remove(reserved)
        project = self._reserved.pop(reserved, None)
        if project is not None:
            self._project_pending[project] -= 1
            spawns = self._project_spawns.get(project, [])
            if reserved in spawns:
                spawns.remove(reserved)


# status_list {fields}: the opt-in row fields (proposal 0014, Q-R20).
ROW_FIELDS = ("rule_id", "verb", "action", "ci_note", "delegable", "delegates", "passable",
              "approvable", "review_commits")


def row_fields(params: dict) -> list[str] | None:
    """A request's ``fields`` (status_list, status_gesture), checked."""
    fields = params.get("fields")
    if fields is not None and (not isinstance(fields, list)
                               or any(f not in ROW_FIELDS for f in fields)):
        raise ValueError(f"fields must be a list of {', '.join(ROW_FIELDS)}")
    return fields or None


def with_fields(status: Any, row: dict[str, Any], fields: Any,
                catalog: Any = None) -> dict[str, Any]:
    """``row`` plus the opt-in ``fields`` (Q-R20), in place."""
    extra = status.fields_of(row["key"], catalog)
    row.update({f: extra[f] for f in fields})
    return row


class EngineMethods:
    """The legacy method set, as plain coroutines over an :class:`Engine`."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self.handlers: dict[str, Handler] = {
            "list_worktrees": self.list_worktrees,
            "create_worktree": self.create_worktree,
            "remove_worktree": self.remove_worktree,
            "spawn_agent": self.spawn_agent,
            "stop_agent": self.stop_agent,
            "get_agent_status": self.get_agent_status,
            "read_agent_output": self.read_agent_output,
            "send_agent_input": self.send_agent_input,
            "list_agents": self.list_agents,
            "list_events": self.list_events,
            "list_restorable": self.list_restorable,
            "restore_agents": self.restore_agents,
            "dismiss_restorable": self.dismiss_restorable,
            "notes_get": self.notes_get,
            "notes_put": self.notes_put,
            "notes_append": self.notes_append,
            "notes_replace_section": self.notes_replace_section,
            "notes_list": self.notes_list,
            "notes_adopt": self.notes_adopt,
            "notes_delete": self.notes_delete,
            "review_register": self.review_register,
            "review_reply": self.review_reply,
            "review_replies": self.review_replies,
            "status_list": self.status_list,
            "orchestrator_list": self.orchestrator_list,
            "orchestrator_create": self.orchestrator_create,
            "hierarchy_move": self.hierarchy_move,
            "orchestrator_retire": self.orchestrator_retire,
            "actionables_list": self.actionables_list,
            "actionables_get": self.actionables_get,
            "actionables_mark": self.actionables_mark,
            "status_gesture": self.status_gesture,
            "orchestrator_release": self.orchestrator_release,
            "orchestrator_hold": self.orchestrator_hold,
            "status_report": self.status_report,
            "status_seen": self.status_seen,
            "status_timeline": self.status_timeline,
            "request_decision": self.request_decision,
            "decision_withdraw": self.decision_withdraw,
            "decision_get": self.decision_get,
            "decisions_list": self.decisions_list,
            "decision_answer": self.decision_answer,
            "decision_escalate": self.decision_escalate,
            "decision_revert": self.decision_revert,
            "decision_explain_request": self.decision_explain_request,
            "decision_rebrief_request": self.decision_rebrief_request,
            "decision_explain": self.decision_explain,
            "decision_evidence": self.decision_evidence,
            "presence_report": self.presence_report,
            "presence_set": self.presence_set,
            "inbox_config_get": self.inbox_config_get,
            "inbox_config_set": self.inbox_config_set,
            "settings_get": self.settings_get,
            "settings_set": self.settings_set,
            "work_items_upsert": self.work_items_upsert,
            "work_items_close": self.work_items_close,
            "ci_log_summary": self.ci_log_summary,
            "ci_attest": self.ci_attest,
            "ci_attestation_confirm": self.ci_attestation_confirm,
            "ci_attestation_revoke": self.ci_attestation_revoke,
            "owner_approve": self.owner_approve,
            "owner_approval_revoke": self.owner_approval_revoke,
            "owner_seen": self.owner_seen,
            "review_verdict_report": self.review_verdict_report,
            "review_feedback": self.review_feedback,
            "approval_answer": self.approval_answer,
            "question_answer": self.question_answer,
            "orchestrator_actions": self.orchestrator_actions,
            "rules_catalog": self.rules_catalog,
            "rules_explain": self.rules_explain,
            "rules_check": self.rules_check,
            "rules_allow": self.rules_allow,
            "prompts_status": self.prompts_status,
            "prompts_plan": self.prompts_plan,
            "prompts_apply": self.prompts_apply,
        }
        self.handlers = {name: self._for_reviewers(name, handler)
                         for name, handler in self.handlers.items()}

    def _for_reviewers(self, name: str, handler: Handler) -> Handler:
        """``handler``, refused to a reviewer's token unless a reviewer may
        call it: it reads a PR and says what it found, and nothing else
        (engine/owner_review.py)."""
        if name in REVIEWER_METHODS:
            return handler

        async def call(params: dict) -> Any:
            caller = params.get("caller")
            slot = self._engine.token_slot(caller) if isinstance(caller, str) else None
            if slot is not None and self._engine.is_reviewer(*slot):
                raise ValueError(f"{name} is not for a reviewer: it only reads, and ends with "
                                 "review_verdict_report")
            return await handler(params)

        return call

    def _agent_param(self, params: dict, worktree_path: str) -> str | None:
        """``agent_id``, else the worktree's only worker: a reviewer beside
        it does not make the call ambiguous."""
        agent_id = params.get("agent_id")
        if not agent_id:
            workers = self._engine.worker_ids(worktree_path)
            if len(workers) == 1:
                return workers[0]
        return agent_id

    def _caller(self, params: dict) -> tuple[str, tuple[str, str] | None]:
        """``(role, slot)`` of a call: ``orchestrator`` or ``agent`` for a
        live agent's token (``caller``), ``user`` with no token. An unknown
        token is refused rather than taken for the user."""
        caller = params.get("caller")
        if caller is not None and not isinstance(caller, str):
            raise ValueError("caller must be a string")
        if not caller:
            return USER_BY, None
        slot = self._engine.token_slot(caller)
        if slot is None:
            raise ValueError("Unknown caller token: its agent is gone")
        return (ORCHESTRATOR_BY if slot[0] == ORCHESTRATOR_KEY else AGENT_BY), slot

    def _actor(self, params: dict) -> str:
        """The timeline actor of a call (``user``, ``orchestrator``,
        ``agent:<id>``); ``engine`` for a token whose agent is gone, which
        these calls refuse only with ``[hierarchy] enabled``."""
        try:
            role, slot = self._caller(params)
        except ValueError:
            return "engine"
        project = hierarchy_mod.slot_orchestrator(slot)
        if project is not None:
            return hierarchy_mod.ref(project)
        return overlay_mod.actor_of(role, slot[1] if slot is not None else "")

    @contextmanager
    def _owning(self, params: dict, branch: str) -> Iterator[None]:
        """Default the owner of the worktree made inside from its creator
        (proposal 0015; nothing while [hierarchy] is off).

        It is recorded before the work: a custom create command can take
        minutes after the worktree is there, and its caller, whose own call
        timed out, goes on with it. A creation that failed keeps it only if
        it left a new worktree. A token whose agent is gone is refused: it
        would give the worktree to main without a word."""
        if not hierarchy_mod.enabled(self._engine):
            yield
            return
        from lazyagent.engine.status import repo_name

        role, slot = self._caller(params)

        def exists() -> bool:
            return any(wt.branch == branch for wt in self._engine.worktrees)

        key = f"{repo_name(self._engine)}:{branch}"
        if exists():
            # Not made here: the creation is about to fail.
            yield
            return
        hierarchy = self._engine.hierarchy
        hierarchy.load()
        before = hierarchy.owners.get(key)
        hierarchy_mod.record_creation(self._engine, key, role, slot)
        recorded = hierarchy.owners.get(key)
        try:
            yield
        except Exception:
            self._engine.refresh_worktrees()
            if not exists():
                hierarchy.unrecord(key, recorded, before)
            raise

    def _project_caller(self, slot: tuple[str, str] | None) -> str | None:
        """The project (or part) orchestrator a call comes from (its
        session's token), with ``[hierarchy] enabled``; None otherwise."""
        if not hierarchy_mod.enabled(self._engine):
            return None
        return hierarchy_mod.slot_orchestrator(slot)

    def _acting(self, params: dict) -> str | None:
        """The project (or part) orchestrator that calls; None for anyone
        else. A token whose agent is gone is refused, as it may have been a
        project's; with ``[hierarchy]`` off there is no scope to pass, and
        the call goes through as it always did."""
        if not hierarchy_mod.enabled(self._engine):
            return None
        _, slot = self._caller(params)
        return self._project_caller(slot)

    def _scoped(self, params: dict, worktree_path: str) -> str | None:
        """For a project orchestrator's call: raise unless ``worktree_path``
        is one of its items, or its own or a part's session; returns its id
        (None for anyone else)."""
        acting = self._acting(params)
        if acting is not None:
            hierarchy_mod.check_path(self._engine, acting, worktree_path)
        return acting

    def _owner_base(self, params: dict) -> str | None:
        """A real project's base branch, for a worktree its orchestrator
        (or one of its agents) creates with no base_branch."""
        if not hierarchy_mod.enabled(self._engine):
            return None
        try:
            role, slot = self._caller(params)
        except ValueError:
            return None
        owner = hierarchy_mod.creation_owner(self._engine, role, slot)
        # A part's worktrees start from its project's base branch.
        project = self._engine.hierarchy.get(self._engine.hierarchy.project_of(owner) or "")
        if project is None or project.kind != "project":
            return None
        return project.base_branch

    def _spawn_orch_id(self, params: dict, kind: str, role: str) -> str | None:
        """spawn_agent's ``orch_id`` (proposal 0015): the project or part
        orchestrator whose session to start, in its folder under
        ``__orch__:<id>``, with ``kind="orchestrator"``. The user or main
        only; None (or ``main``): main's session, as before."""
        orch_id = params.get("orch_id")
        if orch_id is None or orch_id == hierarchy_mod.MAIN:
            return None
        if not isinstance(orch_id, str) or not orch_id:
            raise ValueError("orch_id must be an orchestrator's id")
        if kind != ORCHESTRATOR_KIND:
            raise ValueError("orch_id goes with kind 'orchestrator'")
        if not hierarchy_mod.enabled(self._engine):
            raise ValueError("Project orchestrators need [hierarchy] enabled in .lazyagent.toml")
        if role == AGENT_BY:
            raise ValueError("Only the user or the main orchestrator starts an orchestrator")
        record = self._engine.hierarchy.get(orch_id)
        if record is None or not record.active or record.level == "main":
            raise ValueError(f"No active project orchestrator {orch_id!r}")
        if record.mode == hierarchy_mod.SUBAGENT:
            raise ValueError(
                f"{orch_id!r} is a subagent of its project's session: it has no session"
            )
        return orch_id

    def _spawn_project(self, worktree_path: str, kind: str, role: str,
                       slot: tuple[str, str] | None) -> str | None:
        """The project whose share a spawn takes from (``[hierarchy]
        enabled``): the project that owns, or will own, its work item."""
        if kind != AGENT_KIND or not hierarchy_mod.enabled(self._engine):
            return None
        key = self._engine.status.key_of(worktree_path)
        owner = hierarchy_mod.prospective_owner(self._engine, key, role, slot)
        return self._engine.hierarchy.project_of(owner)

    async def list_worktrees(self, params: dict) -> Any:
        """List all worktrees with agent status and git status."""
        return self._engine.worktrees_payload()

    async def create_worktree(self, params: dict) -> Any:
        """Create a new worktree.

        Params:
            branch: required, non-empty branch name.
            base_branch: optional; default: the configured default branch
                when a worktree has it checked out, else the main
                worktree's branch.
            extra: optional, only used when a custom create command is
                configured.

        Two paths:
        - **No custom create command**: runs ``git worktree add`` and
          returns the actual path. ``extra`` is ignored (with a warning in
          the response so callers notice).
        - **Custom create command** (``[worktree] create = "..."`` in
          ``.lazyagent.toml``): the command runs as an engine job in the repo
          root (its output is streamed as ``job.output`` events) and the call
          waits for it. ``path`` in the response is *predicted* from the
          naming convention (``<parent>/<repo>-<branch>``); the caller MUST
          poll ``list_worktrees`` to confirm the worktree actually appeared
          before calling ``spawn_agent`` on it. ``custom_command: true``
          flags this contract. A failing command is a WORKTREE_ERROR carrying
          its output.
        """
        branch = params.get("branch", "").strip()
        if not branch:
            raise ValueError("branch is required and must not be empty")
        base_branch = params.get("base_branch") or None
        extra = params.get("extra", "")
        env = check_env(params.get("env"))
        if base_branch is None:
            base_branch = self._owner_base(params)

        with self._owning(params, branch):
            created = await self._engine.create_worktree(
                branch, base_branch, extra, env=env
            )
        if created.job_id is not None:
            return {
                "path": created.path,
                "branch": created.branch,
                "custom_command": True,
                "job_id": created.job_id,
                "warning": (
                    "Path is predicted from the naming convention "
                    "(<parent>/<repo>-<branch>), not parsed from the create "
                    "command output. If the custom script writes elsewhere, "
                    "poll list_worktrees to find the real path before calling "
                    "spawn_agent on it."
                ),
            }

        # Surface a warning if extra was passed but cannot be honoured —
        # easier for an LLM caller to notice than a silent drop.
        result: dict[str, Any] = {}
        if extra:
            result["warning"] = (
                "extra= was provided but this repo has no custom create "
                "command configured; the value was ignored."
            )
        result["path"] = created.path
        result["branch"] = created.branch
        return result

    async def remove_worktree(self, params: dict) -> Any:
        """Remove a worktree. Params: worktree_path, force (optional),
        custom (optional), env (optional).

        ``git worktree remove`` unless ``custom`` is true: then a configured
        custom remove command runs as an engine job (with ``env`` when given),
        as when the TUI removes a worktree.
        """
        worktree_path = params.get("worktree_path", "")
        force = params.get("force", False)
        custom = params.get("custom", False)

        if not worktree_path:
            raise ValueError("worktree_path is required")
        if type(custom) is not bool:
            raise ValueError("custom must be a boolean")
        env = check_env(params.get("env"))
        role, slot = self._caller(params)
        acting = self._project_caller(slot)
        if acting is not None:
            raise ValueError(
                f"orch:{acting} never deletes: a worker removes its own worktree, or ask "
                "main or the user"
            )
        if role == ORCHESTRATOR_BY:
            await self._engine.first_responder.check_remove(worktree_path)

        job_id = await self._engine.remove_worktree(
            worktree_path, force, custom=custom, env=env
        )
        result: dict[str, Any] = {"removed": worktree_path}
        if job_id is not None:
            result["job_id"] = job_id
        return result

    async def spawn_agent(self, params: dict) -> Any:
        """Spawn a NEW agent in a worktree. Params: worktree_path, instruction
        (optional), permission_mode (optional: agent_providers.
        PERMISSION_MODES), skip_permissions (optional, under
        permission_mode), default_permission_mode (optional: the mode when
        neither is given and ``[agents] permission_mode`` is not set;
        bypass by default), resume_mode (optional),
        label (optional), env (optional: the environment the agent starts
        from instead of the engine's), kind (optional: ``"orchestrator"``
        starts the repo's orchestrator, ignoring worktree_path and label),
        review_comment_ids (optional: the review comments in the instruction,
        registered before the agent starts, as review_register would),
        model (optional: an alias of ``[agents.models]``, clamped to
        ``[agents] model_ceiling``; "default" or none: the CLI's default),
        orch_id (optional, with kind ``"orchestrator"`` and ``[hierarchy]
        enabled``: the project or part orchestrator whose session to start,
        new, resuming its last conversation or a picked one; the user or
        main only). An orchestrator's session takes nothing from the spawn
        caps.

        Each call adds another agent; the new agent id is returned. Multiple
        agents per worktree are supported.
        """
        kind = params.get("kind", AGENT_KIND)
        if kind not in (AGENT_KIND, ORCHESTRATOR_KIND):
            raise ValueError(f"Unknown agent kind: {kind!r}")
        worktree_path = params.get("worktree_path", "")
        if kind == AGENT_KIND:
            if not worktree_path:
                raise ValueError("worktree_path is required")
            if self._engine.worktree(worktree_path) is None:
                raise ValueError(f"Unknown worktree: {worktree_path}")

        instruction = params.get("instruction") or params.get("initial_prompt")
        permission_mode = params.get("permission_mode")
        if permission_mode is not None:
            check_permission_mode(permission_mode)
        skip_permissions = params.get("skip_permissions")
        if skip_permissions is not None and not isinstance(skip_permissions, bool):
            raise ValueError("skip_permissions must be a boolean")
        default_mode = check_permission_mode(
            params.get("default_permission_mode", PERMISSION_BYPASS)
        )
        label = params.get("label")
        resume_mode_str = params.get("resume_mode", "new")
        try:
            resume_mode = ResumeMode(resume_mode_str)
        except ValueError:
            raise ValueError(
                f"Invalid resume_mode: {resume_mode_str!r}. "
                f"Must be one of: {', '.join(m.value for m in ResumeMode)}"
            )
        env = check_env(params.get("env"))
        notes_mode = params.get("notes_mode")
        if notes_mode is not None and notes_mode not in NOTES_MODES:
            raise ValueError(
                f"Invalid notes_mode: {notes_mode!r}. "
                f"Must be one of: {', '.join(NOTES_MODES)}"
            )

        model = params.get("model")
        if model is not None and not isinstance(model, str):
            raise ValueError("model must be a string")

        review_comment_ids = params.get("review_comment_ids")
        if review_comment_ids is not None:
            if kind != AGENT_KIND or not isinstance(review_comment_ids, list):
                raise ValueError("review_comment_ids must be a list, for an agent")
            for comment_id in review_comment_ids:
                check_comment_id(comment_id)

        # The caps bind agents (the orchestrator included), not the user.
        role, caller_slot = self._caller(params)
        orch_id = self._spawn_orch_id(params, kind, role)
        if orch_id is not None and resume_mode == ResumeMode.NEW and not instruction:
            from lazyagent.engine import projects

            instruction = projects.restart_instruction(self._engine.hierarchy.get(orch_id))
        responder = self._engine.first_responder
        held_key = None
        acting = self._project_caller(caller_slot)
        if acting is not None:
            if kind != AGENT_KIND:
                raise ValueError("A project orchestrator starts workers only, not orchestrators")
            # Its own items only; on one it holds, as a delegate: the
            # project mandate decides.
            key = self._engine.status.key_of(worktree_path)
            hierarchy_mod.check_scope(self._engine, acting, key, worktree_path)
            if responder.holds(key, acting):
                held_key = key
                mandate = responder.check_action("spawn_worker", key, acting)
        elif role == ORCHESTRATOR_BY and kind == AGENT_KIND:
            # On an item it holds (a routed brief, a claim) the orchestrator
            # acts as a delegate: the mandate decides.
            key = self._engine.status.key_of(worktree_path)
            if key is not None and responder.holds(key):
                held_key = key
                mandate = responder.check_action("spawn_worker", key)
        # An orchestrator's session (main's, a project's or a part's) is
        # not one of the agents the caps count: none of them take a spawn.
        caps = self._engine.spawn_caps if role != USER_BY and kind == AGENT_KIND else None
        reserved = caps.reserve(self._engine, self._spawn_project(
            worktree_path, kind, role, caller_slot)) if caps is not None else 0.0

        # Before the spawn, so every event of the new agent is after it.
        cursor = self._engine.events.cursor
        try:
            info = await asyncio.wait_for(
                self._engine.spawn_agent(
                    worktree_path,
                    instruction,
                    skip_permissions=skip_permissions,
                    permission_mode=permission_mode,
                    default_permission_mode=default_mode,
                    resume_mode=resume_mode,
                    label=label,
                    kind=kind,
                    env=env,
                    notes_mode=notes_mode,
                    review_comment_ids=review_comment_ids,
                    model=model,
                    **({"orch_id": orch_id} if orch_id is not None else {}),
                ),
                timeout=_OP_TIMEOUT,
            )
        except BaseException:
            if caps is not None:
                caps.release(reserved)
            raise
        if caps is not None:
            caps.done(reserved)
        if role == USER_BY and review_comment_ids:
            self._engine.owner_review.comments_sent(worktree_path)
        if role != USER_BY and kind == AGENT_KIND and caller_slot is not None:
            # Its workers' finished work is held for it first (claims.py):
            # the orchestrator's, or an agent's (addressed by its worktree).
            key = self._engine.status.key_of(worktree_path)
            if key is not None:
                by, parent = ORCHESTRATOR_BY, ""
                if role == AGENT_BY:
                    # An agent's: agent:<id>; a project orchestrator's:
                    # orch:<id> (its session).
                    by, parent = slot_holder(caller_slot)
                self._engine.overlay.set_spawned(
                    key, info.agent_id, by, self._engine.status.clock(), path=parent,
                    worktree=worktree_path,
                )
        if kind == AGENT_KIND:
            hierarchy_mod.record_creation(
                self._engine, self._engine.status.key_of(worktree_path), role, caller_slot
            )
        if held_key is not None:
            responder.record_action(
                held_key, "spawn_worker", mandate=mandate, orch_id=acting or hierarchy_mod.MAIN,
                inverse={"kind": "stop_agent", "worktree_path": worktree_path,
                         "agent_id": info.agent_id},
                text=f"spawned agent {info.agent_id}",
            )
        return {
            "worktree_path": worktree_path
            if kind == AGENT_KIND
            else info.worktree_path,
            "agent_id": info.agent_id,
            "status": "spawned",
            "cursor": cursor,
            **_model_result(info),
        }

    async def stop_agent(self, params: dict) -> Any:
        """Stop an agent in a worktree. Params: worktree_path, agent_id
        (optional), notes (optional: ``"delete"``, the default, or ``"keep"``
        to leave its session notes as an orphan).

        ``agent_id`` may be omitted when the worktree has exactly one agent.
        The result carries the agent's final ``notes`` text when they were
        not empty: the handoff of a caller with no UI to offer one.
        """
        worktree_path = params.get("worktree_path", "")
        if not worktree_path:
            raise ValueError("worktree_path is required")
        notes = params.get("notes", "delete")
        if notes not in ("delete", "keep"):
            raise ValueError(f"notes must be 'delete' or 'keep', not {notes!r}")
        self._scoped(params, worktree_path)

        agent_ids = self._engine.agent_ids(worktree_path)
        if not agent_ids:
            raise ValueError("No running agent in this worktree")

        agent_id = resolve_agent_id(agent_ids, self._agent_param(params, worktree_path))
        _, text = self._engine.stop_agent_with_notes(
            worktree_path, agent_id, notes=notes, by=self._actor(params)
        )
        result: dict[str, Any] = {
            "worktree_path": worktree_path,
            "agent_id": agent_id,
            "status": "stopped",
        }
        if text is not None:
            result["notes"] = text
        return result

    async def get_agent_status(self, params: dict) -> Any:
        """Get agent status for a worktree. Params: worktree_path, agent_id
        (optional). ``agent_id`` may be omitted when there is one agent."""
        worktree_path = params.get("worktree_path", "")
        if not worktree_path:
            raise ValueError("worktree_path is required")

        bucket = self._engine.agent_states(worktree_path)
        if not bucket:
            return {
                "worktree_path": worktree_path,
                "agent_id": "",
                "status": AgentStatus.NO_AGENT.value,
                "detail": "",
            }

        agent_id = resolve_agent_id(list(bucket.keys()), params.get("agent_id"))
        state = bucket[agent_id]
        return {
            "worktree_path": worktree_path,
            "agent_id": agent_id,
            "status": state.status.value,
            "confidence": state.confidence.value,
            "detail": state.detail,
        }

    async def read_agent_output(self, params: dict) -> Any:
        """Read recent terminal output from an agent. Params: worktree_path,
        agent_id (optional), lines (optional)."""
        worktree_path = params.get("worktree_path", "")
        num_lines = params.get("lines", 50)
        if not worktree_path:
            raise ValueError("worktree_path is required")
        self._scoped(params, worktree_path)

        agent_ids = self._engine.agent_ids(worktree_path)
        if not agent_ids:
            raise ValueError("No agent terminal in this worktree")

        agent_id = resolve_agent_id(agent_ids, self._agent_param(params, worktree_path))
        # A backlog after a burst is parsed in slices first, so reading the
        # screen never holds the loop for long; what is left is small.
        session = self._engine.get_session(worktree_path, agent_id)
        if session is not None:
            await session.catch_up()
        lines, total_lines = self._engine.read_agent_output(
            worktree_path, agent_id, num_lines
        )

        return {
            "worktree_path": worktree_path,
            "agent_id": agent_id,
            "lines": lines,
            "total_lines": total_lines,
        }

    async def send_agent_input(self, params: dict) -> Any:
        """Send text input to a running agent's terminal. Params: worktree_path,
        text, agent_id (optional)."""
        worktree_path = params.get("worktree_path", "")
        text = params.get("text", "")
        if not worktree_path:
            raise ValueError("worktree_path is required")
        self._scoped(params, worktree_path)
        if not text:
            raise ValueError("text is required and must not be empty")

        agent_ids = self._engine.agent_ids(worktree_path)
        if not agent_ids:
            raise ValueError("No running agent in this worktree")

        agent_id = resolve_agent_id(agent_ids, self._agent_param(params, worktree_path))
        session = self._engine.get_session(worktree_path, agent_id)
        if session is None or not session.running:
            raise ValueError("Agent terminal is not ready")

        confirm = params.get("confirm", True)

        bus = self._engine.events
        state = self._engine.agent_states(worktree_path).get(agent_id)
        # No state yet = spawned but no status reported so far; the terminal
        # itself is running (checked above), so it is not "exited".
        status_before = (
            state.status.value if state is not None else AgentStatus.NO_AGENT.value
        )
        # Taken before the write: only transitions after this point can be a
        # reaction to our input.
        cursor = bus.cursor
        warnings: list[str] = []
        if status_before in _BLOCKED_STATUSES:
            warnings.append(
                f"The agent was {status_before} (detail: "
                f"{state.detail if state else ''!r}), so the text answered that "
                "dialog instead of starting a new prompt."
            )
        if session.has_draft() is True:
            warnings.append(
                "Someone had unsent text at the agent's prompt: it was submitted "
                "together with this text."
            )

        # send_input, not a raw queue put: the text and the Enter that
        # submits it have to reach the agent CLI as separate reads, or the
        # CLI parses the trailing CR as a character inside the message and
        # the prompt just sits there unsent.
        await self._engine.send_agent_input(worktree_path, agent_id, text, submit=True)

        result: dict[str, Any] = {
            "worktree_path": worktree_path,
            "agent_id": agent_id,
            "status": "sent",
            "status_before": status_before,
            "cursor": cursor,
        }

        # Delivery is confirmed by the agent starting to work: every turn
        # begins with a RUNNING transition (for Claude, the UserPromptSubmit
        # hook). An agent that was already working queues the text or ignores
        # it, and neither is observable, so that case stays "busy".
        if status_before == AgentStatus.RUNNING.value:
            result["delivery"] = "busy"
            warnings.append(
                "The agent was already working; the text was sent but cannot be "
                "confirmed until its current turn ends."
            )
        elif confirm:
            events, _ = await bus.wait(
                cursor,
                make_filter(
                    worktree_path,
                    agent_id,
                    frozenset({AgentStatus.RUNNING.value}) | STATUS_GROUPS["finished"],
                ),
                _INPUT_CONFIRM_TIMEOUT,
            )
            started = events[0] if events else None
            if started is not None and started.status == AgentStatus.RUNNING.value:
                result["delivery"] = "confirmed"
            else:
                result["delivery"] = "unconfirmed"
                warnings.append(
                    f"The agent did not start working within "
                    f"{_INPUT_CONFIRM_TIMEOUT:g}s. The text may be sitting unsent "
                    "in its prompt — check read_agent_output."
                    if started is None
                    else f"The agent {started.status} instead of starting work."
                )
        else:
            result["delivery"] = "unchecked"

        if warnings:
            result["warnings"] = warnings
        return result

    async def list_events(self, params: dict) -> Any:
        """Return agent events after a cursor; never blocks. Params: since
        (cursor; omitted = from now), worktree_path, agent_id, statuses
        (filters, all optional).
        """
        bus = self._engine.events
        since = params.get("since")
        if since is None:
            since = bus.cursor
        elif not isinstance(since, int) or since < 0:
            raise ValueError("since must be a non-negative integer cursor")
        match = make_filter(
            params.get("worktree_path") or None,
            params.get("agent_id"),
            resolve_statuses(params.get("statuses")),
        )
        events, truncated = bus.since(since, match)
        # The events are filtered, so the cursor has to cover what the filter
        # skipped too — otherwise the next call would re-scan it forever.
        result: dict[str, Any] = {
            "events": [e.to_dict() for e in events],
            "cursor": bus.cursor,
            "truncated": truncated,
        }
        # Restores (engine.restored) are engine-wide, so no filter applies;
        # the key is only there when one happened after the cursor, which
        # keeps the answer unchanged for clients that never restore.
        restores = [
            {"seq": e.seq, **e.data}
            for e in bus.history(since)
            if e.event == ENGINE_RESTORED
        ]
        if restores:
            result["restores"] = restores
        return result

    @staticmethod
    def _ids(params: dict) -> list[str] | None:
        ids = params.get("ids")
        if ids is not None and not (
            isinstance(ids, list) and all(isinstance(i, str) for i in ids)
        ):
            raise ValueError("ids must be a list of strings")
        return ids

    async def list_restorable(self, params: dict) -> Any:
        """Agents earlier engines ran when they ended (restart manifest)."""
        engine = self._engine
        return {
            "agents": [
                {**e.to_dict(), "permission_mode": engine.entry_permission_mode(e)}
                for e in engine.list_restorable()
            ]
        }

    async def restore_agents(self, params: dict) -> Any:
        """Spawn restorable agents again (all of them without ``ids``), each
        resuming its conversation. Params: ids, env, permission_mode (all
        optional; without permission_mode, each in the mode it recorded)."""
        env = check_env(params.get("env"))
        mode = params.get("permission_mode")
        if mode is not None:
            check_permission_mode(mode)
        self._scoped_restorable(params)
        return await self._engine.restore_agents(
            self._ids(params), env=env, permission_mode=mode
        )

    async def dismiss_restorable(self, params: dict) -> Any:
        """Stop offering restorable agents (all of them without ``ids``)."""
        self._scoped_restorable(params)
        return {"dismissed": self._engine.dismiss_restorable(
            self._ids(params), by=self._actor(params))}

    def _scoped_restorable(self, params: dict) -> None:
        """A project orchestrator names the restorable agents (``ids``), and
        each is in one of its worktrees (or is its own or a part's session)."""
        acting = self._acting(params)
        if acting is None:
            return
        ids = self._ids(params)
        if not ids:
            raise ValueError(f"orch:{acting}: name the agents (ids): only its own are its to "
                             "restore or dismiss")
        entries = {e.id: e for e in self._engine.list_restorable()}
        for entry_id in ids:
            entry = entries.get(entry_id)
            if entry is None:
                continue
            hierarchy_mod.check_path(self._engine, acting, entry.worktree_path)

    # ------------------------------------------------------------------
    # Session notes (proposal 0011)
    # ------------------------------------------------------------------

    def _notes_store(self) -> NotesStore:
        store = self._engine.notes
        if store is None:
            raise ValueError("Session notes are off ([notes] enabled = false)")
        return store

    def _notes_target(
        self, params: dict, *, writing: bool
    ) -> tuple[tuple[str, str], str, str]:
        """``(slot, notes_id, by)`` of a notes call.

        The target is ``worktree_path`` (+ ``agent_id`` unless it has one
        agent) when given, else the calling agent (its ``caller`` token).
        The writer is the agent itself (its own notes), the orchestrator
        (only with the orchestrator agent's token; a project's or a part's
        within its scope) or the user (a caller with no token: a client, or
        a session lazyagent did not spawn); another agent's token may read
        but not write.
        """
        role, caller_slot = self._caller(params)
        worktree_path = params.get("worktree_path") or ""
        agent_id = params.get("agent_id")
        if worktree_path:
            agent_ids = self._engine.agent_ids(worktree_path)
            if not agent_ids:
                raise ValueError("No running agent in this worktree")
            slot = (worktree_path, resolve_agent_id(agent_ids, self._agent_param(params, worktree_path)))
        elif agent_id:
            raise ValueError("agent_id needs worktree_path")
        elif caller_slot is not None:
            slot = caller_slot
        else:
            raise ValueError(
                "no target: this call carries no agent token, so it has no "
                "'my notes'. Pass worktree_path (and agent_id when that "
                "worktree runs several agents; list_agents shows them). In an "
                "agent lazyagent spawned, call the notes tools of its "
                "lazyagent_app MCP server: they always carry the agent's "
                "token (a lazyagent server from your own Claude config only "
                "does when it inherits LAZYAGENT_AGENT_TOKEN from the agent)"
            )

        if caller_slot is None:
            by = USER_BY
        elif caller_slot == slot:
            by = AGENT_BY
        elif role == ORCHESTRATOR_BY:
            by = ORCHESTRATOR_BY
        elif writing and (acting := self._project_caller(caller_slot)) is not None:
            hierarchy_mod.check_path(self._engine, acting, slot[0])
            by = ORCHESTRATOR_BY
        elif writing:
            raise ValueError(
                "An agent may only write its own notes: "
                f"{slot[1] or 'the orchestrator'} in {slot[0]} is another agent"
            )
        else:
            by = AGENT_BY

        self._notes_store()
        notes_id = self._engine.notes_id(*slot)
        if notes_id is None:
            raise ValueError(f"Agent {slot[1]!r} in {slot[0]} has no notes")
        return slot, notes_id, by

    @staticmethod
    def _text(params: dict, name: str = "text") -> str:
        text = params.get(name)
        if not isinstance(text, str):
            raise ValueError(f"{name} is required and must be a string")
        return text

    @staticmethod
    def _rev(params: dict, *, required: bool) -> int | None:
        rev = params.get("if_rev")
        if rev is None and not required:
            return None
        if type(rev) is not int or rev < 0:
            raise ValueError("if_rev must be a non-negative integer (the rev read)")
        return rev

    @staticmethod
    def _written(notes: Notes) -> dict[str, Any]:
        meta = notes.meta
        result: dict[str, Any] = {
            "worktree_path": meta.worktree_path,
            "agent_id": meta.agent_id,
            "notes_id": meta.notes_id,
            "rev": meta.rev,
            "size": notes.size,
            "max_bytes": notes.max_bytes,
            "by": meta.by,
            "updated_at": meta.updated_at,
        }
        if notes.warning:
            result["warning"] = notes.warning
        return result

    async def notes_get(self, params: dict) -> Any:
        """An agent's session notes. Params: worktree_path + agent_id, or
        notes_id (any notes, an ended agent's too), or neither with a
        ``caller`` token (the calling agent's own)."""
        store = self._notes_store()
        notes_id = params.get("notes_id")
        if notes_id is not None:
            if not isinstance(notes_id, str) or notes_id not in store:
                raise ValueError(f"No notes {notes_id!r}")
        else:
            _, notes_id, _ = self._notes_target(params, writing=False)
        notes = store.get(notes_id)
        meta = notes.meta
        result = self._written(notes)
        result.update(
            {
                "text": notes.text,
                "state": meta.state,
                "kind": meta.kind,
                "mode": meta.mode,
                "conversation_id": meta.conversation_id,
                "instruction": meta.instruction,
                "created_at": meta.created_at,
                "ended_at": meta.ended_at,
                "empty": notes.empty,
            }
        )
        return result

    async def notes_put(self, params: dict) -> Any:
        """Replace the whole text (a user's editor). Params: worktree_path,
        agent_id, text, if_rev (the rev the edit started from: a stale one
        is a CONFLICT carrying the current ``{rev, text}``)."""
        text = self._text(params)
        if_rev = self._rev(params, required=True)
        _, notes_id, by = self._notes_target(params, writing=True)
        if not params.get("caller"):
            by = USER_BY
        return self._written(self._notes_store().put(notes_id, text, if_rev, by))

    async def notes_append(self, params: dict) -> Any:
        """Add lines at the end of a section (created when missing).
        Params: section, text, if_rev (optional), the target (see
        notes_get), caller."""
        section = self._text(params, "section")
        text = self._text(params)
        if_rev = self._rev(params, required=False)
        _, notes_id, by = self._notes_target(params, writing=True)
        notes = self._notes_store().append(notes_id, section, text, by, if_rev)
        return self._written(notes)

    async def notes_replace_section(self, params: dict) -> Any:
        """Replace a section's body. Params: section, text, if_rev, the
        target (see notes_get), caller."""
        section = self._text(params, "section")
        text = self._text(params)
        if_rev = self._rev(params, required=True)
        _, notes_id, by = self._notes_target(params, writing=True)
        notes = self._notes_store().replace_section(
            notes_id, section, text, if_rev, by
        )
        return self._written(notes)

    async def notes_list(self, params: dict) -> Any:
        """Every notes this engine knows: live, restorable and orphan (of
        ``worktree_path`` only, when given), newest first."""
        store = self._notes_store()
        worktree_path = params.get("worktree_path") or None
        items = []
        for meta in store.list(worktree_path):
            notes = store.get(meta.notes_id)
            items.append(
                {
                    "notes_id": meta.notes_id,
                    "state": meta.state,
                    "worktree_path": meta.worktree_path,
                    "agent_id": meta.agent_id,
                    "kind": meta.kind,
                    "size": notes.size,
                    "empty": notes.empty,
                    "by": meta.by,
                    "updated_at": meta.updated_at,
                    "ended_at": meta.ended_at,
                    "expires_at": store.expires_at(meta),
                }
            )
        return {"notes": items}

    async def notes_adopt(self, params: dict) -> Any:
        """Recover ended notes into a live agent: they replace its text and
        go (``notes.removed`` reason ``adopted``). Params: notes_id,
        worktree_path, agent_id, if_rev (optional: the live notes' rev)."""
        notes_id = self._text(params, "notes_id")
        if_rev = self._rev(params, required=False)
        slot, _, by = self._notes_target(params, writing=True)
        if not params.get("caller"):
            by = USER_BY
        notes = self._engine.adopt_notes(notes_id, *slot, if_rev=if_rev, by=by)
        return self._written(notes)

    async def notes_delete(self, params: dict) -> Any:
        """Drop ended notes (an orphan, or a restorable agent's). Params:
        notes_id."""
        notes_id = self._text(params, "notes_id")
        self._notes_store()
        self._engine.delete_notes(notes_id)
        return {"deleted": notes_id}

    async def review_register(self, params: dict) -> Any:
        """Lets an agent answer review comments with review_reply. Params:
        worktree_path, agent_id, comment_ids (the ids its prompt gives).
        A client calls it when it sends the comments (after the spawn, for
        an agent started with them)."""
        worktree_path = self._text(params, "worktree_path")
        agent_id = params.get("agent_id")
        if not isinstance(agent_id, str):
            raise ValueError("agent_id is required and must be a string")
        if agent_id not in self._engine.agent_ids(worktree_path):
            raise ValueError(f"No agent {agent_id!r} in {worktree_path}")
        comment_ids = params.get("comment_ids")
        if not isinstance(comment_ids, list) or not comment_ids:
            raise ValueError("comment_ids must be a non-empty list")
        store = self._engine.review_store()
        ids = store.register(worktree_path, agent_id, comment_ids)
        if self._caller(params)[0] == USER_BY:
            self._engine.owner_review.comments_sent(worktree_path)
        return {
            "worktree_path": worktree_path,
            "agent_id": agent_id,
            "comment_ids": ids,
        }

    async def review_reply(self, params: dict) -> Any:
        """An agent's answer to a review comment. Params: comment_id, text,
        caller (the agent's token: only an agent the comment was registered
        for may answer it). Emits ``review.replied``."""
        caller = params.get("caller")
        if not isinstance(caller, str) or not caller:
            raise ValueError(
                "review_reply needs the agent's token: call it from the "
                "lazyagent_app MCP server of an agent lazyagent spawned"
            )
        slot = self._engine.token_slot(caller)
        if slot is None:
            raise ValueError("Unknown caller token: its agent is gone")
        comment_id = params.get("comment_id")
        text = self._text(params)
        reply = self._engine.review_store().reply(slot, comment_id, text)
        self._engine.events.emit(REVIEW_REPLIED, reply.to_dict())
        return {"reply_id": reply.reply_id, "comment_id": reply.comment_id}

    async def review_replies(self, params: dict) -> Any:
        """The kept replies (of ``worktree_path`` when given), oldest first:
        what a client missed while it was away."""
        worktree_path = params.get("worktree_path") or None
        replies = self._engine.review_store().replies(worktree_path)
        return {"replies": [r.to_dict() for r in replies]}

    async def orchestrator_list(self, params: dict) -> Any:
        """The orchestrator tree (proposal 0015), read-only: main and its
        projects and parts, each with the counts of the work items it owns
        (``counts``) and of its subtree (``total``): worktrees, running
        agents, open briefs, balls and the most urgent ball. With
        ``[hierarchy] enabled`` false: ``{enabled: false, root: null}``."""
        self._caller(params)
        return hierarchy_mod.orchestrator_list(self._engine)

    async def orchestrator_create(self, params: dict) -> Any:
        """Create a project orchestrator (proposal 0015 H2): the user, or
        main's token; nobody else. Params: title, id (default: a slug of
        the title), kind (``project``: epic + base branch; ``pseudo``),
        epic, base_branch (real; default: the id), base_from (where a new
        base branch starts; default: the default branch), small_changes
        (real: ``commit`` (default) or ``pr``, the owner's mode, written in
        MANDATE.md), to_default (real: changes that go to the default
        branch anyway), brief (BRIEF.md's text), instruction (its first
        prompt), model and worker_model (aliases of ``[agents.models]``),
        project_worker (default ``[hierarchy] project_worker``). Refused
        past ``[hierarchy] max_projects`` and with ``[hierarchy] enabled``
        false. Creates the folder, the integration worktree (real) or the
        worker's worktree (pseudo), the session and the project worker.

        ``level="part"`` (phase H6) with ``parent`` (a project) makes a part
        orchestrator: title, id, scope, instruction, model. The user and
        main may create one in any project, a project orchestrator only in
        its own, a part never; past the project's part limit it is
        refused."""
        role, slot = self._caller(params)
        acting = self._project_caller(slot)
        level = params.get("level", "project")
        if acting is not None:
            record = self._engine.hierarchy.get(acting)
            if record is None or record.level != "project":
                raise ValueError(
                    f"orch:{acting} is a part: a part creates no orchestrators (ask its "
                    "project orchestrator)"
                )
            if level != "part":
                raise ValueError(
                    f"orch:{acting} creates no orchestrators but its own parts "
                    f"(level=\"part\", parent=\"{acting}\"): only the user or the main "
                    "orchestrator creates a project orchestrator"
                )
            parent = params.get("parent") or acting
            if (hierarchy_mod.parse_ref(parent) or parent) != acting:
                raise ValueError(
                    f"orch:{acting} creates parts only under itself, not under {parent!r}"
                )
            params = {**params, "parent": acting}
        elif role == AGENT_BY:
            raise ValueError(
                "Only the user or the main orchestrator creates a project orchestrator"
            )
        from lazyagent.engine import projects

        if level == "part":
            by = hierarchy_mod.ref(acting) if acting is not None else role
            return await asyncio.wait_for(
                projects.create(self._engine, params, by=by), timeout=_OP_TIMEOUT * 2,
            )
        caps = self._engine.spawn_caps if role == ORCHESTRATOR_BY else None
        return await asyncio.wait_for(
            projects.create(self._engine, params, by=role, caps=caps),
            timeout=_OP_TIMEOUT * 2,
        )

    async def hierarchy_move(self, params: dict) -> Any:
        """Move a work item to another owner orchestrator, or a part to
        another project (proposal 0015 H4). Params: key (a work item) or
        orch_id (a part), to (``orch:<id>`` or ``<id>``), retarget (with a
        base mismatch, ask the new owner to have the worker retarget its
        PR), dry_run (report the effects, change nothing), note. The user
        and main move anything but main; a project only its own items, to
        itself or its parts; a part or a worker nothing. Returns the
        effects: re-routed briefs, ended holds, the base mismatch."""
        role, slot = self._caller(params)
        from lazyagent.engine import moves

        return moves.move(self._engine, params, role=role, slot=slot)

    async def orchestrator_retire(self, params: dict) -> Any:
        """Retire a project or a part (proposal 0015, engine/retire.py): its
        open items move, its parts retire with it, its session stops with
        its notes kept; no branch, worktree, folder or worker is touched.
        Params: id, items_to (default: its parent), dry_run (report the
        effects, change nothing), note. The user retires any but main; a
        project its own parts; main's token proposes it to the user (a
        brief: ``outcome: "proposed"``); a part or a worker nothing."""
        role, slot = self._caller(params)
        from lazyagent.engine import retire

        result = retire.retire(self._engine, params, role=role, slot=slot)
        if not result["dry_run"]:
            self._engine.status.flush()
        return result

    async def status_list(self, params: dict) -> Any:
        """The work items (proposal 0013): one row per branch with who has
        the ball, a short fact and its age, inbox first. Params: repo (only
        that repo's rows), include_done (also merged / closed / stale rows).
        """
        repo = params.get("repo")
        if repo is not None and not isinstance(repo, str):
            raise ValueError("repo must be a string")
        include_done = params.get("include_done", False)
        if type(include_done) is not bool:
            raise ValueError("include_done must be a boolean")
        try:
            role, _ = self._caller(params)
        except ValueError:
            role = "unknown"
        # The 0013 gate's metric: how often the table is asked for, by whom.
        diag.event(log, "status.list", by=role)
        fields = row_fields(params)
        status = self._engine.status
        result = status.list(repo=repo or None, include_done=include_done)
        if fields:
            # Opt-in (Q-R20): the rows without fields stay as they were.
            catalog = status.catalog
            for row in result["rows"]:
                with_fields(status, row, fields, catalog)
        return result

    # --- Rules (proposal 0014 R2) ---

    async def rules_catalog(self, params: dict) -> Any:
        """The effective rules catalog: every fact (type, values, phrase,
        source, freshness, cost), every row rule in order (where it comes
        from, what it replaces), the inbox kinds, the actions and verbs,
        the files and their errors. Params: repo? (its name or root)."""
        from lazyagent.engine.rules.export import catalog_payload

        if params.get("repo") is not None:
            self._repo(params)
        hub = self._engine.rules
        if hub.check():
            self._engine.status.mark_dirty()
        return catalog_payload(hub.catalog, hub.check_result())

    async def rules_explain(self, params: dict) -> Any:
        """Why a row is in its state: the rule that matched (its file and
        line), the facts it read, and for each rule above it the first
        condition that was not true. Params: key (a status_list row key, or
        the branch name)."""
        from lazyagent.engine.status import repo_name

        key = params.get("key")
        if not isinstance(key, str) or not key:
            raise ValueError("key is required (a status_list row key)")
        status = self._engine.status
        if status.facts(key) is None:
            status.flush()
        if status.facts(key) is None and status.facts(f"{repo_name(self._engine)}:{key}"):
            key = f"{repo_name(self._engine)}:{key}"
        out = status.explain(key)
        if out is None:
            raise ValueError(f"No work item {key!r} (status_list keys, or a branch name)")
        return out

    async def rules_check(self, params: dict) -> Any:
        """The rule files' errors and warnings, re-read now. Params: repo?."""
        if params.get("repo") is not None:
            self._repo(params)
        hub = self._engine.rules
        if hub.check():
            self._engine.status.mark_dirty()
        return hub.check_result()

    async def rules_allow(self, params: dict) -> Any:
        """Allow the repo's .lazyagent/rules.toml at this content hash (Q-R5):
        its rules apply from now on, until the file changes. Params: repo?,
        hash (from rules_check; at least 12 characters). The user's only."""
        self._user_only(params, "rules_allow")
        if params.get("repo") is not None:
            self._repo(params)
        hub = self._engine.rules
        result = hub.allow(params.get("hash"))
        self._engine.status.mark_dirty()
        return result | hub.check_result()

    # --- Prompts (lazyagent prompts): the user's agent prompt files ---

    def _prompts_env(self) -> Any:
        from lazyagent.prompts import Env

        return Env.process(self._engine.repo_root or None)

    @staticmethod
    def _prompts_args(params: dict) -> tuple[Any, str, list[str]]:
        targets = params.get("targets")
        if targets is not None and not (isinstance(targets, str) or (
                isinstance(targets, list) and all(isinstance(t, str) for t in targets))):
            raise ValueError("targets must be a list of names, \"all\" or \"detected\"")
        scope = params.get("scope", "global")
        skills = params.get("skills") or []
        if not isinstance(skills, list) or not all(isinstance(x, str) for x in skills):
            raise ValueError("skills must be a list of names")
        return targets, scope, skills

    async def prompts_status(self, params: dict) -> Any:
        """Each target's prompt files (installed, outdated, modified,
        absent), the user's skills, and ``notice`` ("your prompts are
        outdated") or null. Params: targets? (default all), scope?."""
        from lazyagent import prompts

        targets, scope, _ = self._prompts_args(params)
        env = self._prompts_env()

        def read() -> dict[str, Any]:
            return prompts.status(env, targets or "all", scope) | {"notice": prompts.notice(env)}

        return await asyncio.to_thread(read)

    async def prompts_plan(self, params: dict) -> Any:
        """What install or uninstall would change, file by file, with each
        diff and the shas prompts_apply checks. Writes nothing. Params:
        action (install | uninstall), targets? (default: the detected
        CLIs), scope?, skills? (install: add a line to these)."""
        from lazyagent import prompts

        targets, scope, skills = self._prompts_args(params)
        action = params.get("action", "install")
        env = self._prompts_env()

        def make() -> list[dict[str, Any]]:
            return [c.to_json() for c in prompts.plan(env, action, targets, scope, skills)]

        return {"version": env.version, "action": action, "changes": await asyncio.to_thread(make)}

    async def prompts_apply(self, params: dict) -> Any:
        """Write one file the user approved in prompts_plan. Params: id,
        action, base_sha, new_sha (from the plan; refused when the file
        changed since), follow_symlinks?, force? (a hand-edited block). A
        backup is saved first. The user's only."""
        from lazyagent import prompts

        self._user_only(params, "prompts_apply")
        for name in ("id", "action", "base_sha", "new_sha"):
            if not isinstance(params.get(name), str) or not params[name]:
                raise ValueError(f"{name} is required (from prompts_plan)")
        env = self._prompts_env()
        return await asyncio.to_thread(
            prompts.apply, env, params["id"], params["action"], params["base_sha"],
            params["new_sha"], follow_symlinks=params.get("follow_symlinks") is True,
            force=params.get("force") is True)

    async def actionables_list(self, params: dict) -> Any:
        """The inbox queue (proposal 0013): what needs the user, Now first,
        then Round. Params: repo (only items of that repo's work items),
        include_hidden (also the parked ones), include_held (also the ones
        the orchestrator's pass or hold keeps from the user, held_by set)."""
        repo = params.get("repo")
        if repo is not None and not isinstance(repo, str):
            raise ValueError("repo must be a string")
        include_hidden = params.get("include_hidden", False)
        if type(include_hidden) is not bool:
            raise ValueError("include_hidden must be a boolean")
        include_held = params.get("include_held", False)
        if type(include_held) is not bool:
            raise ValueError("include_held must be a boolean")
        return self._engine.actionables.list(
            repo=repo or None, include_hidden=include_hidden,
            include_held=include_held,
        )

    async def actionables_get(self, params: dict) -> Any:
        """One item of the inbox queue, parked or not. Params: id."""
        return {"item": self._engine.actionables.get(_item_id(params))}

    async def actionables_mark(self, params: dict) -> Any:
        """Dismiss an item's occurrence, park it until a time or an event
        (ci_done, agent_stopped, human_review), unpark it, or undismiss it
        (the dismissed current occurrence comes back, with what the
        dismissal forgot for a while), for every client. Params: id, action,
        until (park only). The user's (no token) or the orchestrator's; a
        worker's token is refused."""
        role, _ = self._caller(params)
        if role == AGENT_BY:
            raise ValueError("Only the user or the orchestrator marks inbox items")
        action = params.get("action")
        if not isinstance(action, str):
            raise ValueError("action must be a string")
        item = self._engine.actionables.mark(
            _item_id(params), action, until=params.get("until"), by=role
        )
        return {"item": item}

    @staticmethod
    def _key(params: dict) -> str:
        key = params.get("key")
        if not isinstance(key, str) or not key:
            raise ValueError("key is required: a work item key (status_list rows)")
        return key

    async def status_gesture(self, params: dict) -> Any:
        """The user's gesture on a work item. Params: key, kind:

        - ``label``: ``ball`` (agent, others, stalled) and an optional short
          ``text``; it holds until the item's facts cross a rule (the PR
          opens, merges or closes, its review changes, CI turns red anew);
        - ``park``: the whole work item, its inbox items too, ``until`` a
          future Unix time, ``tomorrow`` (08:00 local) or an event (ci_done,
          agent_stopped, human_review, change, indefinite), with an optional
          reason (``text``);
        - ``close``: ``how`` (done, dropped), for what the engine cannot see;
        - ``delegate``: pass it to the orchestrator (``to: "orchestrator"``,
          optional ``ttl_s``), or hand the row's delegable items (or only
          ``item``) to the branch's agent in one letter (``to: "agent"``,
          optional ``item``, ``agent_id``, ``text``); ``send_now: true``
          types a letter still waiting for the agent to be free (Send
          anyway);
        - ``clear``: drop the gesture, take back a pass or a hold, and end a
          delegation;
        - ``undo``: take back one thing only, ``what``: ``park`` (the
          gesture it replaced comes back), ``delegate`` (the delegation
          ends; ``delegation_sent`` says whether its line already reached
          the agent) or ``pass`` (the claim; a hold stays).

        ``close`` with ``stop_agents: true`` also stops every agent of the
        item's worktree (their notes kept); the worktree, the branch and
        the PR are left alone. ``fields``, as for status_list: the reply's
        row carries them. ``delegate to: agent`` with ``restore`` (an id)
        or ``spawn`` (spawn_agent's params) starts the agent first (see
        :meth:`_delegate_starting`). The user's only (no token)."""
        role, _ = self._caller(params)
        if role != USER_BY:
            raise ValueError("Only the user makes gestures on work items")
        key = self._key(params)
        kind = params.get("kind")
        fields = row_fields(params)
        engine = self._engine
        claims = engine.claims
        status = engine.status
        claim = None
        delegation = None
        stop_agents = params.get("stop_agents", False)
        if type(stop_agents) is not bool:
            raise ValueError("stop_agents must be a boolean")
        stopped: list[str] = []
        undo: dict[str, Any] | None = None
        if kind == "undo":
            undo = self._undo_gesture(key, params.get("what"))
        elif kind == "delegate" and params.get("to") == "agent" and params.get("send_now"):
            delegation = engine.delegations.send_now(key, by=role)
        elif kind == "delegate" and params.get("to") == "agent" and (
                params.get("restore") is not None or params.get("spawn") is not None):
            delegation = await self._delegate_starting(key, params, role)
        elif kind == "delegate" and params.get("to") == "agent":
            delegation = engine.delegations.delegate(
                key, item_id=params.get("item"), agent_id=params.get("agent_id"),
                text=params.get("text"), by=role,
            )
        elif kind == "delegate":
            to = params.get("to", "orchestrator")
            if to != "orchestrator":
                raise ValueError("to must be 'orchestrator' or 'agent'")
            claim = claims.claim(key, ttl_s=params.get("ttl_s"), by=role)
            # Passing it is the opposite of keeping it.
            if engine.overlay.kept.pop(key, None) is not None:
                engine.overlay.changed()
        elif kind == "keep_for_me":
            if status.row(key) is None:
                raise ValueError(f"No work item {key!r}")
            engine.overlay.kept[key] = {"at": status.clock(), "by": role}
            engine.overlay.changed()
            if claims.get(key) is not None:
                claims.clear(key)
            status.by(key, role)
        elif kind == "clear":
            gesture = engine.overlay.clear_gesture(key)
            kept = engine.overlay.kept.pop(key, None)
            if kept is not None:
                engine.overlay.changed()
            delegated = engine.delegations.clear(key)
            # Unparking an item a feeder holds waiting: until it says
            # something else.
            facts = status.facts(key)
            feeder = facts.feeder if facts is not None else None
            unwaited = feeder is not None and engine.work_items.override_waiting(feeder["url"])
            if claims.get(key) is not None or claims.get_hold(key) is not None:
                claims.clear(key)
            elif gesture is None and kept is None and not delegated and not unwaited \
                    and not engine.overlay.end_handoff(key=key):
                raise ValueError(f"{key} has no gesture and is not with the orchestrator")
            # Taking it back is acting on it: a gone agent's hand-off ends.
            engine.overlay.end_handoff(key=key)
            status.by(key, role)
        elif kind in ("label", "park", "close"):
            row = status.row(key)
            facts = status.facts(key)
            if row is None or facts is None:
                raise ValueError(f"No work item {key!r}")
            if row["ball"] == "done" and engine.overlay.gestures.get(key, {}).get("kind") != "close":
                raise ValueError(f"{key} is done: nothing to {kind}")
            engine.overlay.set_gesture(
                facts,
                kind,
                now=status.clock(),
                ball=params.get("ball"),
                text=params.get("text"),
                until=params.get("until"),
                how=params.get("how"),
                by=role,
            )
            if kind == "close" and claims.get(key) is not None:
                claims.clear(key)
            if kind == "close" and stop_agents and row["worktree_path"]:
                path = row["worktree_path"]
                for agent_id in list(engine.agent_ids(path)):
                    engine.stop_agent(path, agent_id, notes="keep", by=USER_BY)
                    stopped.append(agent_id)
            status.by(key, role)
        else:
            raise ValueError(
                "kind must be one of label, park, close, delegate, keep_for_me, clear, undo"
            )
        status.flush()
        row = status.row(key)
        if row is not None and fields:
            row = with_fields(status, dict(row), fields)
        result = {
            "key": key,
            "claim": claim.to_dict() if claim is not None else claims.get(key),
            "gesture": row["gesture"] if row is not None else None,
            "kept": key in engine.overlay.kept,
            "row": row,
        }
        if delegation is not None:
            result["delegation"] = delegation
        if kind == "close":
            result["stopped"] = stopped
        if undo is not None:
            result.update(undo)
        return result

    async def _delegate_starting(self, key: str, params: dict, role: str) -> dict[str, Any]:
        """``delegate to: agent`` with ``restore`` (a restorable entry's id)
        or ``spawn`` (spawn_agent's params, in the row's worktree): the
        items are read first, since a running agent takes the row out of
        the inbox; the agent starts; the letter waits in the mailbox until
        it is at its prompt."""
        engine = self._engine
        delegations = engine.delegations
        restore, spawn = params.get("restore"), params.get("spawn")
        if restore is not None and spawn is not None:
            raise ValueError("restore or spawn, not both")
        if restore is not None and (not isinstance(restore, str) or not restore):
            raise ValueError("restore must be a restorable agent's id")
        if spawn is not None and not isinstance(spawn, dict):
            raise ValueError("spawn must be an object of spawn_agent params")
        found = delegations.pick(key, params.get("item"))
        path = engine.status.path_of(key)
        if restore is not None:
            result = await engine.restore_agents([restore], env=check_env(params.get("env")))
            started = [r for r in result["restored"] if r.get("worktree_path") == path]
            if not started:
                why = "; ".join(f["reason"] for f in result["failed"]) or "not restored"
                raise ValueError(f"Could not restore the agent: {why}")
            agent_id = started[0]["agent_id"]
        else:
            # An agent of the row's worktree, as the user's own spawn.
            spawn = {k: v for k, v in spawn.items() if k not in ("caller", "kind")}
            agent_id = (await self.spawn_agent({**spawn, "worktree_path": path}))["agent_id"]
        return delegations.delegate(key, agent_id=agent_id, text=params.get("text"), by=role,
                                    found=found)

    def _undo_gesture(self, key: str, what: Any) -> dict[str, Any]:
        """``status_gesture undo``: reverse only ``what`` on ``key``."""
        engine = self._engine
        out: dict[str, Any] = {"undone": what}
        if what == "park":
            engine.overlay.undo_park(key)
        elif what == "delegate":
            d = engine.delegations.get(key)
            if d is None:
                raise ValueError(f"{key} has no delegation to its agent: nothing to undo")
            out["delegation_sent"] = d.get("sent_at") is not None
            engine.delegations.clear(key)
        elif what == "pass":
            engine.claims.take_back(key)
        else:
            raise ValueError("what must be one of park, delegate, pass")
        engine.overlay.add(key, "undo", USER_BY, f"undone: {what}")
        engine.overlay.end_handoff(key=key)
        engine.status.by(key, USER_BY)
        return out

    def _worker(self, params: dict, what: str) -> tuple[str, str, str]:
        """``(worktree_path, agent_id, work item key)`` of a call that must
        come from a worker's token."""
        role, slot = self._caller(params)
        if slot is None:
            raise ValueError(
                f"{what} needs the agent's token: call it from the lazyagent_app "
                "MCP server of an agent lazyagent spawned"
            )
        if role == ORCHESTRATOR_BY:
            raise ValueError(f"{what} is for a worker's own work item, not the orchestrator")
        path, agent_id = slot
        if self._engine.is_reviewer(path, agent_id):
            raise ValueError(f"{what} is for the agent that does the work, not its reviewer")
        key = self._engine.status.key_of(path)
        if key is None:
            raise ValueError(f"No work item for {path}")
        return path, agent_id, key

    def _asking(self, params: dict, what: str) -> tuple[str, str, str | None, str | None]:
        """``(session key or worktree_path, agent_id, work item key,
        orchestrator)`` of who asks the user: an orchestrator's session
        (main, a project or a part: no work item of its own), or a worker
        (no orchestrator)."""
        role, slot = self._caller(params)
        own = hierarchy_mod.MAIN if role == ORCHESTRATOR_BY else self._project_caller(slot)
        if own is not None:
            assert slot is not None
            return slot[0], slot[1], None, own
        path, agent_id, key = self._worker(params, what)
        return path, agent_id, key, None

    def _own_key(self, own: str, key: Any) -> str:
        """Where orchestrator ``own`` puts its brief: ``key``, one of its
        items (a row key or a branch), else on its own (``orch:<id>``)."""
        from lazyagent.engine.status import repo_name

        ref = hierarchy_mod.ref(own)
        if key is None or key == ref:
            return ref
        if not isinstance(key, str) or not key:
            raise ValueError("key must be a work item key")
        status = self._engine.status
        full = f"{repo_name(self._engine)}:{key}"
        if status.path_of(key) is None:
            if status.path_of(full) is None:
                raise ValueError(f"No work item {key!r}: leave key out to ask on your own")
            key = full
        if own != hierarchy_mod.MAIN:
            hierarchy_mod.check_scope(self._engine, own, key, key)
        return key

    async def status_report(self, params: dict) -> Any:
        """An agent reports on its own work item. Params: note (one line),
        ball (agent, others, stalled; optional), needs_user (bool), outward
        (optional ``{kind, ref, text}``: something it did outside the repo,
        added to the item's timeline), until (when the ball lapses: a Unix
        time or a duration such as "45m"; at most 8 h; default 2 h for ball
        agent, none for the others), caller
        (the agent's token). While the ball holds, the agent's ended turn is
        not "agent finished" (it works on in the background). delegation
        (done, cannot): it ends the work a rule of the user's handed it
        (engine/rule_runs.py); cannot needs a note. summary (markdown,
        clipped at 1500 characters) and artifact_url (a link that goes with
        it) or artifact_path (a local .html file instead, copied into the
        state dir: engine/artifact_pages.py): what it did, for the user's
        review of its PR; kept on the item until the next one
        (engine/owner_review.py).

        With the orchestrator's token: only ``note``, what it is doing now
        (``status_list`` ``orchestrator.report``), tied to no work item. A
        project or part orchestrator's the same, shown on Home's
        orchestrator strip (``status_list`` ``orchestrators``)."""
        role, slot = self._caller(params)
        note = params.get("note", "")
        if not isinstance(note, str):
            raise ValueError("note must be a string")
        project = self._project_caller(slot)
        if role == ORCHESTRATOR_BY or project is not None:
            if params.get("needs_user"):
                raise ValueError(
                    "An orchestrator asks the user with a brief, not with needs_user: call "
                    "request_decision (question, 2-4 options, your recommendation, evidence; "
                    "key=<item> when it is about one of your items). It shows on Home and the "
                    "answer comes back to you"
                )
            if params.get("ball") is not None \
                    or params.get("outward") is not None or params.get("until") is not None \
                    or params.get("delegation") is not None \
                    or params.get("summary") is not None:
                raise ValueError(
                    "The orchestrator reports only a note (what it is doing now): ball, "
                    "outward, delegation, summary and until are for a worker's own work item. A choice for the "
                    "user is a brief: request_decision"
                )
            if not note.strip():
                raise ValueError("note is required: what you are doing now, in one line")
            engine = self._engine
            if project is not None:
                report = engine.overlay.report_project(project, note, engine.status.clock())
            else:
                report = engine.overlay.report_orchestrator(note, engine.status.clock())
            return {"key": None, "report": report, "outward": None}
        path, agent_id, key = self._worker(params, "status_report")
        ball = params.get("ball")
        if ball is not None and ball not in overlay_mod.REPORT_BALLS:
            hint = " (use needs_user=true)" if ball == "you" else ""
            raise ValueError(
                f"ball must be one of {', '.join(overlay_mod.REPORT_BALLS)}{hint}"
            )
        needs_user = params.get("needs_user", False)
        if type(needs_user) is not bool:
            raise ValueError("needs_user must be a boolean")
        outward = params.get("outward")
        if outward is not None:
            if not isinstance(outward, dict) or not isinstance(outward.get("kind"), str) \
                    or not outward["kind"].strip():
                raise ValueError("outward must be {kind, ref?, text?} with a kind")
            for name in ("ref", "text"):
                if outward.get(name) is not None and not isinstance(outward[name], str):
                    raise ValueError(f"outward.{name} must be a string")
        ends = params.get("delegation")
        if ends is not None:
            if ends not in ENDS:
                raise ValueError(f"delegation must be one of {', '.join(ENDS)}")
            if ball is not None or needs_user:
                raise ValueError(
                    "delegation ends the work: leave ball and needs_user out (to ask the user "
                    "first, request_decision and end your turn; the work stays yours)")
            if ends == "cannot" and not note.strip():
                raise ValueError("note is required with delegation=\"cannot\": say why")
            self._engine.rule_runs.ending(key, agent_id)  # refused before anything is kept
        summary, artifact_url, page = self._summary(params)
        if not note.strip() and outward is None and ball is None and not needs_user \
                and ends is None and summary is None:
            raise ValueError("Nothing to report: give a note, a ball, needs_user, outward or "
                             "a summary")
        engine = self._engine
        now = engine.status.clock()
        until = overlay_mod.report_until(params.get("until"), now)
        if page is not None:
            # Before anything is kept: a page that cannot be taken refuses it all.
            artifact_url = await asyncio.to_thread(
                artifact_pages.keep, engine.repo_root or "", key, page, now)
            # The agent, its item or its rule's work may have moved meanwhile.
            path, agent_id, key = self._worker(params, "status_report")
            if ends is not None:
                engine.rule_runs.ending(key, agent_id)
        overlay = engine.overlay
        report = None
        if note.strip() or ball is not None or needs_user or ends is not None:
            info = engine.get_agent(path, agent_id)
            report = overlay.report(
                key, path, agent_id,
                note=note, ball=ball, needs_user=needs_user,
                label=info.label if info is not None else "", now=now,
                until=until, turn=engine.status.turn(path, agent_id),
            )
        entry = None
        if outward is not None:
            kind = overlay_mod.one_line(outward["kind"], overlay_mod.OUTWARD_KIND_CHARS)
            text = (outward.get("text") or "").strip()
            entry = overlay.add(
                key, "outward", f"agent:{agent_id}",
                f"{kind}: {text}" if text else kind,
                ref=overlay_mod.one_line(outward.get("ref") or "", overlay_mod.OUTWARD_REF_CHARS)
                or None,
            )
        out = {"key": key, "report": report, "outward": entry}
        if summary is not None:
            out["summary"] = dict(overlay.set_summary(key, agent_id, summary, artifact_url, now))
        if ends is not None:
            rule_id = engine.rule_runs.end_by_agent(
                key, agent_id, ends, overlay_mod.one_line(note, overlay_mod.NOTE_CHARS))
            out["delegation"] = {"rule": rule_id, "outcome": ends}
        engine.status.mark_dirty()
        return out

    @staticmethod
    def _summary(params: dict) -> tuple[str | None, str | None, str | None]:
        """status_report's ``summary``, ``artifact_url`` and
        ``artifact_path``, checked (the file is not read yet)."""
        summary, url = params.get("summary"), params.get("artifact_url")
        page = params.get("artifact_path")
        if summary is not None and not isinstance(summary, str):
            raise ValueError("summary must be a string (markdown)")
        summary = summary if summary and summary.strip() else None
        if page is not None:
            if url:
                raise ValueError("Give artifact_path (a local page) or artifact_url (a hosted "
                                 "one), not both")
            page = artifact_pages.check_path(page)
            if summary is None:
                raise ValueError("artifact_path goes with a summary")
            return summary, None, page
        if not url:
            return summary, None, None
        if not isinstance(url, str) or not url.startswith(("https://", "http://")) \
                or len(url) > overlay_mod.URL_CHARS or url.split() != [url]:
            raise ValueError("artifact_url must be an http(s) link")
        if summary is None:
            raise ValueError("artifact_url goes with a summary")
        return summary, url, None

    @staticmethod
    def _client(params: dict) -> str:
        client = params.get("client", overlay_mod.DEFAULT_CLIENT)
        if not isinstance(client, str) or not client or len(client) > overlay_mod.CLIENT_CHARS:
            raise ValueError("client must be a short string")
        return client

    async def status_seen(self, params: dict) -> Any:
        """The user looked: at one work item (``key``) or at everything (no
        key: "mark all seen"). Params: key?, at? (Unix time, default now),
        client? (whose look, default ``user``)."""
        client = self._client(params)
        key = params.get("key")
        if key is not None and (not isinstance(key, str) or not key):
            raise ValueError("key must be a work item key")
        now = self._engine.status.clock()
        at = params.get("at", now)
        if isinstance(at, bool) or not isinstance(at, (int, float)):
            raise ValueError("at must be a Unix time")
        overlay = self._engine.overlay
        # The first mark on an item never looked at is the desktop's seed
        # (it marks such rows seen on its own, at every start), not a look.
        looked_before = key is not None and overlay.seen_at(key, client) is not None
        seen = overlay.mark_seen(client, key, min(float(at), now))
        if looked_before:
            # A look at the item (opening it, marking it seen) takes a gone
            # agent's hand-off made before it.
            overlay.end_handoff(key=key, seen_at=min(float(at), now))
        self._engine.status.mark_dirty()
        return {"client": client, "seen": seen}

    async def status_timeline(self, params: dict) -> Any:
        """A work item's timeline: facts since the last look at it (or
        ``since``; all of them with neither). Params: key, since?, client?."""
        key = self._key(params)
        client = self._client(params)
        overlay = self._engine.overlay
        seen_at = overlay.seen_at(key, client)
        since = params.get("since", seen_at)
        if since is not None and (isinstance(since, bool) or not isinstance(since, (int, float))):
            raise ValueError("since must be a Unix time")
        return {
            "key": key,
            "since": since,
            "seen_at": seen_at,
            "entries": overlay.entries(key, since),
        }

    async def request_decision(self, params: dict) -> Any:
        """An agent asks the user for a choice that needs reading (a brief).
        Params: question, options [{key, label, consequence?}] (2-4),
        recommendation (an option's key), tried, evidence [{kind: diff |
        log | file | notes | url, ...}] (1-8), reversible (yes, partly, no),
        impact_if_wrong, class? (deep, quick), blocking?, replaces? (one of
        its open briefs), caller (the agent's token). An orchestrator's
        token asks for itself, straight to the user: ``key?`` puts the brief
        on one of its items (decisions.py, "An orchestrator's own brief")."""
        engine = self._engine
        by = own = root = None
        role, _ = self._caller(params)
        old = engine.explainer.rebrief_for_orchestrator(params.get("replaces"))
        if role == ORCHESTRATOR_BY and old is not None:
            # The user asked the orchestrator for a new brief (its agent is
            # not running): it writes it for that agent's work item.
            path, agent_id, key, by = old["worktree_path"], old["agent"], old["key"], "orchestrator"
        else:
            path, agent_id, item, own = self._asking(params, "request_decision")
            if own is not None:
                key = self._own_key(own, params.get("key"))
                root = engine.status.path_of(key) or engine.repo_root
            elif params.get("key") not in (None, item):
                raise ValueError("key is an orchestrator's: your brief is on your own work item")
            else:
                key = item
        alone = own is not None and key == hierarchy_mod.ref(own)
        head = None if alone else await engine.head_sha(root or path)
        record, message = engine.decisions.request(
            params,
            key=key,
            worktree_path=path,
            agent_id=agent_id,
            head=head,
            now=engine.status.clock(),
            by=by,
            own=own,
            root=root,
        )
        engine.status.flush()
        return {"decision": record, "message": message}

    async def decision_withdraw(self, params: dict) -> Any:
        """An agent (or an orchestrator) withdraws one of its open briefs.
        Params: id, caller."""
        path, agent_id, _, _ = self._asking(params, "decision_withdraw")
        record = self._engine.decisions.withdraw(
            _decision_id(params), path, agent_id, self._engine.status.clock()
        )
        self._engine.status.flush()
        return {"decision": record}

    async def decision_get(self, params: dict) -> Any:
        """One brief, in any state. Params: id."""
        return {"decision": self._engine.decisions.get(_decision_id(params))}

    async def decisions_list(self, params: dict) -> Any:
        """Briefs, newest first. Params: key? (one work item), state?."""
        key = params.get("key")
        if key is not None and not isinstance(key, str):
            raise ValueError("key must be a string")
        state = params.get("state")
        if state is not None and not isinstance(state, str):
            raise ValueError("state must be a string")
        return {"decisions": self._engine.decisions.list(key=key, state=state)}

    async def orchestrator_release(self, params: dict) -> Any:
        """The orchestrator ends its pass or hold on a work item. Params:
        key, outcome (``done``, or ``returned``: back to the user's Round with
        the note), note (shown on the row either way), caller (the
        orchestrator's token). An agent's token releases only a hold that
        agent holds (its worker's finished work, claims.py)."""
        role, slot = self._caller(params)
        if role == USER_BY:
            raise ValueError("Only the orchestrator releases its claims (its token)")
        key = self._engine.claims.current(self._key(params))
        holder, holder_path = HOLDER, ""
        if role == AGENT_BY:
            assert slot is not None
            # Claims.release refuses what another holds.
            holder, holder_path = slot_holder(slot)
        outcome = params.get("outcome")
        if not isinstance(outcome, str):
            raise ValueError("outcome must be a string")
        note = params.get("note", "")
        if not isinstance(note, str):
            raise ValueError("note must be a string")
        claim = self._engine.claims.release(
            key, outcome, note, holder=holder, holder_path=holder_path
        )
        self._engine.status.flush()
        if claim is None:
            # Already ended (released, lapsed, or its worktree went): the
            # same release twice is not an error.
            return {"key": key, "outcome": NOTHING_TO_RELEASE, "claim": None}
        if claim.kind == "hold":
            return {"key": key, "outcome": outcome, "claim": None, "hold": claim.to_dict()}
        return {"key": key, "outcome": outcome, "claim": claim.to_dict()}

    async def orchestrator_hold(self, params: dict) -> Any:
        """The orchestrator holds a work item itself while it verifies it or
        waits on a merge: the row reads "orchestrator · <note>" in flight
        and never reaches Round. Params: key, note, ttl_s (default 7200, at
        most 28800), caller (the orchestrator's token). End it with
        orchestrator_release; past ttl_s it goes to the user. An agent's
        token only renews a hold it holds (its worker's finished work): the
        same items stay hidden, nothing more."""
        role, slot = self._caller(params)
        if role == USER_BY:
            raise ValueError("Only the orchestrator holds items (its token)")
        claims = self._engine.claims
        key = claims.current(self._key(params))
        acting = self._project_caller(slot)
        if acting is not None:
            # Phase H2b: a project orchestrator holds its own items.
            hierarchy_mod.check_scope(self._engine, acting, key, key)
            holder, holder_path = slot_holder(slot)
            held = claims.holds.get(key)
            if held is not None and (held.holder, held.holder_path) != (holder, holder_path):
                raise ValueError(
                    f"{key} is held by {held.holder_name}: only it renews it")
            kept = {"by": held.by, "items": held.items, "agent": held.agent} \
                if held is not None else {}
            hold = claims.hold(key, params.get("note"), ttl_s=params.get("ttl_s"),
                               holder=holder, holder_path=holder_path, **kept)
            self._engine.status.flush()
            return {"key": key, "hold": hold.to_dict()}
        if role == AGENT_BY:
            assert slot is not None
            holder, holder_path = slot_holder(slot)
            if not self._agent_holds(key, holder, holder_path):
                raise ValueError(
                    "Only the orchestrator holds items (its token); an agent only renews "
                    "a hold it holds (its worker's finished work)"
                )
            held = claims.holds[key]
            hold = claims.hold(
                key, params.get("note"), ttl_s=params.get("ttl_s"), by=held.by,
                items=held.items, agent=held.agent, holder=holder, holder_path=holder_path,
            )
            self._engine.status.flush()
            return {"key": key, "hold": hold.to_dict()}
        held = claims.holds.get(key)
        if held is not None and held.holder != HOLDER:
            raise ValueError(
                f"{key} is held by {held.holder_name} ({held.holder_path}): only it renews it"
            )
        hold = claims.hold(key, params.get("note"), ttl_s=params.get("ttl_s"))
        self._engine.status.flush()
        return {"key": key, "hold": hold.to_dict()}

    def _agent_holds(self, key: str, holder: str, holder_path: str) -> bool:
        held = self._engine.claims.holds.get(key)
        return held is not None and key not in self._engine.claims.active \
            and (held.holder, held.holder_path) == (holder, holder_path)

    async def decision_answer(self, params: dict) -> Any:
        """Answer a brief. Params: id, choice (an option's key; with no
        options, the answer itself), comment?, reason (the orchestrator's:
        required), caller. The orchestrator's token answers only a brief it
        holds, within its mandate and caps; no token is the user (any open
        brief). The answer reaches the agent when it is idle and is logged
        in its notes (Decisions)."""
        role, slot = self._caller(params)
        acting = self._project_caller(slot)
        if role == AGENT_BY and acting is None:
            raise ValueError("A worker does not answer briefs: the user or the orchestrator does")
        engine = self._engine
        record = await engine.first_responder.answer(
            _decision_id(params),
            params.get("choice"),
            comment=params.get("comment"),
            reason=params.get("reason"),
            by=ORCHESTRATOR_BY if acting is not None else role,
            now=engine.status.clock(),
            orch_id=acting or hierarchy_mod.MAIN,
        )
        engine.status.flush()
        return {"decision": record}

    async def decision_escalate(self, params: dict) -> Any:
        """The orchestrator hands a brief it holds to the user. Params: id,
        note, suggestion? (an option's key), caller (its token)."""
        role, slot = self._caller(params)
        acting = self._project_caller(slot)
        if role != ORCHESTRATOR_BY and acting is None:
            raise ValueError("Only the orchestrator escalates (its token)")
        engine = self._engine
        record = engine.first_responder.escalate(
            _decision_id(params), params.get("note", ""), params.get("suggestion"),
            engine.status.clock(), orch_id=acting or hierarchy_mod.MAIN,
        )
        engine.status.flush()
        return {"decision": record}

    async def decision_revert(self, params: dict) -> Any:
        """The user overrides an orchestrator's answer. Params: id, choice?,
        comment?. The worker is told; the recorded inverses run where safe
        (stop an agent it spawned; reset the branch while unpushed)."""
        role, _ = self._caller(params)
        if role != USER_BY:
            raise ValueError("Only the user reverts the orchestrator's decisions")
        engine = self._engine
        record = await engine.first_responder.revert(
            _decision_id(params), params.get("choice"), params.get("comment"),
            engine.status.clock(),
        )
        engine.status.flush()
        return {"decision": record}

    async def decision_evidence(self, params: dict) -> Any:
        """What one piece of a brief's evidence points at, as text. Params:
        id, index (into brief.evidence). A file at its lines (at the brief's
        commit), a log's lines, a notes section; ``error`` when it cannot be
        read here."""
        return await self._engine.decisions.evidence(_decision_id(params), params.get("index"))

    async def ci_attest(self, params: dict) -> Any:
        """An attestation that a nondeterministic check's red on the head is
        not the branch's (proposal 0014 mechanism B, engine/attest.py).
        Params: check, verdict ("unrelated"), reason, sha (the head),
        base_runs ([{run_id, passed, total, sha?}]), own_runs ([{run_id?,
        passed, total, where?, at?}]), method (range | mean_ci | other),
        caller (a worker's token: its own work item; the orchestrator's:
        ``key``, within its mandate, action ``attest_ci``)."""
        role, slot = self._caller(params)
        engine = self._engine
        acting = self._project_caller(slot)
        if role == ORCHESTRATOR_BY or acting is not None:
            key = params.get("key")
            if not isinstance(key, str) or not key:
                raise ValueError("key is required: the work item you attest for")
            if engine.status.path_of(key) is None:
                from lazyagent.engine.status import repo_name

                if engine.status.path_of(f"{repo_name(engine)}:{key}") is not None:
                    key = f"{repo_name(engine)}:{key}"
            if acting is not None:
                hierarchy_mod.check_scope(engine, acting, key, key)
            orch_id = acting or hierarchy_mod.MAIN
            mandate = engine.first_responder.check_action("attest_ci", key, orch_id)
            assert slot is not None
            out = await engine.attestations.attest(
                params, key=key, actor=ORCHESTRATOR_BY, path=slot[0], agent_id=slot[1])
            engine.first_responder.record_action(
                key, "attest_ci", mandate=mandate, inverse=None,
                text=f"attested {out['name']} unrelated ({out['id']})",
                reason=out["evidence"]["reason"], orch_id=orch_id)
            return out
        path, agent_id, key = self._worker(params, "ci_attest")
        return await engine.attestations.attest(params, key=key, actor=AGENT_BY, path=path,
                                                agent_id=agent_id)

    async def ci_attestation_confirm(self, params: dict) -> Any:
        """Accept or reject a pending attestation (the Confirm item). Params:
        id, accept (bool), comment (Reject: sent to the attesting agent).
        The user's."""
        self._user_only(params, "ci_attestation_confirm")
        return self._engine.attestations.confirm(
            params.get("id"), params.get("accept"), params.get("comment"))

    async def ci_attestation_revoke(self, params: dict) -> Any:
        """Revoke a standing attestation (Why?). Params: id. The user's."""
        self._user_only(params, "ci_attestation_revoke")
        return self._engine.attestations.revoke(params.get("id"))

    async def owner_approve(self, params: dict) -> Any:
        """Record the user's approval of a PR's current head, outside GitHub
        (R3d, engine/owner_approvals.py): ``pr.commits_after_owner_approval``
        counts from it. Params: note (optional), caller (a worker's token:
        its own work item, right after the user said they approve; the
        orchestrator is refused, approval is the owner's); with no token
        (the user's): key (a row key, a branch or ``#<PR number>``), sha
        (the head the user saw: refused when it moved), source (home | cli);
        the item's agent is told (engine/approval_delivery.py). With
        start_agent (true) and sha, that of a row's ``approval_unheard``:
        nothing is approved, an agent is started to hear that approval."""
        role, _ = self._caller(params)
        approvals = self._engine.owner_approvals
        if role == ORCHESTRATOR_BY or self._project_caller(self._caller(params)[1]):
            raise ValueError("owner_approve is the owner's: the orchestrator cannot approve")
        if role == AGENT_BY:
            _, agent_id, key = self._worker(params, "owner_approve")
            return await approvals.approve(key, source="agent", note=params.get("note", ""),
                                           agent_id=agent_id)
        source = params.get("source", "home")
        if source not in ("home", "cli"):
            raise ValueError("source must be home or cli")
        start = params.get("start_agent", False)
        if type(start) is not bool:
            raise ValueError("start_agent must be a boolean")
        if start:
            return approvals.start_agent(self._approval_key(params), params.get("sha"))
        return await approvals.approve(self._approval_key(params), source=source,
                                       sha=params.get("sha"), note=params.get("note", ""))

    async def owner_approval_revoke(self, params: dict) -> Any:
        """Take back the user's approval (Why?, ``lazyagent pr approve
        --revoke``). Params: key (as for owner_approve), sha (only when it is
        still that one), undo (bool: the approval it replaced stands again).
        The user's. An agent that knew of it is told."""
        self._user_only(params, "owner_approval_revoke")
        undo = params.get("undo", False)
        if type(undo) is not bool:
            raise ValueError("undo must be a boolean")
        return self._engine.owner_approvals.revoke(self._approval_key(params),
                                                   sha=params.get("sha"), undo=undo)

    async def owner_seen(self, params: dict) -> Any:
        """The user takes the reviewer's AUTO_OK of a PR's head without a
        review of their own (engine/owner_review.py): an owner approval of
        it, marked ``seen_auto_ok`` with the ``verdict_id``, told to the
        agent as any other. Params: key (as for owner_approve), sha (the
        head the user saw), source (home, the default, or cli). Refused with
        no AUTO_OK for the head, no summary, or the review off. The user's."""
        self._user_only(params, "owner_seen")
        source = params.get("source", "home")
        if source not in ("home", "cli"):
            raise ValueError("source must be home or cli")
        out = await self._engine.owner_review.seen(self._approval_key(params),
                                                   sha=params.get("sha"), source=source)
        self._engine.status.flush()
        return out

    async def review_verdict_report(self, params: dict) -> Any:
        """A reviewer's verdict on the PR of its worktree, about one head
        commit (engine/owner_review.py). Params: pr, head_sha, verdict
        (AUTO_OK, FOCUSED, FULL, NOT_READY), reason, ceiling, gates,
        critical_paths, questions, missing, overrides, audit_path, page_path
        (a local .html file, copied as status_report's artifact_path is; the
        record's page_url), model, caller (the token of a reviewer the engine
        started)."""
        _, slot = self._caller(params)
        if slot is None:
            raise ValueError("review_verdict_report needs the token of a reviewer the engine "
                             "started")
        return {"verdict": await self._engine.owner_review.report(slot, params)}

    async def review_feedback(self, params: dict) -> Any:
        """What the user asked to change after a reviewer's verdict on the
        PR of the caller's own work item, kept with that verdict
        (engine/owner_review.py). Params: text, paths (critical paths of the
        verdict), questions ([{id, changed}]), outside (path[:lines]), caller
        (the token of the agent that does the work)."""
        path, agent_id, key = self._worker(params, "review_feedback")
        return await self._engine.owner_review.feedback(path, agent_id, key, params)

    def _approval_key(self, params: dict) -> str:
        """A live work item key from ``key``: the key itself, a branch, or
        ``#<PR number>``."""
        from lazyagent.engine.status import repo_name

        key = params.get("key")
        if not isinstance(key, str) or not key.strip():
            raise ValueError("key is required: the work item (its key, branch or #<PR number>)")
        key = key.strip()
        engine = self._engine
        status = engine.status
        if status.path_of(key) is not None:
            return key
        full = f"{repo_name(engine)}:{key}"
        if status.path_of(full) is not None:
            return full
        if key.startswith("#") and key[1:].isdigit():
            number = int(key[1:])
            for wt in engine.worktrees:
                pr = engine.get_pr_info(wt.path)
                found = status.key_of(wt.path)
                if pr is not None and pr.number == number and found is not None \
                        and status.path_of(found) is not None:
                    return found
        raise ValueError(f"No work item {key!r} (a row key, a branch or #<PR number>)")

    async def ci_log_summary(self, params: dict) -> Any:
        """The failed-log summary of a work item's red CI on its head
        (``key``), or of one run (``run_id``): the failed jobs, the failing
        step and the last lines of each failed log, trimmed; what a
        delegation of a CI item sends its agent. Params: key | run_id."""
        return await actions.log_summary(self._engine, params.get("key"), params.get("run_id"))

    async def decision_explain_request(self, params: dict) -> Any:
        """The user asks for an explanation of a brief (``id``) or of any
        inbox item's work item (``key``). Params: id | key, question?,
        restore? (true: restore its agent first, when it is not running but
        restorable). Who answers: its agent when alive, else (restore) the
        restored agent, else the orchestrator; refused when none can. The
        user's only."""
        self._user_only(params, "decision_explain_request")
        engine = self._engine
        req = await engine.explainer.request(params, "explain")
        engine.status.flush()
        return {"explain": req}

    async def decision_rebrief_request(self, params: dict) -> Any:
        """The user asks for a new brief instead of an open one. Params: id,
        note?, restore?. Same chain as decision_explain_request; the answer
        is a request_decision with replaces: <id> (the old one closes as
        superseded). The user's only."""
        self._user_only(params, "decision_rebrief_request")
        engine = self._engine
        req = await engine.explainer.request(params, "rebrief")
        engine.status.flush()
        return {"explain": req}

    async def decision_explain(self, params: dict) -> Any:
        """The answer to the user's Explain this. Params: id | key, text (at
        most 10 lines), caller (the owner agent's token or the
        orchestrator's). Only while the user's request is open."""
        role, slot = self._caller(params)
        engine = self._engine
        req = engine.explainer.explain(params, role, slot)
        engine.status.flush()
        message = req.pop("message", None)
        result: dict[str, Any] = {"explain": req}
        if message:
            result["message"] = message
        return result

    def _answers_item(self, params: dict, kinds: tuple[str, ...], what: str,
                      keep: Callable[[Any], bool] = lambda item: True) -> Any:
        """The inbox item a user's answer is for: ``id``, else the work item
        ``key``'s first item of ``kinds``. Shown, parked or dismissed: the
        condition holds."""
        engine = self._engine
        engine.status.flush()
        queue = engine.actionables
        item_id = params.get("id")
        if item_id is not None:
            if not isinstance(item_id, str) or not item_id:
                raise ValueError("id must be an actionable's id")
            item = queue.found(item_id)
            if item is None or item.kind not in kinds or not keep(item):
                raise ValueError(f"No open {what} {item_id!r}: it was answered or it cleared")
            return item
        key = self._key(params) if params.get("key") is not None else None
        if key is None:
            raise ValueError(f"id or key is required: the {what}'s item or its work item")
        found = [i for i in queue.items_of(key, kinds) if keep(i)]
        return found[0] if found else None

    def _live_agent(self, path: str | None, agent_id: str | None) -> Any:
        engine = self._engine
        if not path or agent_id is None or agent_id not in engine.agent_ids(path):
            raise ValueError(f"Agent {agent_id} is gone: nothing to answer")
        session = engine.get_session(path, agent_id)
        if session is None or not session.running:
            raise ValueError(f"Agent {agent_id}'s terminal is not ready")
        return session

    async def approval_answer(self, params: dict) -> Any:
        """The user allows or denies a tool approval from Home. Params: id
        (the ``approval`` item) or key (its work item's first approval),
        allow (bool). The agent must be waiting for an approval with its
        permission prompt on the live screen now; then the prompt's key
        (allow: ``1`` for Claude Code, ``y`` for Codex; deny: Esc) is written
        to its terminal. The user's only: no token."""
        role, _ = self._caller(params)
        if role != USER_BY:
            raise ValueError("Tool approvals are the user's to answer")
        allow = params.get("allow")
        if type(allow) is not bool:
            raise ValueError("allow must be a boolean")
        engine = self._engine
        item = self._answers_item(params, ("approval",), "approval")
        if item is None:
            raise ValueError(f"No open approval on {params.get('key')}")
        path, agent_id = item.worktree_path, item.agent_id
        session = self._live_agent(path, agent_id)
        state = engine.agent_states(path).get(agent_id)
        if state is None or state.status != AgentStatus.WAITING_FOR_APPROVAL:
            raise ValueError(f"Agent {agent_id} is not waiting for an approval now")
        await session.catch_up()
        keys = approvals.prompt_keys(session.screen_text())
        if keys is None:
            raise ValueError(
                f"The permission prompt is not on agent {agent_id}'s screen: open its "
                "terminal (o)"
            )
        sent = "allow" if allow else "deny"
        engine.write_input(session, keys[sent])
        engine.status.input_sent(path, agent_id)
        key = item.work_item
        if key is not None:
            what = "approved" if allow else "denied"
            engine.overlay.add(key, "approval", USER_BY,
                               f"{what}: {item.detail or item.state}", ref=item.id)
            engine.status.by(key, USER_BY)
        engine.status.mark_dirty()
        return {"id": item.id, "key": key, "agent_id": agent_id, "allow": allow, "sent": sent}

    async def question_answer(self, params: dict) -> Any:
        """The user answers an agent's free-text question from Home. Params:
        id (the ``question`` item, or a routed question's ``decision``
        item) or key (its work item's first question), text (one paragraph,
        at most 2000 characters). An open question record is answered as a
        decision (decision_answer's path); otherwise the text goes to the
        agent through the mailbox, once its turn is over (a worker at its
        question is). The user's only: no token."""
        role, _ = self._caller(params)
        if role != USER_BY:
            raise ValueError("Questions are the user's to answer")
        text = params.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("text is required: the answer")
        text = overlay_mod.one_line(text, QUESTION_TEXT_CHARS)
        engine = self._engine
        records = engine.overlay.decisions

        def question_record(item: Any) -> bool:
            if item.kind != "decision":
                return True
            record = records.get(item.decision_id or "")
            return bool(record) and record.get("source") == "question" \
                and record["state"] == "open"

        item = self._answers_item(params, ("question", "decision"), "question", question_record)
        if item is not None:
            key, path, agent_id = item.work_item, item.worktree_path, item.agent_id
        else:
            # Routed to the orchestrator: a record with no inbox item.
            key = params["key"]
            held = sorted((r for r in records.values() if r["key"] == key
                           and r.get("source") == "question" and r["state"] == "open"),
                          key=lambda r: r["created_at"])
            if not held:
                raise ValueError(f"No open question on {key}")
            path, agent_id = held[0]["worktree_path"], held[0]["agent"]
        record = next((r for r in records.values()
                       if (r["worktree_path"], r["agent"]) == (path, agent_id)
                       and r.get("source") == "question" and r["state"] == "open"), None)
        now = engine.status.clock()
        if record is not None:
            answered = await engine.first_responder.answer(
                record["id"], text, by=USER_BY, now=now
            )
            engine.status.flush()
            return {"key": key, "agent_id": agent_id, "queued": True, "decision": answered}
        self._live_agent(path, agent_id)
        mailbox = engine.first_responder.mailbox
        tag = f"question:{path}/{agent_id}"
        mailbox.drop(tag)
        mailbox.post((path, agent_id), text, tag=tag)
        if key is not None:
            engine.overlay.add(key, "decision", USER_BY, f"answered: {clip_words(text, 8)}",
                               ref=item.id if item is not None else None)
            engine.status.by(key, USER_BY)
        mailbox.flush()
        engine.status.mark_dirty()
        return {"key": key, "agent_id": agent_id, "queued": True, "decision": None}

    async def orchestrator_actions(self, params: dict) -> Any:
        """What the orchestrator did: its actions, decisions and delegations
        on work items since ``since`` (default: local midnight today),
        newest first, with the decision the user can still revert. The
        user's or the orchestrator's."""
        role, _ = self._caller(params)
        if role == AGENT_BY:
            raise ValueError("orchestrator_actions is the user's or the orchestrator's")
        since = params.get("since")
        if since is not None and (isinstance(since, bool) or not isinstance(since, (int, float))):
            raise ValueError("since must be a Unix time")
        engine = self._engine
        return {"actions": engine.first_responder.actions(since)}

    def _user_only(self, params: dict, what: str) -> None:
        role, _ = self._caller(params)
        if role != USER_BY:
            raise ValueError(f"{what} is the user's (a client with no token)")

    async def presence_report(self, params: dict) -> Any:
        """A client saw user input. Params: input_at (Unix seconds)."""
        self._user_only(params, "presence_report")
        engine = self._engine
        now = engine.status.clock()
        presence = engine.first_responder.presence
        presence.report(params.get("input_at"), now)
        return {"presence": presence.to_dict(now)}

    async def presence_set(self, params: dict) -> Any:
        """The user's presence override. Params: mode (auto, present, away)."""
        self._user_only(params, "presence_set")
        engine = self._engine
        presence = engine.first_responder.presence
        presence.set(params.get("mode"))
        now = engine.status.clock()
        engine.status.mark_dirty()
        return {"presence": presence.to_dict(now)}

    def _repo(self, params: dict) -> str:
        from lazyagent.engine.status import repo_name

        engine = self._engine
        repo = params.get("repo")
        root = engine.repo_root
        if not root:
            raise ValueError("The engine has no repo")
        if repo is not None and repo not in (repo_name(engine), root):
            raise ValueError(f"This engine serves {repo_name(engine)} ({root}), not {repo!r}")
        return root

    async def inbox_config_get(self, params: dict) -> Any:
        """The repo's auto-delegation settings ([inbox] in .lazyagent.toml).
        Params: repo? (its name or root)."""
        from lazyagent.engine.status import repo_name

        from lazyagent.config import load_config

        root = self._repo(params)
        # The file is the source of truth.
        inbox = (await asyncio.to_thread(load_config, root)).inbox
        return {
            "repo": repo_name(self._engine),
            "auto_delegate": list(inbox.auto_delegate),
            "auto_delegate_target": inbox.auto_delegate_target,
            "auto_delegate_skip_checks": list(inbox.auto_delegate_skip_checks),
        }

    async def inbox_config_set(self, params: dict) -> Any:
        """Write the repo's auto-delegation settings in .lazyagent.toml
        (the file stays the source of truth; other content is kept).
        Params: repo?, auto_delegate (kinds, and rule:<id>), auto_delegate_target (owner,
        orchestrator), auto_delegate_skip_checks? (check names or globs;
        left out, the file's stay). The user's only."""
        from lazyagent.config import write_inbox_config
        from lazyagent.engine.autodelegate import KINDS, TARGETS, is_kind

        self._user_only(params, "inbox_config_set")
        root = self._repo(params)
        inbox = self._engine.config.inbox
        kinds = params.get("auto_delegate", inbox.auto_delegate)
        if not isinstance(kinds, list) or any(not is_kind(k) for k in kinds):
            raise ValueError(
                f"auto_delegate must be a list of {', '.join(KINDS)}, or rule:<id> for a rule "
                "of yours with [rule.delegate]")
        target = params.get("auto_delegate_target", inbox.auto_delegate_target)
        if target not in TARGETS:
            raise ValueError(f"auto_delegate_target must be one of {', '.join(TARGETS)}")
        skip = params.get("auto_delegate_skip_checks")
        if skip is not None:
            if not isinstance(skip, list) or any(
                not isinstance(p, str) or not p.strip() for p in skip
            ):
                raise ValueError("auto_delegate_skip_checks must be a list of check names or globs")
            skip = list(dict.fromkeys(p.strip() for p in skip))
        kinds = list(dict.fromkeys(kinds))
        await asyncio.to_thread(write_inbox_config, root, kinds, target, skip)
        self._engine.load_config()
        self._engine.status.mark_dirty()
        return await self.inbox_config_get({"repo": root})

    async def settings_get(self, params: dict) -> Any:
        """The Settings page's settings (config.SETTINGS): each one as the
        global config.toml and the repo's .lazyagent.toml have it, and the
        one in force with its source. Params: repo? (its name or root)."""
        from lazyagent.config import SETTING_SCOPES, SETTINGS, read_setting, setting_path
        from lazyagent.engine.status import repo_name

        root = self._repo(params)

        def read() -> list[dict]:
            return [read_setting(root, key) for key in SETTINGS]

        return {
            "repo": repo_name(self._engine),
            "files": {scope: str(setting_path(root, scope)) for scope in SETTING_SCOPES},
            "settings": await asyncio.to_thread(read),
        }

    async def settings_set(self, params: dict) -> Any:
        """Write one setting in the global config.toml or the repo's
        .lazyagent.toml (comments and other keys kept; the global file is
        created when missing), and apply it now. Params: repo?, key, scope
        (global, repo), value (null: remove it from that file). The
        user's only."""
        from lazyagent.config import write_setting

        self._user_only(params, "settings_set")
        root = self._repo(params)
        if "value" not in params:
            raise ValueError("value is required (null removes the setting)")
        await asyncio.to_thread(
            write_setting, root, params.get("key"), params["value"], params.get("scope")
        )
        self._engine.load_config()
        self._engine.status.mark_dirty()
        return await self.settings_get({"repo": root})

    async def work_items_upsert(self, params: dict) -> Any:
        """A feeder (a planner, a script) creates or replaces a work item,
        one per URL. Params: url, title, source, priority (high, medium,
        low; default medium), ticket? (links it to the branch with that
        ticket key), branch?, project? {id, title, policy?
        {continue_while_review}}, depends_on? [url], waiting? {reason?,
        until?} (parks its row; left out, it clears), expires_at? (Unix
        time), facts? {"tracker.qa"?, "tracker.status"?} (tracker facts for
        the rules; an adapter's win). Optional fields left out go back to
        their defaults."""
        engine = self._engine
        self._caller(params)
        record, created = engine.work_items.upsert(params, engine.status.clock())
        rows = engine.status.flush()
        key = next((r["key"] for r in rows.values()
                    if (r.get("feeder") or {}).get("url") == record["url"]), None)
        return {"item": record, "created": created, "key": key}

    async def work_items_close(self, params: dict) -> Any:
        """A feeder is done with a work item (it was finished or dropped
        upstream). Params: url. Closing an unknown URL is not an error
        (``closed: false``)."""
        engine = self._engine
        self._caller(params)
        record = engine.work_items.close(params.get("url"))
        engine.status.flush()
        return {"url": params["url"].strip(), "closed": record is not None, "item": record}

    async def list_agents(self, params: dict) -> Any:
        """List the agents in a worktree. Params: worktree_path.

        Returns ``{worktree_path, agents: [{agent_id, label, status,
        confidence, detail}]}``.
        """
        worktree_path = params.get("worktree_path", "")
        if not worktree_path:
            raise ValueError("worktree_path is required")

        return {
            "worktree_path": worktree_path,
            "agents": self._engine.agents_payload(worktree_path),
        }


def _model_result(info: Any) -> dict[str, Any]:
    """What a spawned agent runs on: ``model`` (absent: the CLI's
    default), and ``clamped_from`` / ``model_note`` when set (agent_models.ModelChoice)."""
    out: dict[str, Any] = {}
    for name in ("model", "clamped_from", "model_note"):
        value = getattr(info, name, None)
        if value:
            out[name] = value
    return out


def resolve_agent_id(
    available: list[str], agent_id: str | None, *, what: str = "agent"
) -> str:
    """Resolve an optional agent id against the available ids.

    Back-compatible rule: an explicit id must exist; if omitted and there
    is exactly one agent, address it; otherwise fail with a list so the
    caller disambiguates.
    """
    if agent_id:
        if agent_id not in available:
            raise ValueError(
                f"No {what} {agent_id!r} in this worktree. Available: {available}"
            )
        return agent_id
    if len(available) == 1:
        return available[0]
    if not available:
        raise ValueError(f"No running {what} in this worktree")
    raise ValueError(
        f"Multiple agents in this worktree; specify agent_id. Available: {available}"
    )
