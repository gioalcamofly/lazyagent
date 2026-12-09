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
that project exists, else to main: no item is ever without an owner.

The **subtree** of an orchestrator is itself, its descendants, and every
item any of them owns. :meth:`Hierarchy.can_move` applies the move rules
(the proposal's "Moving" table) and the limits (``[hierarchy]
max_projects``, ``max_parts_per_project``); :meth:`Hierarchy.move` changes
the store only and logs the move (re-routing briefs and ending holds come
with ``hierarchy_move`` in a later phase).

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
LEVELS = ("main", "project", "part")
KINDS = ("project", "pseudo")
STATES = ("active", "paused", "retired")
USER = "user"

DEFAULT_MAX_PROJECTS = 6
DEFAULT_MAX_PARTS = 2

RECORD_VERSION = 1
# The moves log keeps the newest ones.
MOVES_KEPT = 500
# An ownership record whose item is gone is forgotten after this long.
FORGET_AFTER = 30 * 86400.0
ID_MAX = 64
TITLE_MAX = 120

# The ball of a node in orchestrator_list: the most urgent one it owns.
BALL_ORDER = ("you", "stalled", "agent", "others")


class HierarchyError(ValueError):
    """A refused change to the tree (an invalid move, a limit)."""


class LimitError(HierarchyError):
    """``[hierarchy] max_projects`` or ``max_parts_per_project`` reached."""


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

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        for name in ("small_changes", "worker_path"):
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
            )
        except (KeyError, TypeError, ValueError):
            return None
        if record.level not in LEVELS or record.kind not in KINDS or record.state not in STATES:
            return None
        return record

    @property
    def active(self) -> bool:
        return self.state != "retired"


def _main() -> Orchestrator:
    return Orchestrator(id=MAIN, level="main", parent=None, title="Main", kind="pseudo")


@dataclass
class Hierarchy:
    """Orchestrator records, owners and the moves log; see the module doc."""

    max_projects: int = DEFAULT_MAX_PROJECTS
    max_parts_per_project: int = DEFAULT_MAX_PARTS
    clock: Callable[[], float] = time.time
    _records: dict[str, Orchestrator] = field(default_factory=lambda: {MAIN: _main()})
    # key → {"owner": id, "by": creator or mover, "at": time, "how": "created" | "moved"}
    _owners: dict[str, dict[str, Any]] = field(default_factory=dict)
    _moves: list[dict[str, Any]] = field(default_factory=list)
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
        self._records = records
        owners = data.get("owners")
        self._owners = {
            k: dict(v) for k, v in (owners.items() if isinstance(owners, dict) else ())
            if isinstance(k, str) and isinstance(v, dict) and isinstance(v.get("owner"), str)
        }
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
            if len(self.children(record.id, level="part")) >= self.max_parts_per_project:
                raise LimitError(
                    f"project {record.id!r} has {self.max_parts_per_project} parts already "
                    "([hierarchy] max_parts_per_project)"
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
        project here, else main."""
        self.load()
        stored = self.owners.get(key)
        oid = stored.get("owner") if stored is not None else None
        if oid is None and project_id:
            project = self.records.get(project_id)
            if project is not None and project.level == "project":
                oid = project.id
        for record in self.ancestors(oid or MAIN):
            if record.active:
                return record.id
        return MAIN

    def default_owner(self, key: str, owner: str, by: str) -> str:
        """Record ``owner`` for ``key`` unless one is recorded (the first
        creator wins); return ``key``'s owner."""
        self.load()
        oid = parse_ref(owner) or owner
        if key not in self.owners:
            if oid not in self.records:
                oid = MAIN
            self.owners[key] = {"owner": oid, "by": by, "at": self.clock(), "how": "created"}
            self.save()
        return self.owner_id(key)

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
        oid = self.owner_id(key, project_id)
        record = self.records[oid]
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
                len(self.children(dest.id, level="part")) >= self.max_parts_per_project:
            return False, (f"project {dest.id!r} has {self.max_parts_per_project} parts "
                           "already ([hierarchy] max_parts_per_project)")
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
        :data:`FORGET_AFTER` ago (their worktree and feeder record went)."""
        self.load()
        now = self.clock() if now is None else now
        live = set(live)
        gone = [k for k, v in self.owners.items()
                if k not in live and now - float(v.get("at") or 0) > FORGET_AFTER]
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
    for main, an agent or no slot. Its calls act as an agent's (a project
    agent's) in phase H2a; scope checks per level come with H2b."""
    oid = session_orch(slot[0] if slot is not None else None)
    return oid if oid not in (None, MAIN) else None


def record_creation(engine: Engine, key: str | None, role: str,
                    slot: tuple[str, str] | None) -> None:
    """Default ``key``'s owner from who created its worktree or spawned its
    first agent: an orchestrator → itself; an agent → the owner of that
    agent's own work item; the user → main. Nothing while disabled."""
    if key is None or not enabled(engine):
        return
    from lazyagent.engine.overlay import actor_of

    hierarchy = engine.hierarchy
    project = slot_orchestrator(slot)
    if role == "orchestrator" or project is not None:
        owner = project or caller_orchestrator(engine, slot)
    elif role == "agent" and slot is not None:
        parent_key = engine.status.key_of(slot[0])
        owner = hierarchy.owner_id(parent_key, _project_of(engine, parent_key)) \
            if parent_key is not None else MAIN
    else:
        owner = MAIN
    by = ref(project) if project is not None else \
        actor_of(role, slot[1] if slot is not None else "")
    hierarchy.default_owner(key, owner, by)
    engine.status.mark_dirty()


def _project_of(engine: Engine, key: str) -> str | None:
    """The project id the feeder item linked to ``key`` names, if any."""
    facts = engine.status.facts(key)
    project = (facts.feeder or {}).get("project") if facts is not None else None
    return project.get("id") if isinstance(project, dict) else None


def row_project(row: dict[str, Any]) -> str | None:
    project = row.get("project")
    return project.get("id") if isinstance(project, dict) else None


def add_owner(engine: Engine, rows: dict[str, dict[str, Any]]) -> None:
    """Put the ``owner`` fact on every row (only while enabled: off, the
    rows stay as they were)."""
    if not enabled(engine):
        return
    hierarchy = engine.hierarchy
    for key, row in rows.items():
        row["owner"] = hierarchy.fact(key, row_project(row))
    hierarchy.forget(rows)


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
        if ball in counts["balls"]:
            counts["balls"][ball] += 1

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
            "children": children,
        }

    return {
        "enabled": True,
        "limits": {"max_projects": hierarchy.max_projects,
                   "max_parts_per_project": hierarchy.max_parts_per_project},
        "root": node(hierarchy.records[MAIN]),
    }


def _zero() -> dict[str, Any]:
    return {"worktrees": 0, "running_agents": 0, "open_briefs": 0,
            "balls": dict.fromkeys(BALL_ORDER, 0)}


def _sum(parts: list[dict[str, Any]]) -> dict[str, Any]:
    out = _zero()
    for part in parts:
        for name in ("worktrees", "running_agents", "open_briefs"):
            out[name] += part[name]
        for ball in BALL_ORDER:
            out["balls"][ball] += part["balls"][ball]
    return out


def _with_ball(counts: dict[str, Any]) -> dict[str, Any]:
    ball = next((b for b in BALL_ORDER if counts["balls"][b]), None)
    return {**counts, "balls": dict(counts["balls"]), "ball": ball}
