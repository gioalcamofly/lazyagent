"""Project orchestrators as sessions (proposal 0015, phase H2a).

``orchestrator_create`` (the user, or main's token) makes a **project
orchestrator**: a record in the hierarchy (:mod:`~lazyagent.engine.hierarchy`),
a **project folder** that is its working directory, and a lazyagent session
that runs there with the repo as an extra directory. A **real project** (an
epic and a base branch) also gets its **integration worktree** (on the base
branch, owned by the project); a **pseudo project** ("bugs", "misc") gets a
dedicated worktree for its worker instead. In either, with ``[hierarchy]
project_worker`` (on by default), one **long-lived project worker** starts:
the orchestrator sends it small changes (``send_agent_input`` or
``SendMessage``) instead of spawning a worker per change, and its finished
turns are held for the orchestrator (holder ``orch:<id>``).

The folder (``<projects_dir>/<repo>/<id>/``; ``projects_dir`` defaults to the
engine's state dir, so private briefs never land in the repo)::

    MANDATE.md   what the orchestrator may decide: rendered by the engine
                 above the owner's section (small_changes: commit | pr, ...),
                 which the engine never rewrites
    BRIEF.md     real projects: the brief (goal, scope, acceptance)
    PLAN.md      the task table, the orchestrator's
    NOTES.md     its decisions and doubts
    AGENTS.md    how to orchestrate this project; CLAUDE.md links to it

The engine writes only MANDATE.md's rendered part, and the other files when
they are missing: an orchestrator (or the user) owns them afterwards.

**Orchestrators never edit the repo** (decided by the owner): the prompt and
MANDATE.md say so; nothing enforces it beyond that (no Edit/Write deny).

**Small changes in ``pr`` mode, and every pseudo-project change.** Phase H2
checked whether a PR whose branch no worktree has checked out keeps its Home
row (CI, review, owner): it does not (rows come from worktrees and from
review requests made to the user), so the worker uses the proposal's
fallback: one short-lived worktree per open small PR, owned by the project,
removed once the PR is merged or closed.
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from lazyagent.agent_providers import PERMISSION_BYPASS
from lazyagent.engine import hierarchy as hierarchy_mod
from lazyagent.engine.hierarchy import (
    MAIN,
    PROJECT_WORKER,
    SMALL_CHANGES,
    HierarchyError,
    Orchestrator,
)
from lazyagent.engine.runtime import state_dir
from lazyagent.engine.types import ORCHESTRATOR_KIND
from lazyagent.models import default_base

if TYPE_CHECKING:
    from lazyagent.engine.engine import Engine

log = logging.getLogger(__name__)

OWNER_SECTION = "## Owner's section"
MANDATE_HEADER = (
    "<!-- lazyagent renders everything above the owner's section from the config "
    "and the create dialog, and rewrites it: do not edit it. The owner's section "
    "(the last heading) is the owner's and is never rewritten. -->"
)
SLUG_MAX = 40
TO_DEFAULT_MAX = 200
BRIEF_MAX = 20_000
INSTRUCTION_MAX = 4_000


def projects_root(engine: Engine) -> Path:
    """``[hierarchy] projects_dir`` (``~`` expanded), else the state dir's
    ``projects/``; the repo's folders are under ``<root>/<repo>/``."""
    config = getattr(engine.config, "hierarchy", None)
    configured = getattr(config, "projects_dir", "") or ""
    root = Path(os.path.expanduser(configured)) if configured else state_dir() / "projects"
    return root / Path(engine.repo_root.rstrip("/")).name


def slug(text: str) -> str:
    """An orchestrator id from a title: ``Billing rework`` → ``billing-rework``."""
    out = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:SLUG_MAX].strip("-")
    return out or "project"


# --- The folder ---


def render_mandate(engine: Engine, record: Orchestrator, owner: str) -> str:
    """MANDATE.md: the rendered rules, then ``owner`` (the owner's section,
    its heading included)."""
    caps = engine.config.orchestrator
    share = hierarchy_mod.shares(engine, record.id)
    escalation = "main" if engine.config.hierarchy.escalate_via_main else "the user"
    window = engine.config.hierarchy.escalate_after_min.get("project", 10)
    repo = engine.repo_root
    if record.kind == "project":
        what = (f"real project: epic {record.epic or '(none)'}, base branch "
                f"`{record.base_branch}`")
    else:
        what = "pseudo project: no epic, no base branch; PRs target the default branch"
    worker = (f"the long-lived project worker in `{record.worker_path}`"
              if record.worker_path else "no long-lived worker (spawn one per small change)")
    lines = [
        MANDATE_HEADER,
        "",
        f"# Mandate: {record.title} (orch:{record.id})",
        "",
        f"- Level: project, under main. Kind: {what}.",
        f"- Folder (your working directory): `{record.folder}`.",
        f"- Repository: `{repo}` (read it; never edit it).",
        f"- Small changes: {worker}.",
        "",
        "## Rules (from the config)",
        "",
        "- **You never edit the repository**: no file in any worktree, on any branch, "
        "docs and config included. Workers make every change, in a worktree. You write "
        "only this folder's files: PLAN.md, NOTES.md and the owner's section of this "
        "file (only when the owner asks).",
        "- **Never alone** (the user's, always): merging to the default branch, "
        "publishing, force-pushing a shared branch, deleting unpushed work, closing or "
        "reopening a PR.",
        "- Merging a task PR into the project's base branch: propose it to the owner; "
        "never alone.",
        f"- Spawns: this project's share, at most {share['max_concurrent_agents']} agents "
        f"at once in its worktrees and {share['max_spawns_per_day']} spawns a day (the "
        "project worker counts as one), within the engine's caps ([orchestrator] "
        f"max_concurrent_agents = {caps.max_concurrent_agents}, max_spawns_per_day = "
        f"{caps.max_spawns_per_day}, shared with every orchestrator). A spawn past a cap "
        "is refused and says which. Pick each worker's model (`model`, clamped to "
        "the ceiling): the lowest tier for mechanical work, the middle for normal tasks, "
        "the ceiling for design-heavy or cross-cutting ones.",
        "- Scope: you act only on this project's items, worktrees and agents (the engine "
        "refuses the others). You never remove a worktree: a worker removes its own.",
        "- Briefs and questions of your workers come to you first. Answer one "
        "(`decision_answer`, with a reason) only within this mandate and the engine's "
        "rules: never a `reversible: no` one, only reversible or partly reversible ones "
        "while the user is away, only quick reversible ones while present. Anything else: "
        f"`decision_escalate` (it goes to {escalation}). One you leave longer than "
        f"{window} min climbs on its own.",
        "- Small changes go to the project worker, never to a fresh spawn; spawn a "
        "separate worker for large tasks, tasks that run in parallel with the worker's, "
        "and changes that need their own branch (a task PR into the base branch, a "
        "change that goes to the default branch).",
        "- `small_changes` (below) is the owner's choice: you never switch it and never "
        "override it on your own. A per-task override needs the owner's word; write it, "
        "and who asked, on the task's line in PLAN.md.",
        "- Orchestrators: you create none (parts come in a later phase).",
        "- You never merge, publish or delete: propose it to the owner.",
        "",
    ]
    return "\n".join(lines) + "\n" + owner.rstrip() + "\n"


def owner_section(record: Orchestrator, to_default: str = "") -> str:
    """The owner's section at creation: the dialog's values."""
    lines = [OWNER_SECTION, ""]
    if record.kind == "project":
        lines.append(f"small_changes: {record.small_changes or 'commit'}")
        lines.append(f"to_default: {to_default or '(none)'}")
    else:
        lines.append("small_changes: pr   (pseudo project: every change is a PR into "
                     "the default branch)")
    lines += ["", "(The owner's notes on this project's mandate.)"]
    return "\n".join(lines) + "\n"


def split_owner_section(text: str) -> str | None:
    """The owner's section of an existing MANDATE.md: from its heading (a
    line of its own) to the end."""
    match = re.search(rf"^{re.escape(OWNER_SECTION)}[ \t]*$", text, re.MULTILINE)
    return text[match.start():] if match else None


def write_mandate(engine: Engine, record: Orchestrator, to_default: str = "") -> Path:
    """(Re)render MANDATE.md, keeping the owner's section that is there."""
    path = Path(record.folder or "") / "MANDATE.md"
    owner = None
    try:
        owner = split_owner_section(path.read_text(encoding="utf-8"))
    except OSError:
        pass
    path.write_text(render_mandate(engine, record, owner or owner_section(record, to_default)),
                    encoding="utf-8")
    return path


def _write_new(path: Path, text: str) -> None:
    """Write ``path`` unless it exists (the folder's files are not ours)."""
    if not path.exists():
        path.write_text(text, encoding="utf-8")


def write_folder(engine: Engine, record: Orchestrator, *, to_default: str = "",
                 brief: str = "") -> Path:
    """Create the project folder and its files (the missing ones)."""
    folder = Path(record.folder or "")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_mandate(engine, record, to_default)
    if record.kind == "project":
        _write_new(folder / "BRIEF.md", (
            f"# {record.title}\n\n"
            f"Epic: {record.epic or '(none)'} · base branch: `{record.base_branch}`\n\n"
            + (brief.strip() + "\n" if brief.strip() else
               "## Goal\n\n## Scope\n\n## Acceptance\n")
        ))
    _write_new(folder / "PLAN.md", (
        f"# Plan: {record.title}\n\n"
        "One line per task. Base: the base branch, or the default branch for changes "
        "that go there.\n\n"
        "| Task | Depends on | Base | Who (worker, project worker) | Commit or PR | State |\n"
        "|---|---|---|---|---|---|\n"
    ))
    _write_new(folder / "NOTES.md", (
        f"# Notes: {record.title}\n\n## Decisions\n\n## Doubts\n\n## Pending\n"
    ))
    _write_new(folder / "AGENTS.md", agents_md(engine, record))
    link = folder / "CLAUDE.md"
    if not link.exists() and not link.is_symlink():
        try:
            link.symlink_to("AGENTS.md")
        except OSError:
            _write_new(link, "See AGENTS.md.\n")
    return folder


def agents_md(engine: Engine, record: Orchestrator) -> str:
    return (
        f"# Orchestrating {record.title}\n\n"
        "You are this project's orchestrator. Read, in this order, when you start or "
        "come back: MANDATE.md (what you may decide), "
        + ("BRIEF.md (the goal), " if record.kind == "project" else "")
        + "PLAN.md (the tasks and their state), NOTES.md (decisions, doubts).\n\n"
        f"- The repository is `{engine.repo_root}`: read it, never edit it.\n"
        "- Keep PLAN.md current: one line per task; mirror the project worker's tasks "
        "there.\n"
        "- Conventions of this project (where things go, how tasks are split): add them "
        "here.\n"
    )


# --- Prompts ---


def project_prompt(engine: Engine, record: Orchestrator) -> str:
    """The project orchestrator's system prompt."""
    worker = ""
    if record.worker_path:
        if record.kind == "project" and (record.small_changes or "commit") == "commit":
            how = "`commit` mode lands a small change as a commit on the base branch"
        else:
            how = "each small change is a PR (one short-lived worktree per open PR)"
        worker = (
            "\n## The project worker\n\n"
            f"One long-lived worker runs in `{record.worker_path}` for small changes. Send "
            "it a small task with `send_agent_input` (worktree_path above) or with "
            "SendMessage to its session; never spawn a new worker for a small change. "
            f"Read the mode in MANDATE.md's owner's section ({how}). Its finished turns "
            "are held for you: verify, then `orchestrator_release`. If it is not running, "
            "`restore_agents` (or spawn it again in that worktree). It counts as one "
            "running agent.\n"
        )
    return (
        f"You are the **project orchestrator** of \"{record.title}\" (orch:{record.id}), "
        "one level under the main lazyagent orchestrator. You plan, spawn workers, "
        "verify their work and hold it; workers make every change.\n\n"
        "## Where you are\n\n"
        f"- Your working directory is the project folder `{record.folder}` "
        "(MANDATE.md, "
        + ("BRIEF.md, " if record.kind == "project" else "")
        + "PLAN.md, NOTES.md, AGENTS.md). Read MANDATE.md first.\n"
        f"- The repository is `{engine.repo_root}`: you may read it; **you never edit "
        "it**, in any worktree or branch, docs and config included. You write only "
        "your folder's files.\n"
        + (f"- Base branch: `{record.base_branch}` (integration worktree "
           f"`{record.worker_path}`). Create task worktrees with "
           f"`create_worktree(base_branch=\"{record.base_branch}\")`, except for "
           "changes MANDATE.md sends to the default branch.\n"
           if record.kind == "project" else
           "- Pseudo project: every PR targets the default branch.\n")
        + "- Worktrees you create and workers you spawn belong to this project; "
        "their finished turns are held for you.\n"
        "- Use lazyagent's MCP tools (status_list, orchestrator_list, create_worktree, "
        "spawn_agent with `model`, send_agent_input, orchestrator_hold / "
        "orchestrator_release, decision_answer / decision_escalate, hierarchy_move "
        "between this project and its parts). Briefs and "
        "questions of your workers come to you first: answer within MANDATE.md, else "
        "escalate (one hop: main, then the user). You act only on this project's "
        "items, worktrees and agents; answer the user in your terminal.\n"
        + worker
    )


def worker_instruction(record: Orchestrator) -> str:
    """The project worker's first prompt."""
    if record.kind == "project":
        base = record.base_branch
        pr_steps = (
            f"`pr`: for each small change call create_worktree(branch=\"{base}--<slug>\", "
            f"base_branch=\"{base}\"), make the change in that new worktree, commit, push "
            f"and open a PR into `{base}`; review fixes go there too; once the PR is merged "
            "or closed, remove_worktree it. Never leave a small PR's branch only checked "
            "out here: its Home row comes from its worktree."
        )
        modes = (
            f"Read the mode in the owner's section of `{record.folder}/MANDATE.md`, before "
            f"each task: `commit`: commit the change on `{base}` here and push it (it is "
            f"reviewed in the project's final PR); {pr_steps} A task may say \"as a PR\" "
            "or \"as a commit\" when the owner asked: follow it. Never switch the mode "
            "yourself."
        )
        where = f"the project's integration worktree, on its base branch `{base}`"
    else:
        modes = (
            "Every small change is a PR into the default branch: for each one call "
            "create_worktree(branch=\"<slug>\") (from the default branch), make the change "
            "there, commit, push and open the PR; review fixes go there too; once the PR "
            "is merged or closed, remove_worktree it."
        )
        where = "this worktree, your home between tasks"
    return (
        f"You are the long-lived worker of the project \"{record.title}\" "
        f"(orch:{record.id}). You run in {where}. You take small changes, one at a time, "
        "from the project orchestrator (and base syncs and base merges, for a real "
        f"project). {modes} Keep one line per task in your session notes (what, commit "
        "or PR, state). Stay on this worktree's branch between tasks. Now say you are "
        "ready, in one line, and wait for the first task."
    )


def first_instruction(record: Orchestrator) -> str:
    return (
        f"You were just created as the orchestrator of \"{record.title}\". Read "
        "MANDATE.md"
        + (" and BRIEF.md" if record.kind == "project" else "")
        + ", then wait for the user's or main's first request."
    )


# --- orchestrator_create ---


def _text(params: dict, name: str, limit: int, default: str = "") -> str:
    value = params.get(name, default)
    if value is None:
        return default
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    if len(value) > limit:
        raise ValueError(f"{name} is at most {limit} characters")
    return value.strip()


# The desktop create dialog's names for the same params.
ALIASES = {"from": "base_from", "default_branch_changes": "to_default"}
LIMIT_ALIASES = {"parts": "max_parts", "agents": "max_concurrent_agents",
                 "spawns_per_day": "max_spawns_per_day"}


def check_limits(engine: Engine, limits: Any) -> dict[str, int] | None:
    """orchestrator_create's ``limits``: the project's own caps, each a
    non-negative int no higher than the config's (``[hierarchy.shares]``,
    ``max_parts_per_project``): a project's limits only lower them. A value
    equal to the config's is not kept (the project follows the config).
    The desktop dialog's names (``parts``, ``agents``, ``spawns_per_day``)
    are accepted."""
    if limits is None:
        return None
    if not isinstance(limits, dict):
        raise ValueError("limits must be an object")
    config = engine.config.hierarchy
    ceilings = {
        "max_concurrent_agents": (config.share_max_concurrent_agents,
                                  "[hierarchy.shares] max_concurrent_agents"),
        "max_spawns_per_day": (config.share_max_spawns_per_day,
                               "[hierarchy.shares] max_spawns_per_day"),
        "max_parts": (config.max_parts_per_project, "[hierarchy] max_parts_per_project"),
    }
    out: dict[str, int] = {}
    for given, value in limits.items():
        name = LIMIT_ALIASES.get(given, given)
        if name in out:
            raise ValueError(f"limits: {given} and {name} are the same limit: give one")
        if name not in ceilings:
            raise ValueError(f"limits: unknown {name!r} (one of {', '.join(ceilings)})")
        if type(value) is not int or value < 0:
            raise ValueError(f"limits.{given} must be a non-negative integer")
        ceiling, where = ceilings[name]
        if ceiling and value > ceiling:
            raise ValueError(f"limits.{given} = {value} is over {where} = {ceiling}: a "
                             "project's limits only lower the config's")
        if ceiling and value == ceiling:
            # The config's own value: the project follows the config.
            continue
        out[name] = value
    return out or None


def check_params(engine: Engine, params: dict) -> dict[str, Any]:
    """Validate orchestrator_create's params; returns them normalized."""
    params = dict(params)
    for alias, name in ALIASES.items():
        if alias in params:
            if params.get(name) not in (None, params[alias]):
                raise ValueError(f"{alias} and {name} are the same param: give one")
            params[name] = params.pop(alias)
    integration = params.get("integration_worktree", True)
    if not isinstance(integration, bool):
        raise ValueError("integration_worktree must be a boolean")
    limits = check_limits(engine, params.get("limits"))
    level = params.get("level", "project")
    if level == "part":
        raise ValueError("Part orchestrators come in a later phase: create a project")
    if level != "project":
        raise ValueError("level must be 'project'")
    parent = params.get("parent") or MAIN
    if not isinstance(parent, str) or (hierarchy_mod.parse_ref(parent) or parent) != MAIN:
        raise ValueError("a project goes under main (parent orch:main)")
    title = _text(params, "title", hierarchy_mod.TITLE_MAX)
    if not title:
        raise ValueError("title is required")
    orch_id = _text(params, "id", hierarchy_mod.ID_MAX) or slug(title)
    hierarchy_mod._check_id(orch_id)
    if "." in orch_id:
        raise ValueError("a project id has no '.' (parts are <project>.<part>)")
    epic = _text(params, "epic", 300) or None
    base_branch = _text(params, "base_branch", 200) or None
    kind = params.get("kind") or ("project" if base_branch or epic else "pseudo")
    if kind not in hierarchy_mod.KINDS:
        raise ValueError("kind must be 'project' or 'pseudo'")
    small = params.get("small_changes")
    if kind == "project":
        base_branch = base_branch or orch_id
        small = small or "commit"
        if small not in SMALL_CHANGES:
            raise ValueError("small_changes must be 'commit' or 'pr'")
    elif small is not None or base_branch or epic:
        raise ValueError("a pseudo project has no epic, base_branch or small_changes")
    if not integration and kind == "project":
        # No integration worktree: no long-lived worker in it either.
        params["project_worker"] = False
    worker = params.get("project_worker")
    if worker is None:
        worker = engine.config.hierarchy.project_worker
    if not isinstance(worker, bool):
        raise ValueError("project_worker must be a boolean")
    for name in ("model", "worker_model"):
        value = params.get(name)
        if value is not None and not isinstance(value, str):
            raise ValueError(f"{name} must be a string")
        if value is not None:
            # An unknown alias is refused before anything is created.
            engine.model_choice(engine.config.agent.provider, value)
    return {
        "id": orch_id,
        "title": title,
        "kind": kind,
        "epic": epic,
        "base_branch": base_branch,
        "base_from": _text(params, "base_from", 200) or None,
        "small_changes": small if kind == "project" else None,
        "to_default": _text(params, "to_default", TO_DEFAULT_MAX),
        "brief": _text(params, "brief", BRIEF_MAX),
        "instruction": _text(params, "instruction", INSTRUCTION_MAX) or None,
        "model": params.get("model"),
        "worker_model": params.get("worker_model"),
        "project_worker": worker,
        "integration_worktree": integration if kind == "project" else False,
        "limits": limits,
    }


async def _worktree(engine: Engine, branch: str, base: str | None) -> tuple[str, bool]:
    """A worktree on ``branch``: the one that has it checked out, else a new
    one from ``base``. Returns ``(path, created)``."""
    for wt in engine.worktrees:
        if wt.branch == branch and not wt.is_bare:
            if wt.is_main:
                raise ValueError(
                    f"{branch} is checked out in the main checkout: check another branch "
                    "out there first"
                )
            return wt.path, False
    created = await engine.create_worktree(branch, base)
    return created.path, True


async def create(engine: Engine, params: dict, *, by: str,
                 caps: Any = None) -> dict[str, Any]:
    """orchestrator_create: see the module doc. ``by`` is the caller (``user``
    or ``orchestrator``, main's token); ``caps`` (main's calls) takes the
    project worker's spawn from the spawn caps."""
    if not hierarchy_mod.enabled(engine):
        raise ValueError("Project orchestrators need [hierarchy] enabled in .lazyagent.toml")
    p = check_params(engine, params)
    hierarchy = engine.hierarchy
    if hierarchy.get(p["id"]) is not None:
        raise ValueError(f"orchestrator {p['id']!r} exists")
    try:
        hierarchy.check_create("project", MAIN)
    except HierarchyError as e:
        raise ValueError(str(e)) from None
    from lazyagent.engine.status import repo_name

    folder = projects_root(engine) / p["id"]
    record = hierarchy.create(
        p["id"], level="project", title=p["title"], kind=p["kind"], epic=p["epic"],
        base_branch=p["base_branch"], folder=str(folder), model=p["model"],
        created_by=by, small_changes=p["small_changes"], limits=p["limits"],
    )
    worktree: dict[str, Any] | None = None
    try:
        if p["integration_worktree"]:
            branch = record.base_branch or record.id
            base = p["base_from"] or default_base(engine.config.default_branch,
                                                   engine.worktrees)
            path, made = await _worktree(engine, branch, base)
            worktree = {"path": path, "branch": branch, "role": "integration", "created": made}
        elif p["project_worker"]:
            branch = f"{record.id}-worker"
            path, made = await _worktree(engine, branch, p["base_from"])
            worktree = {"path": path, "branch": branch, "role": "worker", "created": made}
        if worktree is not None:
            key = f"{repo_name(engine)}:{worktree['branch']}"
            worktree["key"] = key
            hierarchy.own(key, record.id, by)
            if p["project_worker"]:
                record = hierarchy.update(record.id, worker_path=worktree["path"])
        write_folder(engine, record, to_default=p["to_default"], brief=p["brief"])
        info = await engine.spawn_agent(
            "", p["instruction"] or first_instruction(record), kind=ORCHESTRATOR_KIND,
            orch_id=record.id, default_permission_mode=PERMISSION_BYPASS,
            model=p["model"],
        )
    except BaseException:
        # Nothing runs for it: the record goes (a worktree it made stays, and
        # is the user's: the error says where).
        if hierarchy.get(record.id) is not None:
            hierarchy.drop(record.id)
        raise
    result: dict[str, Any] = {
        "orchestrator": {**record.to_dict(), "ref": hierarchy_mod.ref(record.id),
                         "path": hierarchy.path_of(record.id)},
        "folder": str(folder),
        "session": {"key": info.worktree_path, "agent_id": info.agent_id,
                    "session_name": info.session_name,
                    **({"model": info.model} if info.model else {})},
        "worktree": worktree,
        "worker": None,
    }
    if p["project_worker"] and worktree is not None:
        try:
            result["worker"] = await start_worker(engine, record, p["worker_model"], caps=caps)
        except (ValueError, OSError) as e:
            # The project lives without it; the orchestrator can spawn it.
            log.warning("project %s: its worker did not start: %s", record.id, e)
            result["worker_error"] = str(e) or type(e).__name__
    from lazyagent.engine.moves import changed

    changed(engine, "created", id=record.id, to=record.parent or MAIN,
            by="orchestrator" if by == "orchestrator" else "user", at=record.created_at)
    engine.status.mark_dirty()
    return result


async def start_worker(engine: Engine, record: Orchestrator, model: str | None = None,
                       *, caps: Any = None) -> dict[str, Any]:
    """Start the project's long-lived worker in its worktree; its finished
    turns are held for the project orchestrator."""
    path = record.worker_path
    if not path or engine.worktree(path) is None:
        raise ValueError(f"project {record.id!r} has no worker worktree")
    reserved = caps.reserve(engine, record.id) if caps is not None else None
    try:
        info = await engine.spawn_agent(
            path, worker_instruction(record), label="Project worker",
            default_permission_mode=PERMISSION_BYPASS, notes_mode="free", model=model,
            orch_id=record.id, role=PROJECT_WORKER,
        )
    except BaseException:
        if caps is not None:
            caps.release(reserved)
        raise
    if caps is not None:
        caps.done(reserved)
    engine.hold_for_project(path, info.agent_id, record.id)
    return {"worktree_path": path, "agent_id": info.agent_id,
            **({"model": info.model} if info.model else {})}
