"""Pass to orchestrator: the user hands one work item to the orchestrator for
a while (proposal 0013 §"The orchestrator", docs/design/inbox-plan.md §5c,
I3).

A **claim** is ``{key, holder, at, until, allowed, by}``: the gesture
``status_gesture {key, kind: "delegate", to: "orchestrator", ttl_s?}``
creates it (user only, and only while an orchestrator runs), and the
orchestrator is woken with one fixed line once it is idle. While the claim
holds, the work item's row is the orchestrator's (``with orchestrator``)
and its inbox items leave the user's inbox, except tool approvals, which
always stay in Now. The orchestrator ends it with ``orchestrator_release
{key, outcome, note}``; the user takes it back with ``status_gesture {kind:
"clear"}``. A claim that expires, or whose orchestrator exits, **lapses**:
the item comes back to the user's Round as ``delegation lapsed`` (a
``delegation`` actionable, dismissed like any other). A release with
``outcome: "returned"`` does the same with the orchestrator's note.

A **hold** is the orchestrator's own claim (``orchestrator_hold {key, note,
ttl_s}``, its token only; default :data:`HOLD_TTL`, at most
:data:`MAX_HOLD_TTL`): it verifies the item or waits on a merge. The row
reads ``orchestrator · <note>`` in flight and never reaches Round, but a
hold widens no mandate: questions and briefs still follow the first
responder's routing. The engine holds on its own, for the orchestrator, the
``done`` and ``review`` items of agents it spawned (``[orchestrator]
hold_spawned_ttl_min``, 60; 0 turns it off), once per item occurrence and
once per agent turn (a release is not undone by the same idle turn), and
only while the worktree and the agent are there; a hold that expires comes
back to the user as "orchestrator did not respond". A hold also ends on its own
(``hold ended: …`` on the timeline) when the orchestrator escalates a brief
of that item to the user, or when any brief there is answered: the item is
the user's, or the agent's again. While an agent of the branch runs, the
row's ball is the agent's; the hold shows only as a note. ``orchestrator_release``
ends a pass or a hold; its note stays on the row (``orchestrator: <note>``)
and on the timeline. Releasing what already ended is ``nothing_to_release``,
not an error.

An **agent** can spawn workers too (a project agent in its worktree): then
the finished work of its workers is held for that agent, not the
orchestrator (``holder`` ``agent:<id>``, ``holder_path`` its worktree), the
row reads ``agent <id> · <note>``, and the agent is woken with the same line
(through :mod:`~lazyagent.engine.notices`, once its own turn is over). It
releases with ``orchestrator_release``, or renews with ``orchestrator_hold``,
only a hold it holds; the orchestrator cannot release it, the user can take
it back. If the agent is gone when its worker finishes, or while it holds,
the hold is the orchestrator's (same ``until``), and with no orchestrator
either the item is the user's, as before. An unreleased hold expires to the
user: "agent <id> did not respond".

A pass or a hold follows its worktree to another branch (:meth:`Claims.follow`):
the item it was made on has no row any more, and a release or a renewal with
the old key, which the holder was told, still finds it.

A pass or a hold whose worktree goes ends quietly (nothing to return, no
wake line); so does an automatic hold whose agent is stopped.

While a pass or a hold lasts, only what is still the user's stays in the
user's inbox: tool approvals, and questions and briefs the routing left to
the user (an automatic hold hides only the items it holds).

Claims and holds live in the engine's memory: an engine restart ends them,
and the rows fall back to their own derivation (usually the user's Round).
The engine does not keep them across a restart, but says that it ended
them: on every change it records which items are passed or held, by whom,
the note and ``until`` (:func:`claims_path`, written at once, so a crash
counts too). At the next start, each recorded pass or hold gets a timeline
step (actor ``engine``) and the row's note, as a release's note shows:
"orchestrator's hold ended: engine restarted" ("orchestrator: hold ended:
engine restarted" on the row), "agent <id>'s hold …", "pass to orchestrator
…"; or "… lapsed while the engine was stopped" when its ``until`` had
passed. One whose worktree is gone is dropped quietly. Nothing is held
again and nobody is woken; then the record is cleared.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from lazyagent.engine import hierarchy as hierarchy_mod
from lazyagent.engine.actionables import Item, Kind, Snapshot, register_kind
from lazyagent.engine.notes import _atomic_write
from lazyagent.engine.orchestrator import AWAY_ACTIONS, NEVER_ALONE  # noqa: F401
from lazyagent.engine.registry import ORCHESTRATOR_KEY
from lazyagent.engine.runtime import repo_digest, state_dir
from lazyagent.engine.status import _IDLE, clip_words

if TYPE_CHECKING:
    from lazyagent.engine.engine import Engine

log = logging.getLogger(__name__)

CLAIM_CREATED = "orchestrator.claim"
CLAIM_RELEASED = "orchestrator.released"
CLAIM_LAPSED = "orchestrator.lapsed"
HOLD_CREATED = "orchestrator.hold"

HOLDER = "orchestrator"
MAX_TTL = 86400.0
MIN_TTL = 60.0
HOLD_TTL = 7200.0
MAX_HOLD_TTL = 8 * 3600.0
HOLD_NOTE_CHARS = 60
# What a pass or a hold leaves in the user's inbox: what the orchestrator
# may not answer (approvals) or was not routed (questions, briefs), and a
# review a teammate asked of the user.
USERS_KINDS = frozenset({"approval", "question", "turn_question", "decision",
                         "review_request", "notice_waiting"})
# The finished work of the orchestrator's own workers it holds first.
AUTO_HOLD_KINDS = frozenset({"done", "review"})
NO_RESPONSE = "orchestrator did not respond"
# orchestrator_release: done (nothing for the user), returned (back to the
# user's Round with the note).
OUTCOMES = ("done", "returned")
# orchestrator_release on an item with no pass or hold (any more).
NOTHING_TO_RELEASE = "nothing_to_release"
# What a claim allows (§5c, the away column: the user handed it over,
# shortened by [orchestrator] away_allow), plus marking its inbox items.
# The never-alone list stays out (engine/orchestrator.py).
ALLOWED = (*AWAY_ACTIONS, "mark")
NOTE_CHARS = 200

# The record of passes and holds an engine restart reports (version).
RECORD_VERSION = 1
# The release outcome a restart leaves on the row (overlay.released).
RESTART_OUTCOME = "ended"

DELEGATION = register_kind(Kind("delegation", "round", "Back from the orchestrator", 5))


@dataclass
class Claim:
    key: str
    worktree_path: str | None
    at: float
    until: float
    by: str = "user"
    holder: str = HOLDER
    allowed: tuple[str, ...] = ALLOWED
    # pass (the user's) · hold (the orchestrator's own)
    kind: str = "pass"
    note: str = ""
    # An automatic hold hides only these items (their ids), of this agent.
    items: tuple[str, ...] = ()
    agent: str = ""
    # An agent's hold (holder ``agent:<id>``): the worktree of that agent.
    holder_path: str = ""

    @property
    def auto(self) -> bool:
        return bool(self.items)

    @property
    def holder_slot(self) -> tuple[str, str] | None:
        """The holding agent's ``(worktree, agent id)``; None for the
        orchestrator."""
        return agent_slot(self.holder, self.holder_path)

    @property
    def holder_name(self) -> str:
        """``orchestrator`` or ``agent <id>``, as rows and lines say it."""
        return holder_name(self.holder)

    def to_dict(self) -> dict[str, Any]:
        if self.kind == "hold":
            out = {
                "key": self.key,
                "holder": self.holder,
                "at": self.at,
                "until": self.until,
                "by": self.by,
                "note": self.note,
                "auto": self.auto,
            }
            if self.holder_path:
                out["holder_path"] = self.holder_path
            return out
        return {
            "key": self.key,
            "holder": self.holder,
            "at": self.at,
            "until": self.until,
            "by": self.by,
            "allowed": list(self.allowed),
        }


@dataclass
class Returned:
    """A claim that came back to the user."""

    claim: Claim
    # expired · orchestrator_gone · returned
    reason: str
    at: float
    note: str = ""

    @property
    def state(self) -> str:
        who = self.claim.holder_name
        if self.reason == "returned":
            return clip_words(self.note) if self.note else f"returned by {who}"
        if self.claim.kind == "hold" and self.reason == "expired":
            return NO_RESPONSE if who == HOLDER else f"{who} did not respond"
        return "delegation lapsed"

    @property
    def detail(self) -> str:
        who = self.claim.holder_name
        if self.reason == "expired" and self.claim.kind == "hold":
            return f"{self.state}: its hold ({self.claim.note}) expired"
        if self.reason == "expired":
            return "the claim expired before the orchestrator released it"
        the = "the " if who == HOLDER else ""
        if self.reason == "orchestrator_gone":
            return f"{the}{who} exited while it held the item"
        return self.note or f"{the}{who} handed it back"


@dataclass
class _Wake:
    key: str
    text: str
    at: float = field(default_factory=time.time)
    # Whom it wakes: an agent's (worktree, id); None for the orchestrator.
    slot: tuple[str, str] | None = None


AGENT_PREFIX = "agent:"
# A project (or part) orchestrator's holds (proposal 0015 H2): holder
# ``orch:<id>``, holder_path its session's registry key (``__orch__:<id>``).
ORCH_PREFIX = "orch:"


def agent_holder(agent_id: str) -> str:
    return AGENT_PREFIX + agent_id


def slot_holder(slot: tuple[str, str]) -> tuple[str, str]:
    """``(holder, holder_path)`` of a caller that is not main: an agent
    (``agent:<id>``, its worktree) or a project orchestrator's session
    (``orch:<id>``, its registry key)."""
    from lazyagent.engine.hierarchy import slot_orchestrator

    project = slot_orchestrator(slot)
    if project is not None:
        return ORCH_PREFIX + project, slot[0]
    return agent_holder(slot[1]), slot[0]


def agent_slot(holder: str, path: str) -> tuple[str, str] | None:
    """``(worktree, agent id)`` of an agent holder, ``(session key, "")``
    of a project orchestrator's; None for the orchestrator (main)."""
    if holder.startswith(AGENT_PREFIX) and path:
        return path, holder[len(AGENT_PREFIX):]
    if holder.startswith(ORCH_PREFIX) and path:
        return path, ""
    return None


def holder_name(holder: str) -> str:
    if holder.startswith(AGENT_PREFIX):
        return "agent " + holder[len(AGENT_PREFIX):]
    if holder.startswith(ORCH_PREFIX):
        return "orchestrator " + holder[len(ORCH_PREFIX):]
    return holder


def hold_wake_text(claim: Claim, what: str) -> str:
    until = time.strftime("%H:%M", time.localtime(claim.until))
    return (
        f"Item {claim.key}: {what}; held for you until {until}. Verify it, then call "
        "orchestrator_release (done, or returned with a note for the user); "
        f"at {until} it goes to the user."
    )


def wake_text(claim: Claim) -> str:
    until = time.strftime("%H:%M", time.localtime(claim.until))
    return (
        f"Item {claim.key}: passed to you by the user until {until}. Read it "
        "with status_list; when you are done, or to hand it back, call "
        "orchestrator_release."
    )


def moved_since_spawn(engine: Engine, key: str, agent_id: str) -> bool:
    """Whether ``key`` moved to another owner (hierarchy_move, phase H4)
    after ``agent_id`` was spawned there, or before its worktree switched
    from the item that had."""
    if not hierarchy_mod.enabled(engine):
        return False
    record = engine.overlay.spawned.get(key, {}).get(agent_id)
    if isinstance(record, dict) and record.get("moved"):
        return True
    owner = engine.hierarchy.owners.get(key)
    if owner is None or owner.get("how") != "moved":
        return False
    spawned = engine.overlay.spawned.get(key, {}).get(agent_id)
    at = spawned.get("at") if isinstance(spawned, dict) else None
    return isinstance(at, (int, float)) and at <= float(owner.get("at") or 0)


def claims_path(repo_root: str) -> Path:
    return state_dir() / "claims" / f"{repo_digest(repo_root)}.json"


def restart_texts(record: dict[str, Any], lapsed: bool) -> tuple[str, str]:
    """``(timeline step, row note)`` for a recorded pass or hold an engine
    restart ended."""
    what = "pass" if record.get("kind") == "pass" else "hold"
    if what == "pass":
        subject = "pass to orchestrator"
    else:
        subject = f"{holder_name(record.get('holder') or HOLDER)}'s hold"
    how = "lapsed while the engine was stopped" if lapsed else "ended: engine restarted"
    return f"{subject} {how}", f"{what} {how}"


class Claims:
    """The engine's claims; see the module docstring."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self.active: dict[str, Claim] = {}
        self.holds: dict[str, Claim] = {}
        self.returned: dict[str, Returned] = {}
        # Item occurrences already held once on their own (not again), and
        # (worktree, agent, turn, kind): one hold per agent turn.
        self._auto_seen: set[str] = set()
        self._auto_turns: set[tuple[str, str, int, str]] = set()
        self._wakes: list[_Wake] = []
        # Item left by a switch → where its pass or hold went (follow).
        self._followed: dict[str, str] = {}
        # Whom a wake is being typed to now (None: the orchestrator).
        self._waking: set[tuple[str, str] | None] = set()
        # The record an engine restart reports (claims_path); None: none.
        self._path: Path | None = None
        self._recorded: str | None = None
        engine.actionables.add_detector(self.items)
        engine.actionables.on_dismiss.append(self._dismissed)

    @property
    def clock(self) -> Callable[[], float]:
        return self._engine.status.clock

    def orchestrator_alive(self) -> bool:
        return self._engine.has_agent(ORCHESTRATOR_KEY)

    def agent_alive(self, slot: tuple[str, str]) -> bool:
        """Whether the agent ``(worktree, id)`` has a live process."""
        session = self._engine.get_session(*slot)
        return session is not None and bool(getattr(session, "running", False))

    def holder_alive(self, claim: Claim) -> bool:
        slot = claim.holder_slot
        return self.orchestrator_alive() if slot is None else self.agent_alive(slot)

    def get(self, key: str) -> dict[str, Any] | None:
        claim = self.active.get(key)
        return claim.to_dict() if claim is not None else None

    def get_hold(self, key: str) -> dict[str, Any] | None:
        hold = self.holds.get(key)
        return hold.to_dict() if hold is not None else None

    def filter(self, key: str, items: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
        """``key``'s inbox items left to the user while a pass or a hold
        lasts (all of them otherwise)."""
        # What the orchestrator handed back is the freshest word on the item.
        items = sorted(items, key=lambda i: i["kind"] != DELEGATION.name)
        hold = self.holds.get(key)
        if hold is not None and hold.auto and key not in self.active:
            return [i for i in items if i["id"] not in hold.items]
        if key in self.active or hold is not None:
            return [i for i in items if i["kind"] in USERS_KINDS]
        return items

    def held_by(self, key: str) -> dict[str, Any] | None:
        """Who holds ``key`` away from the user while :meth:`filter` hides
        its items: the user's pass first, then the orchestrator's hold."""
        claim = self.active.get(key) or self.holds.get(key)
        if claim is None:
            return None
        out = {"holder": claim.holder, "note": claim.note, "until": claim.until}
        if claim.holder_path:
            out["holder_path"] = claim.holder_path
        return out

    # --- Gestures ---

    def claim(self, key: str, *, ttl_s: Any = None, by: str = "user") -> Claim:
        """Hand ``key`` to the orchestrator for ``ttl_s`` seconds (the
        config's ``claim_ttl_s`` by default). A second pass renews it."""
        if not self.orchestrator_alive():
            raise ValueError(
                "No orchestrator is running: start one, then pass the item to it"
            )
        row = self._engine.status.row(key)
        if row is None:
            raise ValueError(f"No work item {key!r}")
        if row["ball"] == "done":
            raise ValueError(f"{key} is done: nothing to pass")
        fields = self._engine.status.fields_of(key)
        if not fields.get("passable", True):
            verb = fields.get("verb") or "this"
            raise ValueError(
                f"{verb} on {row.get('branch') or key} is yours: the orchestrator cannot "
                "act on it (approve, answer, decide, review, merge and confirm stay yours)"
            )
        if ttl_s is None:
            ttl_s = self._engine.config.orchestrator.claim_ttl_s
        if isinstance(ttl_s, bool) or not isinstance(ttl_s, (int, float)):
            raise ValueError("ttl_s must be a number of seconds")
        if not MIN_TTL <= ttl_s <= MAX_TTL:
            raise ValueError(f"ttl_s must be between {MIN_TTL:g} and {MAX_TTL:g}")
        now = self.clock()
        allowed = (*self._engine.first_responder.away_allowed(), "mark")
        claim = Claim(key, row["worktree_path"], now, now + float(ttl_s), by, allowed=allowed)
        self.active[key] = claim
        self.returned.pop(key, None)
        self._engine.events.emit(CLAIM_CREATED, {"claim": claim.to_dict()})
        actor = "user" if by == "user" else "engine"
        self._engine.overlay.add(key, "delegate", actor, "passed to the orchestrator until "
                                 + time.strftime("%H:%M", time.localtime(claim.until)))
        self._wakes = [w for w in self._wakes if w.key != key]
        self._wakes.append(_Wake(key, wake_text(claim), now))
        self._changed()
        return claim

    def hold(
        self, key: str, note: Any, *, ttl_s: Any = None, by: str = "orchestrator",
        items: tuple[str, ...] = (), wake: str | None = None,
        row: dict[str, Any] | None = None, agent: str = "",
        holder: str = HOLDER, holder_path: str = "",
    ) -> Claim:
        """The orchestrator (or ``holder``, an agent ``agent:<id>`` in
        ``holder_path``) holds ``key`` itself for ``ttl_s`` seconds
        (:data:`HOLD_TTL` by default, at most :data:`MAX_HOLD_TTL`) while it
        verifies or waits; a second hold renews it."""
        slot = agent_slot(holder, holder_path)
        if slot is None:
            holder, holder_path = HOLDER, ""
            if not self.orchestrator_alive():
                raise ValueError("No orchestrator is running")
        elif not self.agent_alive(slot):
            raise ValueError(f"{holder_name(holder)} is not running")
        if not isinstance(note, str) or not note.strip():
            raise ValueError("note is required: what you are doing (shown on the row)")
        if row is None:
            row = self._engine.status.row(key)
        if row is None:
            raise ValueError(f"No work item {key!r}")
        if row["ball"] == "done":
            raise ValueError(f"{key} is done: nothing to hold")
        if key in self._engine.overlay.kept:
            raise ValueError(f"{key} is kept for the user: not yours to hold")
        if ttl_s is None:
            ttl_s = HOLD_TTL
        if isinstance(ttl_s, bool) or not isinstance(ttl_s, (int, float)):
            raise ValueError("ttl_s must be a number of seconds")
        if not MIN_TTL <= ttl_s <= MAX_HOLD_TTL:
            raise ValueError(f"ttl_s must be between {MIN_TTL:g} and {MAX_HOLD_TTL:g}")
        now = self.clock()
        note = " ".join(note.split())[:HOLD_NOTE_CHARS]
        hold = Claim(key, row["worktree_path"], now, now + float(ttl_s), by,
                     kind="hold", note=note, items=items, agent=agent, holder=holder,
                     holder_path=holder_path)
        self.holds[key] = hold
        self.returned.pop(key, None)
        self._engine.events.emit(HOLD_CREATED, {"hold": hold.to_dict()})
        until = time.strftime("%H:%M", time.localtime(hold.until))
        actor = "engine" if by == "engine" else holder
        the = "the " if slot is None else ""
        self._engine.overlay.add(key, "delegate", actor,
                                 f"held by {the}{hold.holder_name} until {until}: {note}")
        if wake is not None:
            self._wakes = [w for w in self._wakes if w.key != key]
            self._wakes.append(_Wake(key, hold_wake_text(hold, wake), now, slot))
        self._changed()
        return hold

    def auto_hold(self, items: Iterable[dict[str, Any]], now: float) -> None:
        """Hold the finished work (``done``, ``review``) of a worker for
        whoever spawned it: the agent that did (while it runs), else the
        orchestrator (while it runs), else nobody (the user's). Once per
        occurrence and agent turn, while the worktree and the worker are
        there."""
        ttl = self._engine.config.orchestrator.hold_spawned_ttl_min * 60
        if ttl <= 0:
            return
        engine = self._engine
        overlay = engine.overlay
        alive: bool | None = None
        paths: set[str] | None = None
        for item in items:
            key = item["work_item"]
            if item["kind"] not in AUTO_HOLD_KINDS or key is None:
                continue
            if item["occurrence"] in self._auto_seen:
                continue
            spawned = overlay.spawners(key)
            workers = list(spawned)
            agent = item.get("agent_id")
            if not workers or (agent is not None and agent not in workers):
                continue
            if key in self.active or key in self.holds or key in overlay.kept \
                    or key in overlay.closed:
                continue
            path = item["worktree_path"]
            if paths is None:
                paths = self._paths()
            if path not in paths:
                continue
            # A stopped worker: nothing for its spawner to verify.
            live = [a for a in (agent,) if a is not None] or workers
            live = [a for a in live if a in engine.agent_ids(path)]
            if not live:
                continue
            who = live[-1]
            state = engine.agent_states(path).get(who)
            if item["kind"] == "done" and state is not None and not state.turned:
                # At its prompt before any turn (a user rule's done may not
                # say agent.turned): it has finished nothing yet.
                continue
            turn = (path, who, engine.status.turn(path, who), item["kind"])
            if turn in self._auto_turns:
                continue
            by, parent_path = spawned[who]
            holder, holder_path = HOLDER, ""
            parent = agent_slot(by, parent_path)
            if moved_since_spawn(engine, key, who):
                # Phase H4: the item moved after this worker was spawned:
                # its finished turns are the new owner chain's, not its
                # spawner's (who spawned it stays on record).
                parent = None
            if parent is not None and parent != (path, who) and self.agent_alive(parent):
                holder, holder_path = by, parent_path
            elif hierarchy_mod.enabled(engine):
                # Phase H2b: the item's owner, else the nearest alive
                # orchestrator above it; none running: the user's.
                first = hierarchy_mod.responders(engine, key)
                if not first:
                    continue
                if first[0] != hierarchy_mod.MAIN:
                    holder = hierarchy_mod.ref(first[0])
                    holder_path = hierarchy_mod.session_key(first[0])
            else:
                # Its spawner is the orchestrator, or an agent that is gone:
                # the orchestrator's, while it runs; else the user's.
                if alive is None:
                    alive = self.orchestrator_alive()
                if not alive:
                    continue
            self._auto_seen.add(item["occurrence"])
            self._auto_turns.add(turn)
            what = "agent finished" if item["kind"] == "done" else "changes requested"
            try:
                self.hold(
                    key, f"checking agent {who}'s work", ttl_s=max(MIN_TTL, min(ttl, MAX_HOLD_TTL)),
                    by="engine", items=(item["id"],), agent=who,
                    row={"worktree_path": path, "ball": "you"},
                    wake=f"agent {who} (spawned by you) — {what}: {item['state']}",
                    holder=holder, holder_path=holder_path,
                )
            except ValueError as e:
                log.info("not holding %s for its spawner: %s", key, e)

    def clear(self, key: str) -> Claim:
        """The user takes the item back: the pass or the hold ends, nothing
        is raised."""
        claim = self.active.pop(key, None)
        if claim is None:
            claim = self.holds.pop(key, None)
        if claim is None:
            raise ValueError(f"{key} is not with the orchestrator")
        self._wakes = [w for w in self._wakes if w.key != key]
        self._engine.events.emit(
            CLAIM_RELEASED,
            {"key": key, "outcome": "taken_back", "note": "", "claim": claim.to_dict()},
        )
        self._changed()
        return claim

    def take_back(self, key: str) -> Claim:
        """The user undoes a pass: the claim ends (a hold is left alone)."""
        claim = self.active.pop(key, None)
        if claim is None:
            raise ValueError(f"{key} is not passed to the orchestrator: nothing to undo")
        self._wakes = [w for w in self._wakes if w.key != key]
        self._engine.events.emit(
            CLAIM_RELEASED,
            {"key": key, "outcome": "taken_back", "note": "", "claim": claim.to_dict()},
        )
        self._changed()
        return claim

    def release(self, key: str, outcome: str, note: str = "", *,
                holder: str = HOLDER, holder_path: str = "") -> Claim | None:
        """The orchestrator (or ``holder``, an agent in ``holder_path``) ends
        its pass or hold: ``done``, or ``returned`` to the user's Round with
        ``note``. The note shows on the row and on the timeline either way.
        None when nothing holds ``key`` (any more: released, lapsed, its
        worktree gone); an unknown key, or one another holds, is an error."""
        if outcome not in OUTCOMES:
            raise ValueError(f"outcome must be one of {', '.join(OUTCOMES)}")
        key = self.current(key)
        held = self.active.get(key) or self.holds.get(key)
        if held is None:
            if self._engine.status.row(key) is None:
                raise ValueError(f"No work item {key!r}")
            return None
        if agent_slot(holder, holder_path) != held.holder_slot or (
                held.holder_slot is None and holder != HOLDER):
            where = f" ({held.holder_path})" if held.holder_path else ""
            the = "the " if held.holder == HOLDER else ""
            raise ValueError(f"Only {the}{held.holder_name}{where} releases {key}: it holds it")
        claim = self.active.pop(key, None)
        if claim is None:
            claim = self.holds.pop(key)
        note = " ".join(note.split())[:NOTE_CHARS]
        now = self.clock()
        self._wakes = [w for w in self._wakes if w.key != key]
        overlay = self._engine.overlay
        if outcome == "returned":
            self.returned[key] = Returned(claim, "returned", now, note)
        elif claim.auto:
            # Verified: what it held is not the user's any more.
            for item_id in claim.items:
                try:
                    self._engine.actionables.mark(item_id, "dismiss", by=HOLDER)
                except ValueError:
                    pass
        overlay.release(key, outcome, note, now, by=claim.holder)
        what = "handed back" if outcome == "returned" else "done"
        who = claim.holder_name
        overlay.add(key, "delegate", claim.holder, f"{who} {what}: {note}" if note
                    else f"{who} {what}")
        self._engine.status.by(key, claim.holder)
        self._engine.events.emit(
            CLAIM_RELEASED,
            {"key": key, "outcome": outcome, "note": note, "claim": claim.to_dict()},
        )
        self._changed()
        return claim

    def end_hold(self, key: str, why: str) -> Claim | None:
        """The engine ends the orchestrator's hold on ``key`` (an answer to
        a brief there, an escalation to the user): a ``hold ended: <why>``
        timeline line, nothing comes back to the user. None with no hold."""
        hold = self.holds.pop(key, None)
        if hold is None:
            return None
        self._wakes = [w for w in self._wakes if w.key != key]
        self._engine.overlay.add(key, "delegate", "engine", f"hold ended: {why}")
        self._engine.events.emit(
            CLAIM_RELEASED, {"key": key, "outcome": "done", "note": why, "claim": hold.to_dict()}
        )
        self._changed()
        return hold

    # --- A worktree that switched branch ---

    def follow(self, keys: dict[str, str]) -> None:
        """Passes, holds and what came back move to their worktree's item
        now (``keys``: worktree path → key)."""
        moved = []
        for table in (self.active, self.holds, self.returned):
            for key, entry in list(table.items()):
                claim = entry.claim if isinstance(entry, Returned) else entry
                now = keys.get(claim.worktree_path or "")
                if now is not None and now != key:
                    moved.append((table, now, claim, table.pop(key)))
        if not moved:
            return
        for table, now, claim, entry in moved:
            old = claim.key
            if now in table:
                continue  # another worktree at the same detached commit
            claim.key = now
            table[now] = entry
            self._followed.pop(now, None)
            self._followed[old] = now
            for wake in self._wakes:
                if wake.key == old:
                    wake.key = now
                    wake.text = wake.text.replace(f"Item {old}:", f"Item {now}:", 1)
        self._changed()

    def current(self, key: str) -> str:
        """Where the pass or hold made on ``key`` is now: ``key`` itself, or
        the item its worktree switched to when ``key`` has no worktree."""
        now, seen = key, {key}
        while now not in self.active and now not in self.holds:
            nxt = self._followed.get(now)
            if nxt is None or nxt in seen:
                return key
            seen.add(nxt)
            now = nxt
        return now if now == key or self._engine.status.path_of(key) is None else key

    def _changed(self) -> None:
        self._engine.status.mark_dirty()
        self.record()

    # --- Across a restart ---

    def _records(self) -> list[dict[str, Any]]:
        out = []
        for claim in (*self.active.values(), *self.holds.values()):
            entry: dict[str, Any] = {
                "key": claim.key, "kind": claim.kind, "holder": claim.holder,
                "note": claim.note, "until": claim.until,
                "worktree_path": claim.worktree_path,
            }
            if claim.holder_path:
                entry["holder_path"] = claim.holder_path
            out.append(entry)
        return sorted(out, key=lambda e: (e["key"], e["kind"]))

    def record(self) -> None:
        """Write which items are passed or held now (only when it changed),
        at once: an engine that crashes still reports them at its next
        start."""
        if self._path is None:
            return
        text = json.dumps({"version": RECORD_VERSION, "claims": self._records()},
                          indent=1, sort_keys=True)
        if text == self._recorded:
            return
        try:
            self._path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            _atomic_write(self._path, text.encode())
            self._recorded = text
        except OSError as e:
            log.warning("could not record passes and holds in %s: %s", self._path, e)

    def open(self, path: Path | str) -> None:
        """Keep the record in ``path``: report what the last engine passed
        or held and this one does not (it ended with that engine), then
        record what this one holds. Open it after the overlay."""
        self._path = Path(path)
        try:
            data = json.loads(self._path.read_text())
        except FileNotFoundError:
            data = None
        except (OSError, ValueError) as e:
            log.warning("could not read passes and holds from %s: %s", self._path, e)
            data = None
        records = data.get("claims") if isinstance(data, dict) \
            and data.get("version") == RECORD_VERSION else None
        if isinstance(records, list):
            self._report_restart([r for r in records if isinstance(r, dict)])
        self.record()

    def _report_restart(self, records: list[dict[str, Any]]) -> None:
        now = self.clock()
        paths = self._paths()
        overlay = self._engine.overlay
        for record in records:
            key = record.get("key")
            if not isinstance(key, str) or key in self.active or key in self.holds:
                continue
            path = record.get("worktree_path")
            if path is not None and path not in paths:
                # Its worktree went: nothing to say, as while it ran.
                continue
            until = record.get("until")
            lapsed = isinstance(until, (int, float)) and until <= now
            step, note = restart_texts(record, lapsed)
            holder = record.get("holder") if isinstance(record.get("holder"), str) \
                else HOLDER
            overlay.add(key, "delegate", "engine", step)
            overlay.release(key, RESTART_OUTCOME, note, now, by=holder)
            log.info("%s: %s", key, step)
        self._engine.status.mark_dirty()

    # --- On each status pass ---

    def check(self, now: float) -> None:
        """Lapse what expired or lost its orchestrator; wake the orchestrator
        if it is idle and something waits for it."""
        if not self.active and not self.holds:
            self._wakes.clear()
            return
        alive = self.orchestrator_alive()
        chained = hierarchy_mod.enabled(self._engine)
        paths = self._paths()
        for table in (self.active, self.holds):
            for key, claim in list(table.items()):
                if claim.worktree_path is not None and claim.worktree_path not in paths:
                    # The work item is gone (worktree removed): nothing to
                    # return, nothing to wake the orchestrator for.
                    self._drop(key, table)
                elif claim.agent and claim.agent not in self._engine.agent_ids(
                        claim.worktree_path or ""):
                    # Its agent was stopped: nothing left to verify.
                    self._drop(key, table)
                elif claim.holder_slot is not None and not self.agent_alive(claim.holder_slot):
                    target = self._fallback(claim) if chained else \
                        (hierarchy_mod.MAIN if alive else None)
                    if target is not None and now < claim.until:
                        self._to_orchestrator(claim, now, target)
                    else:
                        self._lapse(key, "orchestrator_gone", now, table)
                elif claim.holder_slot is None and not alive:
                    self._lapse(key, "orchestrator_gone", now, table)
                elif now >= claim.until:
                    self._lapse(key, "expired", now, table)
        if self._wakes:
            self._wake()

    def _fallback(self, claim: Claim) -> str | None:
        """Phase H2b: who takes the hold of a holder that is gone: a project
        orchestrator's parent (up to main), an agent's the item's owner
        chain; only a running one; None: the user."""
        engine = self._engine
        gone = hierarchy_mod.parse_ref(claim.holder)
        if gone is not None:
            for record in engine.hierarchy.ancestors(gone)[1:]:
                if hierarchy_mod.alive(engine, record.id):
                    return record.id
            return None
        first = hierarchy_mod.responders(engine, claim.key)
        return first[0] if first else None

    def _to_orchestrator(self, claim: Claim, now: float,
                         target: str = hierarchy_mod.MAIN) -> None:
        """A hold whose holder (an agent, a project orchestrator) is gone:
        ``target``'s now (main by default), until the same time, and it is
        woken with the same line."""
        gone = claim.holder_name
        if target == hierarchy_mod.MAIN:
            claim.holder, claim.holder_path = HOLDER, ""
            slot = None
        else:
            claim.holder = hierarchy_mod.ref(target)
            claim.holder_path = hierarchy_mod.session_key(target)
            slot = (claim.holder_path, "")
        until = time.strftime("%H:%M", time.localtime(claim.until))
        the = "the " if slot is None else ""
        self._engine.overlay.add(claim.key, "delegate", "engine",
                                 f"{gone} is gone: held by {the}{claim.holder_name} until {until}")
        self._wakes = [w for w in self._wakes if w.key != claim.key]
        text = hold_wake_text(claim, f"{gone}, which held it ({claim.note}), is gone")
        self._wakes.append(_Wake(claim.key, text, now, slot))
        self._engine.events.emit(HOLD_CREATED, {"hold": claim.to_dict()})
        self._changed()

    def _paths(self) -> set[str]:
        """The worktrees there now (the main checkout among them)."""
        return {w.path for w in self._engine.worktrees if not w.is_bare}

    def _drop(self, key: str, table: dict[str, Claim]) -> None:
        del table[key]
        self._wakes = [w for w in self._wakes if w.key != key]
        self._changed()

    def _lapse(self, key: str, reason: str, now: float,
               table: dict[str, Claim] | None = None) -> None:
        claim = (self.active if table is None else table).pop(key)
        self._wakes = [w for w in self._wakes if w.key != key]
        self.returned[key] = Returned(claim, reason, now)
        back = self.returned[key]
        self._engine.overlay.add(key, "delegate", "engine", f"back to you: {back.state}")
        self._engine.events.emit(
            CLAIM_LAPSED, {"key": key, "reason": reason, "claim": claim.to_dict()}
        )
        self._changed()

    def _idle(self, target: tuple[str, str] | None) -> bool:
        """Whether the orchestrator (None) or the agent ``target`` is between
        turns."""
        if target is None:
            states = self._engine.agent_states(ORCHESTRATOR_KEY)
            return bool(states) and all(
                s.status.value in _IDLE or s.at_prompt_on_background for s in states.values()
            )
        state = self._engine.agent_states(target[0]).get(target[1])
        return state is not None and (
            state.status.value in _IDLE or state.at_prompt_on_background
        )

    def _orchestrator_idle(self) -> bool:
        return self._idle(None)

    def retry(self) -> None:
        """Try again the lines a person's typing held back (notices.py)."""
        if self._wakes:
            self._wake()

    def _wake(self) -> None:
        """Send the waiting lines to whom they wake (the orchestrator, or the
        agent that holds) once its turn is over, never in the middle of one,
        and never over what a person has typed. A line stays queued until it
        is typed."""
        # Only what still waits for it: a line whose pass or hold ended is moot.
        self._wakes = [w for w in self._wakes if w.key in self.active or w.key in self.holds]
        targets: dict[tuple[str, str] | None, list[_Wake]] = {}
        for w in self._wakes:
            targets.setdefault(w.slot, []).append(w)
        for target, wakes in targets.items():
            self._wake_one(target, wakes)

    def _wake_one(self, target: tuple[str, str] | None, wakes: list[_Wake]) -> None:
        if target in self._waking or not self._idle(target):
            return
        if target is None:
            if not self.orchestrator_alive():
                return
            agent_ids = self._engine.agent_ids(ORCHESTRATOR_KEY)
            if not agent_ids:
                return
            slot = (ORCHESTRATOR_KEY, agent_ids[0])
        else:
            if not self.agent_alive(target):
                return
            slot = target
        keys = [w.key for w in wakes]
        notices = self._engine.notices
        if notices.blocked(slot, keys):
            return
        text = "\n".join(w.text for w in wakes)
        self._waking.add(target)
        who = "the orchestrator" if target is None else f"agent {target[1]} in {target[0]}"

        async def send() -> None:
            try:
                if await notices.deliver(slot, text, keys):
                    self._wakes = [w for w in self._wakes if all(w is not x for x in wakes)]
            except (ValueError, OSError) as e:
                log.warning("could not wake %s: %s", who, e)
            finally:
                self._waking.discard(target)

        try:
            self._engine._spawn(send())
        except RuntimeError:  # no loop (a sync test): try on the next pass
            self._waking.discard(target)

    # --- What comes back to the user ---

    def items(self, snap: Snapshot) -> Iterable[Item]:
        for key, back in self.returned.items():
            path = back.claim.worktree_path
            yield Item(
                f"Delegation:{path or key}",
                DELEGATION.name,
                back.state,
                label="Orchestrator",
                detail=back.detail,
                work_item=key,
                worktree_path=path,
                # Handed back on purpose: the user's, the PR merged or not.
                asks=back.reason == "returned",
            )

    def _dismissed(self, item: Item) -> Callable[[], None] | None:
        if item.kind != DELEGATION.name or item.work_item is None:
            return None
        key = item.work_item
        back = self.returned.pop(key, None)
        if back is None:
            return None

        def undo() -> None:
            self.returned.setdefault(key, back)

        return undo

    # --- What the user sees of the orchestrator ---

    def queue(self) -> list[dict[str, Any]]:
        """The orchestrator's passes and holds in force (an agent's hold is
        not its), soonest ``until`` first: ``{key, kind: pass | hold, note,
        until, by, auto}``."""
        out = [
            {"key": c.key, "kind": c.kind, "note": c.note, "until": c.until, "by": c.by,
             "auto": c.auto}
            for c in (*self.active.values(), *self.holds.values())
            if c.holder == HOLDER
        ]
        return sorted(out, key=lambda c: (c["until"], c["key"]))
