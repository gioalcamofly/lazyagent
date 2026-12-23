"""The orchestrator hierarchy's store (proposal 0015, phase H1).

The tree is ``orch:main`` (the root, the orchestrator of today), its
**projects** (level 1: a real project with an epic and a base branch, or a
pseudo project such as "bugs") and each project's **parts** (level 2). A
record is :class:`Orchestrator`; its id is a short slug (``billing``,
``billing.api``) and ``orch:<id>`` refers to it.

Every **work item** (``<repo>:<branch>``, ``ext:<url>``) has one **owner**
orchestrator. The owner is stored, not derived, and survives a restart. The
default comes from the creator: a worktree created, or whose first agent was
spawned, by an orchestrator belongs to that orchestrator; by an agent, to the
owner of that agent's own work item; by the user, to main. An item with no
stored owner belongs to the project its feeder names (``project.id``), if
that project exists, else to main: no item is ever without an owner. When a
worktree switches branch, the new one keeps its owner (worktree_owners.py).

The **subtree** of an orchestrator is itself, its descendants, and every
item any of them owns. :meth:`Hierarchy.can_move` applies the move rules
(the proposal's "Moving" table) and the limits (``[hierarchy]
max_projects``, ``max_parts_per_project``); :meth:`Hierarchy.move` changes
the store only and logs the move (re-routing briefs and ending holds come
with ``hierarchy_move`` in a later phase).

**Routing, scope and shares** (phase H2b; the engine's side, below): a
worker's brief or question goes to the nearest running orchestrator on its
item's owner chain (:func:`responders`), and climbs one hop at a time
(:func:`next_hop`: project → main → the user; ``escalate_via_main`` false
skips main) when it escalates, waits past its level's window
(:func:`window_s`) or its holder is gone. A project orchestrator's calls act
only on its own subtree (:func:`check_scope`), and spawns into a project's
items take from its share of the caps (:func:`shares`).

**Parts** (phase H6): a part orchestrator (level 2, ``<project>.<part>``)
is a session under its project, created by the user, main or that project
(engine/projects.py). It owns the worktrees it creates and spawns within its
project's share; it creates no orchestrator and moves nothing; its briefs
climb to its project after ``escalate_after_min.part``. With ``[hierarchy]
part_mode = "subagent"`` (experimental) a part is only a record, a folder
and a Claude subagent file in its project's folder: it has no session, so it
is never alive and its project answers for it (:data:`SUBAGENT`).

Persistence: ``state_dir/hierarchy/<repo-digest>.json`` (:func:`hierarchy_path`),
written atomically on every change and read on first use. Nothing here
touches the disk, the rows or the MCP surface while ``[hierarchy] enabled``
is false (the default): see :func:`owner_fact` and :func:`orchestrator_list`.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from lazyagent.engine.notes import _atomic_write
from lazyagent.engine.runtime import repo_digest, state_dir

if TYPE_CHECKING:
    from lazyagent.engine.engine import Engine

log = logging.getLogger(__name__)

MAIN = "main"
REF_PREFIX = "orch:"
# The registry key of a project or part orchestrator's session (main's is
# registry.ORCHESTRATOR_KEY, as before the hierarchy).
SESSION_PREFIX = "__orch__:"
SMALL_CHANGES = ("commit", "pr")
# The manifest role of a project's long-lived worker for small changes.
PROJECT_WORKER = "project_worker"
# A part's ``mode`` with ``[hierarchy] part_mode = "subagent"`` (phase H6,
# experimental): no session of its own; it runs inside its project's.
SUBAGENT = "subagent"
PART_MODES = ("session", SUBAGENT)
LEVELS = ("main", "project", "part")
KINDS = ("project", "pseudo")
STATES = ("active", "paused", "retired")
USER = "user"

DEFAULT_MAX_PROJECTS = 6
# Project colours: an index into the UIs' fixed palette (each draws its
# own light and dark shades), the lowest one no active project holds, so
# projects side by side never share a colour. Parts take their project's.
PALETTE_SIZE = 8
DEFAULT_MAX_PARTS = 2

RECORD_VERSION = 1
# The moves log keeps the newest ones.
MOVES_KEPT = 500
# An ownership record whose item is gone is forgotten after this long.
FORGET_AFTER = 30 * 86400.0
# An owner record's ``how`` when the engine made it (worktree_owners.py):
# from the worktree, or main's because its branch had none. A feeder's
# project beats both; a creator beats only SEEN.
INHERITED = "inherited"
SEEN = "seen"
ID_MAX = 64
TITLE_MAX = 120

# The ball of a node in orchestrator_list: the most urgent one it owns.
BALL_ORDER = ("you", "stalled", "agent", "others")


class HierarchyError(ValueError):
    """A refused change to the tree (an invalid move, a limit)."""


class LimitError(HierarchyError):
    """``[hierarchy] max_projects`` or ``max_parts_per_project`` reached."""


def _color(value: Any) -> int | None:
    """A stored palette index, or None."""
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < PALETTE_SIZE:
        return value
    return None


def _free_color(records: Any) -> int:
    """The lowest palette index no active project holds; with every one
    taken, the next in turn."""
    projects = [r for r in records if r.level == "project" and r.color is not None]
    taken = {r.color for r in projects if r.state != "retired"}
    for i in range(PALETTE_SIZE):
        if i not in taken:
            return i
    return len(projects) % PALETTE_SIZE


def hierarchy_path(repo_root: str) -> Path:
    return state_dir() / "hierarchy" / f"{repo_digest(repo_root)}.json"


def ref(orch_id: str) -> str:
    """``orch:<id>``."""
    return f"{REF_PREFIX}{orch_id}"


def parse_ref(value: str) -> str | None:
    """The id of ``orch:<id>``; None for anything else (a work item key)."""
    if isinstance(value, str) and value.startswith(REF_PREFIX) and len(value) > len(REF_PREFIX):
        return value[len(REF_PREFIX):]
    return None


def session_key(orch_id: str) -> str:
    """The registry key of ``orch_id``'s session: ``ORCHESTRATOR_KEY`` for
    main, ``__orch__:<id>`` for the others."""
    from lazyagent.engine.registry import ORCHESTRATOR_KEY

    return ORCHESTRATOR_KEY if orch_id == MAIN else f"{SESSION_PREFIX}{orch_id}"


def session_orch(key: str | None) -> str | None:
    """The orchestrator id whose session runs under registry key ``key``
    (main for ``ORCHESTRATOR_KEY``); None for a worktree."""
    from lazyagent.engine.registry import ORCHESTRATOR_KEY

    if key == ORCHESTRATOR_KEY:
        return MAIN
    if isinstance(key, str) and key.startswith(SESSION_PREFIX) and len(key) > len(SESSION_PREFIX):
        return key[len(SESSION_PREFIX):]
    return None


def _check_id(orch_id: object) -> str:
    if not isinstance(orch_id, str) or not orch_id or len(orch_id) > ID_MAX:
        raise HierarchyError("an orchestrator id is a non-empty slug")
    allowed = set("abcdefghijklmnopqrstuvwxyz0123456789-_.")
    if not set(orch_id) <= allowed or orch_id[0] in "-_." or orch_id[-1] in "-_.":
        raise HierarchyError(
            f"orchestrator id {orch_id!r}: lowercase letters, digits, '-', '_' and '.'"
        )
    return orch_id


@dataclass
class Orchestrator:
    id: str
    level: str
    parent: str | None
    title: str
    kind: str = "pseudo"
    epic: str | None = None
    base_branch: str | None = None
    folder: str | None = None
    model: str | None = None
    created_by: str = USER
    created_at: float = 0.0
    state: str = "active"
    # Phase H2: a real project's "commit | pr" mode at creation (MANDATE.md
    # is the truth afterwards), and the worktree of its long-lived worker.
    # Left out of the record while unset, so H1 records read the same.
    small_changes: str | None = None
    worker_path: str | None = None
    # Phase H2b: the project's own caps, lower than [hierarchy.shares] and
    # max_parts_per_project (``max_concurrent_agents``,
    # ``max_spawns_per_day``, ``max_parts``); None: the config's.
    limits: dict[str, int] | None = None
    # Phase H6: a part run as a subagent of its project's session
    # (``SUBAGENT``); None: a session of its own.
    mode: str | None = None
    # Phase H8: a project's colour, an index into the UIs' palette
    # (``PALETTE_SIZE``); None for main and parts.
    color: int | None = None

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        for name in ("small_changes", "worker_path", "limits", "mode", "color"):
            if out[name] is None:
                del out[name]
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Orchestrator | None:
        try:
            record = cls(
                id=_check_id(data["id"]),
                level=data["level"],
                parent=data.get("parent"),
                title=str(data.get("title") or data["id"]),
                kind=data.get("kind") or "pseudo",
                epic=data.get("epic"),
                base_branch=data.get("base_branch"),
                folder=data.get("folder"),
                model=data.get("model"),
                created_by=str(data.get("created_by") or USER),
                created_at=float(data.get("created_at") or 0.0),
                state=data.get("state") or "active",
                small_changes=data.get("small_changes")
                if data.get("small_changes") in SMALL_CHANGES else None,
                worker_path=data.get("worker_path")
                if isinstance(data.get("worker_path"), str) else None,
                limits=_limits(data.get("limits")),
                mode=SUBAGENT if data.get("mode") == SUBAGENT else None,
                color=_color(data.get("color")),
            )
        except (KeyError, TypeError, ValueError):
            return None
        if record.level not in LEVELS or record.kind not in KINDS or record.state not in STATES:
            return None
        return record

    @property
    def active(self) -> bool:
        return self.state != "retired"


LIMIT_NAMES = ("max_concurrent_agents", "max_spawns_per_day", "max_parts")


def _limits(value: object) -> dict[str, int] | None:
    """A record's ``limits``, keeping the known non-negative ints."""
    if not isinstance(value, dict):
        return None
    out = {k: v for k, v in value.items()
           if k in LIMIT_NAMES and type(v) is int and v >= 0}
    return out or None


def _main() -> Orchestrator:
    return Orchestrator(id=MAIN, level="main", parent=None, title="Main", kind="pseudo")


@dataclass
class Hierarchy:
    """Orchestrator records, owners and the moves log; see the module doc."""

    max_projects: int = DEFAULT_MAX_PROJECTS
    max_parts_per_project: int = DEFAULT_MAX_PARTS
    clock: Callable[[], float] = time.time
    _records: dict[str, Orchestrator] = field(default_factory=lambda: {MAIN: _main()})
    # key → {"owner": id, "by": creator or mover, "at": time, "how": "created" | "moved"
    # | INHERITED | SEEN}, "left": when a worktree last switched away from it,
    # "unsure": from a store without ``worktrees`` (see load).
    _owners: dict[str, dict[str, Any]] = field(default_factory=dict)
    _moves: list[dict[str, Any]] = field(default_factory=list)
    # path → {"key": the last branch seen there, "mark"} (worktree_owners.py)
    _worktrees: dict[str, dict[str, Any]] = field(default_factory=dict)
    # A detached worktree's key → (the key of the branch it left, that one's
    # feeder project). In memory only.
    detached: dict[str, tuple[str, str | None]] = field(default_factory=dict)
    # Set by attach(); read on first use, written on every change.
    path: Path | None = None
    _loaded: bool = False
    _saved: str | None = None

    # Read through these: the first read loads the store.

    @property
    def records(self) -> dict[str, Orchestrator]:
        self.load()
        return self._records

    @property
    def owners(self) -> dict[str, dict[str, Any]]:
        self.load()
        return self._owners

    @property
    def moves(self) -> list[dict[str, Any]]:
        self.load()
        return self._moves

    @property
    def worktrees(self) -> dict[str, dict[str, Any]]:
        self.load()
        return self._worktrees

    @worktrees.setter
    def worktrees(self, value: dict[str, dict[str, Any]]) -> None:
        self._worktrees = value

    # --- Persistence ---

    def attach(self, path: Path | str | None) -> None:
        """Keep the store in ``path`` (read on first use). None: memory only."""
        if path is not None and self.path is not None and Path(path) == self.path:
            return
        self.path = Path(path) if path is not None else None
        self._loaded = False

    def load(self) -> None:
        """Read the store from :attr:`path` once (a bad file is logged and
        left alone: the next change rewrites it)."""
        if self._loaded:
            return
        self._loaded = True
        if self.path is None:
            return
        try:
            data = json.loads(self.path.read_text())
        except FileNotFoundError:
            return
        except (OSError, ValueError) as e:
            log.warning("could not read the hierarchy from %s: %s", self.path, e)
            return
        if not isinstance(data, dict) or data.get("version") != RECORD_VERSION:
            log.warning("ignoring the hierarchy in %s: unknown version", self.path)
            return
        records = {MAIN: _main()}
        for raw in data.get("orchestrators") or ():
            record = Orchestrator.from_dict(raw) if isinstance(raw, dict) else None
            if record is not None and record.id != MAIN:
                records[record.id] = record
        # A record whose parent is gone hangs under main (never lost).
        for record in records.values():
            if record.id != MAIN and record.parent not in records:
                record.parent = MAIN
        # Projects from before colours were stored get one, oldest first
        # (written with the next change).
        for record in sorted(records.values(), key=lambda r: (r.created_at, r.id)):
            if record.level == "project" and record.color is None:
                record.color = _free_color(records.values())
        self._records = records
        owners = data.get("owners")
        self._owners = {
            k: dict(v) for k, v in (owners.items() if isinstance(owners, dict) else ())
            if isinstance(k, str) and isinstance(v, dict) and isinstance(v.get("owner"), str)
        }
        worktrees = data.get("worktrees")
        if isinstance(worktrees, dict):
            self._worktrees = {
                k: dict(v) for k, v in worktrees.items()
                if isinstance(v, dict) and isinstance(v.get("key"), str)
            }
        else:
            # From before owners followed their worktree: a spawn after a
            # switch recorded main, so main's defaults may not be a choice.
            for value in self._owners.values():
                if value["owner"] == MAIN and value.get("how") == "created":
                    value["unsure"] = True
        moves = data.get("moves")
        self._moves = [m for m in moves if isinstance(m, dict)][-MOVES_KEPT:] \
            if isinstance(moves, list) else []
        self._saved = self._text()

    def _text(self) -> str:
        return json.dumps(
            {
                "version": RECORD_VERSION,
                "orchestrators": [r.to_dict() for r in self.records.values() if r.id != MAIN],
                "owners": self.owners,
                "moves": self.moves,
                "worktrees": self.worktrees,
            },
            indent=1,
            sort_keys=True,
        )

    def save(self) -> None:
        """Write the store now (only when it changed)."""
        if self.path is None:
            return
        text = self._text()
        if text == self._saved:
            return
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            _atomic_write(self.path, text.encode())
            self._saved = text
        except OSError as e:
            log.warning("could not write the hierarchy to %s: %s", self.path, e)

    # --- Records ---

    def get(self, orch_id: str) -> Orchestrator | None:
        self.load()
        return self.records.get(parse_ref(orch_id) or orch_id)

    def _need(self, orch_id: str) -> Orchestrator:
        record = self.get(orch_id)
        if record is None:
            raise HierarchyError(f"no orchestrator {orch_id!r}")
        return record

    def children(self, orch_id: str, *, level: str | None = None,
                 include_retired: bool = False) -> list[Orchestrator]:
        self.load()
        oid = parse_ref(orch_id) or orch_id
        return [
            r for r in self.records.values()
            if r.parent == oid and (include_retired or r.active)
            and (level is None or r.level == level)
        ]

    def check_create(self, level: str, parent: str) -> None:
        """Raise :class:`HierarchyError` if a ``level`` orchestrator may not
        go under ``parent`` (a project only under main, a part only under a
        project), :class:`LimitError` past a limit."""
        record = self._need(parent)
        if not record.active:
            raise HierarchyError(f"orchestrator {record.id!r} is retired")
        if level == "project":
            if record.level != "main":
                raise HierarchyError("a project goes under main, never under a project or a part")
            if len(self.children(MAIN, level="project")) >= self.max_projects:
                raise LimitError(f"at most {self.max_projects} projects ([hierarchy] max_projects)")
        elif level == "part":
            if record.level != "project":
                raise HierarchyError("a part goes under a project")
            cap = self.max_parts(record.id)
            if len(self.children(record.id, level="part")) >= cap:
                raise LimitError(
                    f"project {record.id!r} has {cap} parts already "
                    f"({self._parts_source(record.id)})"
                )
        else:
            raise HierarchyError(f"level must be project or part, not {level!r}")

    def create(
        self,
        orch_id: str,
        *,
        level: str,
        title: str,
        parent: str = MAIN,
        kind: str = "pseudo",
        epic: str | None = None,
        base_branch: str | None = None,
        folder: str | None = None,
        model: str | None = None,
        created_by: str = USER,
        small_changes: str | None = None,
        limits: dict[str, int] | None = None,
        mode: str | None = None,
    ) -> Orchestrator:
        """Add a project or a part (the store only: no session, no folder)."""
        self.load()
        _check_id(orch_id)
        if orch_id in self.records:
            raise HierarchyError(f"orchestrator {orch_id!r} exists")
        if kind not in KINDS:
            raise HierarchyError(f"kind must be one of {', '.join(KINDS)}")
        if not isinstance(title, str) or not title.strip():
            raise HierarchyError("title is required")
        parent = parse_ref(parent) or parent
        self.check_create(level, parent)
        record = Orchestrator(
            id=orch_id, level=level, parent=parent, title=title.strip()[:TITLE_MAX],
            kind=kind, epic=epic, base_branch=base_branch if kind == "project" else None,
            folder=folder, model=model, created_by=created_by, created_at=self.clock(),
            small_changes=small_changes if small_changes in SMALL_CHANGES else None,
            limits=_limits(limits),
            mode=SUBAGENT if mode == SUBAGENT and level == "part" else None,
            color=_free_color(self.records.values()) if level == "project" else None,
        )
        self.records[orch_id] = record
        self.save()
        return record

    def update(self, orch_id: str, **values: Any) -> Orchestrator:
        """Change fields of a record (``folder``, ``worker_path``, ...) and
        save."""
        record = self._need(orch_id)
        for name, value in values.items():
            if name in ("id", "level", "parent") or not hasattr(record, name):
                raise HierarchyError(f"cannot set {name!r}")
            setattr(record, name, value)
        self.save()
        return record

    def drop(self, orch_id: str) -> None:
        """Forget a record that never started (a create that failed half
        way); the items it owned fall back to its parent."""
        record = self._need(orch_id)
        if record.id == MAIN:
            raise HierarchyError("main stays")
        del self.records[record.id]
        for value in self.owners.values():
            if value.get("owner") == record.id:
                value["owner"] = record.parent or MAIN
        self.save()

    def own(self, key: str, orch_id: str, by: str) -> None:
        """Make ``orch_id`` the owner of ``key`` as its creator (an
        orchestrator_create's own worktree), whatever was recorded."""
        self._need(orch_id)
        self.owners[key] = {"owner": parse_ref(orch_id) or orch_id, "by": by,
                            "at": self.clock(), "how": "created"}
        self.save()

    def max_parts(self, project_id: str) -> int:
        """The project's part limit: its own ``limits.max_parts`` when lower
        than ``[hierarchy] max_parts_per_project``."""
        record = self.records.get(project_id)
        own = (record.limits or {}).get("max_parts") if record is not None else None
        return min(own, self.max_parts_per_project) if own is not None \
            else self.max_parts_per_project

    def _parts_source(self, project_id: str) -> str:
        record = self.records.get(project_id)
        if record is not None and (record.limits or {}).get("max_parts") is not None \
                and record.limits["max_parts"] < self.max_parts_per_project:
            return "its limits.max_parts"
        return "[hierarchy] max_parts_per_project"

    def project_of(self, orch_id: str) -> str | None:
        """The project ``orch_id`` is, or is a part of; None for main."""
        for record in self.ancestors(orch_id):
            if record.level == "project":
                return record.id
        return None

    def ancestors(self, orch_id: str) -> list[Orchestrator]:
        """``orch_id`` and its parents up to main, nearest first."""
        out: list[Orchestrator] = []
        record = self.get(orch_id)
        while record is not None and record not in out:
            out.append(record)
            record = self.records.get(record.parent) if record.parent else None
        return out

    # --- Ownership ---

    def owner_id(self, key: str, project_id: str | None = None) -> str:
        """The id of ``key``'s owner: the stored one (its nearest active
        ancestor if it was retired), else the feeder's project if it is a
        project here, else main. The feeder's project also beats an owner
        the engine recorded; a detached HEAD has its last branch's."""
        self.load()
        stored = self.owners.get(key)
        if stored is None and key in self.detached:
            return self.owner_id(*self.detached[key])
        oid = stored.get("owner") if stored is not None else None
        if project_id and (stored is None or stored.get("how") in (INHERITED, SEEN)):
            project = self.records.get(project_id)
            if project is not None and project.level == "project":
                oid = project.id
        for record in self.ancestors(oid or MAIN):
            if record.active:
                return record.id
        return MAIN

    def recorded(self, key: str) -> bool:
        """Whether ``key`` has an owner a new creator does not change."""
        stored = self.owners.get(key)
        return stored.get("how") != SEEN if stored is not None else key in self.detached

    def default_owner(self, key: str, owner: str, by: str) -> str:
        """Record ``owner`` for ``key`` unless one is recorded (the first
        creator wins); return ``key``'s owner."""
        self.load()
        oid = parse_ref(owner) or owner
        if not self.recorded(key):
            if oid not in self.records:
                oid = MAIN
            self.owners[key] = {"owner": oid, "by": by, "at": self.clock(), "how": "created"}
            self.save()
        return self.owner_id(key)

    def unrecord(self, key: str, recorded: dict[str, Any] | None,
                 before: dict[str, Any] | None) -> None:
        """Put back ``before`` as ``key``'s owner (None: no record): nothing
        was created after all. Nothing if ``recorded`` is not its record any
        more (it was moved meanwhile), or was there already."""
        if recorded is before or self.owners.get(key) is not recorded:
            return
        if before is None:
            del self.owners[key]
        else:
            self.owners[key] = before
        self.save()

    def items(self, orch_id: str, keys: Iterable[str] = (),
              projects: dict[str, str | None] | None = None) -> list[str]:
        """The work items ``orch_id`` owns itself: the stored ones and those
        of ``keys`` (with each key's feeder project in ``projects``)."""
        oid = parse_ref(orch_id) or orch_id
        projects = projects or {}
        candidates = dict.fromkeys([*self.owners, *keys])
        return [k for k in candidates if self.owner_id(k, projects.get(k)) == oid]

    def subtree(self, orch_id: str) -> list[str]:
        """``orch_id`` and its descendants (active ones), depth first."""
        root = self._need(orch_id)
        out: list[str] = []
        stack = [root.id]
        while stack:
            oid = stack.pop()
            if oid in out:
                continue
            out.append(oid)
            stack.extend(sorted((c.id for c in self.children(oid)), reverse=True))
        return out

    def in_subtree(self, orch_id: str, what: str, project_id: str | None = None) -> bool:
        """Whether ``what`` (``orch:<id>`` or a work item key) is in the
        subtree of ``orch_id``."""
        if self.get(orch_id) is None:
            return False
        nodes = self.subtree(orch_id)
        target = parse_ref(what)
        if target is not None:
            return target in nodes
        return self.owner_id(what, project_id) in nodes

    def chain(self, what: str, project_id: str | None = None) -> list[str]:
        """The owner chain, nearest first, ending at main: for a work item
        key its owner and up; for ``orch:<id>`` that orchestrator and up."""
        target = parse_ref(what)
        start = target if target is not None else self.owner_id(what, project_id)
        return [r.id for r in self.ancestors(start)] or [MAIN]

    def path_of(self, orch_id: str) -> list[str]:
        """The short names from the project down (main: ``[]``):
        ``billing.api`` under ``billing`` → ``["billing", "api"]``."""
        names = [r.id.rsplit(".", 1)[-1] for r in self.ancestors(orch_id) if r.id != MAIN]
        return list(reversed(names))

    def fact(self, key: str, project_id: str | None = None) -> dict[str, Any]:
        """The ``owner`` row fact: ``{id, level, title, path}``."""
        return self.fact_of(self.owner_id(key, project_id))

    def fact_of(self, orch_id: str) -> dict[str, Any]:
        """The same fact for an orchestrator's own inbox items."""
        record = self.records[orch_id]
        return {"id": record.id, "level": record.level, "title": record.title,
                "path": self.path_of(record.id)}

    # --- Moving ---

    def can_move(self, by: str, what: str, to: str,
                 project_id: str | None = None) -> tuple[bool, str]:
        """Whether ``by`` (``user`` or an orchestrator id / ``orch:<id>``)
        may move ``what`` (a work item key or ``orch:<id>``) to ``to``.
        Returns ``(ok, reason)``; the reason says why not, or what it is."""
        self.load()
        dest = self.get(to)
        if dest is None:
            return False, f"no orchestrator {to!r}"
        if not dest.active:
            return False, f"orchestrator {dest.id!r} is retired"
        mover = USER if by == USER else (parse_ref(by) or by)
        if mover != USER:
            actor = self.records.get(mover)
            if actor is None or not actor.active:
                return False, f"no orchestrator {by!r}"
        else:
            actor = None
        target = parse_ref(what)
        if target is not None:
            return self._can_move_orchestrator(actor, target, dest)
        # A work item.
        if actor is None or actor.level == "main":
            return True, "item"
        if not self.in_subtree(actor.id, what, project_id):
            return False, f"{what} is not in {actor.id!r}'s subtree"
        if dest.id not in self.subtree(actor.id):
            return False, f"{actor.id!r} moves items only within its own subtree"
        return True, "item"

    def _can_move_orchestrator(self, actor: Orchestrator | None, target: str,
                               dest: Orchestrator) -> tuple[bool, str]:
        record = self.records.get(target)
        if record is None:
            return False, f"no orchestrator {target!r}"
        if record.level == "main":
            return False, "main does not move"
        if actor is not None and actor.level != "main":
            return False, "only the user or main moves orchestrators"
        if dest.id in self.subtree(record.id):
            return False, "an orchestrator cannot move under itself"
        if record.level == "project":
            if dest.level != "main":
                return False, "a project cannot move into a project or a part"
            return True, "project"
        # A part: under another project, within its part limit.
        if dest.level != "project":
            return False, "a part moves only to a project"
        if dest.id != record.parent and \
                len(self.children(dest.id, level="part")) >= self.max_parts(dest.id):
            return False, (f"project {dest.id!r} has {self.max_parts(dest.id)} parts "
                           f"already ({self._parts_source(dest.id)})")
        return True, "part"

    def move(self, by: str, what: str, to: str, project_id: str | None = None,
             note: str = "") -> dict[str, Any]:
        """Move ``what`` to ``to`` in the store (checked by :meth:`can_move`)
        and log it. Returns the log entry; raises :class:`HierarchyError`."""
        ok, reason = self.can_move(by, what, to, project_id)
        if not ok:
            raise HierarchyError(reason)
        dest = self._need(to)
        target = parse_ref(what)
        now = self.clock()
        if target is not None:
            record = self.records[target]
            before = record.parent
            record.parent = dest.id
        else:
            before = self.owner_id(what, project_id)
            self.owners[what] = {"owner": dest.id, "by": by, "at": now, "how": "moved"}
        entry = {"what": what, "from": before, "to": dest.id, "by": by, "at": now}
        if note:
            entry["note"] = note
        self.moves.append(entry)
        del self.moves[:-MOVES_KEPT]
        self.save()
        return entry

    # --- Upkeep ---

    def forget(self, live: Iterable[str], now: float | None = None) -> None:
        """Drop the ownership of items not in ``live`` recorded more than
        :data:`FORGET_AFTER` ago (their worktree and feeder record went), or
        left that long ago. A worktree's last branch stays, also while it is
        detached."""
        self.load()
        now = self.clock() if now is None else now
        live = {*live, *(w["key"] for w in self.worktrees.values())}
        gone = [k for k, v in self.owners.items()
                if k not in live and now - float(v.get("left") or v.get("at") or 0) > FORGET_AFTER]
        for key in gone:
            del self.owners[key]
        if gone:
            self.save()


# --- The engine's side ---


def enabled(engine: Engine) -> bool:
    config = getattr(engine.config, "hierarchy", None)
    return getattr(config, "enabled", False) is True


def caller_orchestrator(engine: Engine, slot: tuple[str, str] | None) -> str:
    """The orchestrator id of an orchestrator session's slot: main for
    ``ORCHESTRATOR_KEY``, ``<id>`` for ``__orch__:<id>``; main otherwise."""
    return session_orch(slot[0] if slot is not None else None) or MAIN


def slot_orchestrator(slot: tuple[str, str] | None) -> str | None:
    """The project (or part) orchestrator whose session is ``slot``; None
    for main, an agent or no slot. Its token's role is ``agent``; the
    methods it may call as an orchestrator check its scope (its subtree)
    and its mandate per level (phase H2b, engine/methods.py)."""
    oid = session_orch(slot[0] if slot is not None else None)
    return oid if oid not in (None, MAIN) else None


def creation_owner(engine: Engine, role: str, slot: tuple[str, str] | None) -> str:
    """Who would own an item created now by ``role`` / ``slot``: an
    orchestrator → itself; an agent → the owner of that agent's own work
    item; the user → main."""
    project = slot_orchestrator(slot)
    if role == "orchestrator" or project is not None:
        return project or caller_orchestrator(engine, slot)
    if role == "agent" and slot is not None:
        parent_key = engine.status.key_of(slot[0])
        if parent_key is not None:
            return engine.hierarchy.owner_id(parent_key, _project_of(engine, parent_key))
    return MAIN


def record_creation(engine: Engine, key: str | None, role: str,
                    slot: tuple[str, str] | None) -> None:
    """Default ``key``'s owner from who created its worktree or spawned its
    first agent (:func:`creation_owner`). Nothing while disabled."""
    if key is None or not enabled(engine):
        return
    from lazyagent.engine.overlay import actor_of

    project = slot_orchestrator(slot)
    owner = creation_owner(engine, role, slot)
    by = ref(project) if project is not None else \
        actor_of(role, slot[1] if slot is not None else "")
    engine.hierarchy.default_owner(key, owner, by)
    engine.status.mark_dirty()


def owner_of(engine: Engine, key: str) -> str:
    """``key``'s owner (the feeder's project counted)."""
    return engine.hierarchy.owner_id(key, _project_of(engine, key))


def prospective_owner(engine: Engine, key: str | None, role: str,
                      slot: tuple[str, str] | None) -> str:
    """``key``'s owner, or the one a creation by ``role`` / ``slot`` would
    record for it (no owner stored yet)."""
    if key is None:
        return creation_owner(engine, role, slot)
    if engine.hierarchy.recorded(key):
        return owner_of(engine, key)
    if _project_of(engine, key):
        return owner_of(engine, key)
    return creation_owner(engine, role, slot)


def _project_of(engine: Engine, key: str) -> str | None:
    """The project id the feeder item linked to ``key`` names, if any."""
    facts = engine.status.facts(key)
    project = (facts.feeder or {}).get("project") if facts is not None else None
    return project.get("id") if isinstance(project, dict) else None


# --- Routing, scope and shares (phase H2b) ---


def alive(engine: Engine, orch_id: str) -> bool:
    """Whether ``orch_id``'s session runs (and it is active). A subagent
    part has no session: never alive, its project answers for it."""
    record = engine.hierarchy.get(orch_id)
    if record is None or record.state != "active" or record.mode == SUBAGENT:
        return False
    return engine.has_agent(session_key(record.id))


def responders(engine: Engine, key: str) -> list[str]:
    """The alive orchestrators on ``key``'s owner chain, nearest first."""
    return [oid for oid in engine.hierarchy.chain(key, _project_of(engine, key))
            if alive(engine, oid)]


def next_hop(engine: Engine, orch_id: str) -> str | None:
    """Where a brief ``orch_id`` holds climbs: its nearest alive ancestor;
    None is the user (main's escalation, or a project's with ``[hierarchy]
    escalate_via_main`` false)."""
    via_main = engine.config.hierarchy.escalate_via_main
    for record in engine.hierarchy.ancestors(orch_id)[1:]:
        if record.id == MAIN and not via_main:
            return None
        if alive(engine, record.id):
            return record.id
    return None


def window_s(engine: Engine, orch_id: str) -> float:
    """How long ``orch_id`` holds a routed brief before it climbs."""
    record = engine.hierarchy.get(orch_id)
    if record is None or record.level == "main":
        return engine.config.orchestrator.escalate_after_min * 60.0
    windows = engine.config.hierarchy.escalate_after_min
    return float(windows.get(record.level) or engine.config.orchestrator.escalate_after_min) * 60


def label(engine: Engine, orch_id: str) -> str:
    """How rows and lines name an orchestrator: ``orchestrator`` for main,
    its id for the others."""
    return "orchestrator" if orch_id == MAIN else orch_id


def in_scope(engine: Engine, orch_id: str, key: str | None) -> bool:
    """Whether the work item ``key`` is in ``orch_id``'s subtree."""
    if key is None:
        return False
    return engine.hierarchy.in_subtree(orch_id, key, _project_of(engine, key))


def check_scope(engine: Engine, orch_id: str, key: str | None, what: str) -> None:
    """Raise unless ``key`` is in project ``orch_id``'s scope."""
    if key is None:
        raise ValueError(f"orch:{orch_id} acts only on its own work items: {what} is none")
    if not in_scope(engine, orch_id, key):
        raise ValueError(
            f"{key} is not in orch:{orch_id}'s scope (owned by orch:{owner_of(engine, key)}): "
            "a project or part orchestrator acts only on its own items, worktrees and agents"
        )


def check_path(engine: Engine, orch_id: str, path: str) -> None:
    """:func:`check_scope` for the agents under ``path``: a worktree, or an
    orchestrator's session (``orch_id``'s own and its parts' are its)."""
    session = session_orch(path)
    if session is None:
        check_scope(engine, orch_id, engine.status.key_of(path), path)
    elif session not in engine.hierarchy.subtree(orch_id):
        raise ValueError(
            f"{path} is orch:{session}'s session, not in orch:{orch_id}'s scope: a project "
            "or part orchestrator acts only on its own items, worktrees and agents"
        )


def shares(engine: Engine, project_id: str) -> dict[str, int]:
    """A project's caps: ``[hierarchy.shares]``, lowered by its ``limits``."""
    config = engine.config.hierarchy
    out = {"max_concurrent_agents": config.share_max_concurrent_agents,
           "max_spawns_per_day": config.share_max_spawns_per_day}
    record = engine.hierarchy.get(project_id)
    for name, value in ((record.limits or {}) if record is not None else {}).items():
        if name in out and value < out[name]:
            out[name] = value
    return out


def project_agents(engine: Engine, project_id: str) -> int:
    """The agents running in the worktrees the project's subtree owns (its
    orchestrator's own session not counted)."""
    nodes = set(engine.hierarchy.subtree(project_id))
    count = 0
    for wt in engine.worktrees:
        ids = engine.agent_ids(wt.path)
        if not ids:
            continue
        key = engine.status.key_of(wt.path)
        if key is not None and owner_of(engine, key) in nodes:
            count += len(ids)
    return count


def row_project(row: dict[str, Any]) -> str | None:
    project = row.get("project")
    return project.get("id") if isinstance(project, dict) else None


def add_owner(engine: Engine, rows: dict[str, dict[str, Any]]) -> None:
    """Put the ``owner`` fact on every row (only while enabled: off, the
    rows stay as they were)."""
    if not enabled(engine):
        return
    hierarchy = engine.hierarchy
    escalated = escalations(engine)
    routed = {r["key"]: r["routed"] for r in engine.overlay.decisions.values()
              if r["state"] == "open" and r.get("holder") == "orchestrator"
              and isinstance(r.get("routed"), dict)}
    for key, row in rows.items():
        row["owner"] = hierarchy.fact(key, row_project(row))
        info = routed.get(key)
        if info is not None and info.get("holder_id"):
            # Who holds its routed brief, and until when (phase H2b).
            holder = info["holder_id"]
            row["routed"] = {"holder_id": holder, "hops": int(info.get("hops") or 0),
                             "escalates_at": info.get("escalates_at")}
            if holder != MAIN and row.get("state") == "orchestrator · looking":
                row["state"] = f"{holder} · looking"
        climbed = escalated.get(key)
        if climbed is not None:
            row["escalated"] = climbed
    hierarchy.forget(rows)


def escalations(engine: Engine) -> dict[str, dict[str, Any]]:
    """The items whose open brief climbed to the user through a project or
    part orchestrator (phase H5), or that such an orchestrator held or was
    passed and handed back (H8): ``{key: {by, via}}``, ``by`` the
    orchestrator that escalated it first, ``via`` every hop, owner first.
    A brief only main passed on is not one (as before the hierarchy); the
    newest of a key's escalations wins."""
    out: dict[str, tuple[float, dict[str, Any]]] = {}
    for record in engine.overlay.decisions.values():
        escalation = record.get("escalation")
        if record.get("state") != "open" or record.get("holder") == "orchestrator" \
                or not isinstance(escalation, dict) or not isinstance(record.get("key"), str):
            continue
        via = [v for v in escalation.get("via") or () if isinstance(v, str)]
        climbed = [v for v in via if v != MAIN]
        if not climbed:
            by = parse_ref(escalation.get("by") or "")
            if by is None or by == MAIN:
                continue
            climbed, via = [by], [by]
        at = float(escalation.get("at") or 0.0)
        seen = out.get(record["key"])
        if seen is None or at >= seen[0]:
            out[record["key"]] = (at, {"by": climbed[0], "via": via})
    # An item a project or part held or was passed, back with the user
    # (returned, its hold lapsed, its session gone) climbed through it too.
    for key, back in getattr(engine.claims, "returned", {}).items():
        oid = parse_ref(back.claim.holder)
        if oid is None or oid == MAIN:
            continue
        seen = out.get(key)
        if seen is None or back.at >= seen[0]:
            out[key] = (back.at, {"by": oid, "via": [oid]})
    return {key: fact for key, (_, fact) in out.items()}


def orchestrators(engine: Engine, now: float) -> list[dict[str, Any]]:
    """``status_list``'s ``orchestrators`` (phase H5, only while enabled):
    one entry per active orchestrator, main first, then by path: whether
    its session runs, its last ``status_report`` note, the passes and holds
    it has in force, and how many briefs it answered today."""
    responder = engine.first_responder
    held: dict[str, list[dict[str, Any]]] = {}
    claims = engine.claims
    for claim in (*claims.active.values(), *claims.holds.values()):
        oid = MAIN if claim.holder == "orchestrator" else parse_ref(claim.holder)
        if oid is not None:
            held.setdefault(oid, []).append(
                {"key": claim.key, "kind": claim.kind, "note": claim.note, "until": claim.until})
    reports = engine.overlay.orch_reports
    out = []
    for record in engine.hierarchy.records.values():
        if not record.active:
            continue
        if record.id == MAIN:
            report = engine.overlay.orchestrator_report
            running = responder.alive()
        else:
            report = reports.get(record.id)
            running = alive(engine, record.id)
        out.append({
            "id": record.id, "level": record.level, "title": record.title,
            "path": engine.hierarchy.path_of(record.id), "alive": running,
            "report": dict(report) if report is not None else None,
            "holds": sorted(held.get(record.id, ()), key=lambda c: (c["until"], c["key"])),
            "today": responder.decisions_today(now, record.id),
        })
    return sorted(out, key=lambda o: (o["id"] != MAIN, o["path"]))


def orchestrator_list(engine: Engine) -> dict[str, Any]:
    """``orchestrator_list``: the tree, each node with the counts of the
    items it owns (``counts``) and of its whole subtree (``total``)."""
    if not enabled(engine):
        return {"enabled": False, "root": None}
    hierarchy = engine.hierarchy
    rows = engine.status.fresh()
    open_briefs: dict[str, int] = {}
    for record in engine.decisions.store.values():
        if record.get("state") == "open" and isinstance(record.get("key"), str):
            open_briefs[record["key"]] = open_briefs.get(record["key"], 0) + 1
    own: dict[str, dict[str, Any]] = {}
    for key, row in rows.items():
        oid = hierarchy.owner_id(key, row_project(row))
        counts = own.setdefault(oid, _zero())
        if row.get("worktree_path") is not None:
            counts["worktrees"] += 1
        counts["running_agents"] += sum(
            1 for a in row.get("agents") or () if a.get("status") == "running")
        counts["open_briefs"] += open_briefs.get(key, 0)
        ball = row.get("ball")
        if ball == "you" and row.get("zone") != "inbox":
            ball = None  # parked: it keeps its ball, but is not on the user now
        if ball in counts["balls"]:
            counts["balls"][ball] += 1
        pr = row.get("pr") if isinstance(row.get("pr"), dict) else {}
        if pr.get("ci") == "red" or pr.get("mergeable") == "CONFLICTING":
            counts["red"] += 1

    def node(record: Orchestrator) -> dict[str, Any]:
        children = [node(c) for c in sorted(hierarchy.children(record.id), key=lambda r: r.id)]
        counts = own.get(record.id, _zero())
        total = _sum([counts, *(c["total"] for c in children)])
        return {
            **record.to_dict(),
            "ref": ref(record.id),
            "path": hierarchy.path_of(record.id),
            "counts": _with_ball(counts),
            "total": _with_ball(total),
            # Its session's agents (H8), as get_sidebar_state lists main's:
            # what a UI attaches to for its terminal. Main's stay there.
            "agents": [] if record.id == MAIN
            else engine.agents_payload(session_key(record.id), v1=True),
            "children": children,
        }

    return {
        "enabled": True,
        "limits": {"max_projects": hierarchy.max_projects,
                   "max_parts_per_project": hierarchy.max_parts_per_project,
                   "shares": {
                       "max_concurrent_agents":
                           engine.config.hierarchy.share_max_concurrent_agents,
                       "max_spawns_per_day": engine.config.hierarchy.share_max_spawns_per_day,
                   }},
        "root": node(hierarchy.records[MAIN]),
    }


def _zero() -> dict[str, Any]:
    return {"worktrees": 0, "running_agents": 0, "open_briefs": 0, "red": 0,
            "balls": dict.fromkeys(BALL_ORDER, 0)}


def _sum(parts: list[dict[str, Any]]) -> dict[str, Any]:
    out = _zero()
    for part in parts:
        for name in ("worktrees", "running_agents", "open_briefs", "red"):
            out[name] += part[name]
        for ball in BALL_ORDER:
            out["balls"][ball] += part["balls"][ball]
    return out


def _with_ball(counts: dict[str, Any]) -> dict[str, Any]:
    ball = next((b for b in BALL_ORDER if counts["balls"][b]), None)
    return {**counts, "balls": dict(counts["balls"]), "ball": ball}


# --- The TUI's sidebar cards (phase H6) ---

# A record's fields the TUI's cards read.
CARD_FIELDS = ("id", "level", "parent", "title", "kind", "base_branch", "mode", "color")


def sidebar_cards(engine: Engine) -> dict[str, Any] | None:
    """What the TUI groups its sidebar by: the active orchestrators (main
    first, then projects and parts by id) and each worktree's owner. None
    while ``[hierarchy] enabled`` is false or no project exists: the
    sidebar stays the flat list of before."""
    if not enabled(engine):
        return None
    hierarchy = engine.hierarchy
    records = [r for r in hierarchy.records.values() if r.active]
    if not any(r.level == "project" for r in records):
        return None
    owners: dict[str, str] = {}
    for wt in engine.worktrees:
        key = engine.status.key_of(wt.path)
        owners[wt.path] = owner_of(engine, key) if key is not None else MAIN
    return {"orchestrators": [{name: getattr(r, name) for name in CARD_FIELDS}
                              for r in sorted(records, key=lambda r: (r.id != MAIN, r.id))],
            "owners": owners}


def cards_from_payloads(tree: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """:func:`sidebar_cards` from ``orchestrator_list`` and ``status_list``
    payloads (a TUI on a remote engine)."""
    root = tree.get("root") if isinstance(tree, dict) and tree.get("enabled") else None
    if not isinstance(root, dict):
        return None
    flat: list[dict[str, Any]] = []
    stack = [root]
    while stack:
        node = stack.pop()
        if node.get("state", "active") != "retired":
            flat.append({name: node.get(name) for name in CARD_FIELDS})
        stack.extend(node.get("children") or ())
    if not any(n["level"] == "project" for n in flat):
        return None
    flat.sort(key=lambda n: (n["id"] != MAIN, n["id"]))
    owners = {r["worktree_path"]: (r.get("owner") or {}).get("id") or MAIN
              for r in rows if isinstance(r, dict) and r.get("worktree_path")}
    return {"orchestrators": flat, "owners": owners}
