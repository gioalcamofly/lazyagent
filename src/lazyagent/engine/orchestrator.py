"""The orchestrator as first responder (proposal 0013 "The orchestrator",
docs/design/inbox-plan.md §5c, I4).

The engine owns state; the orchestrator is a delegate that acts on one item
at a time inside limits the engine enforces here. With no orchestrator
running, everything goes to the user, as before.

- **Routing.** A worker's brief (``request_decision``) or plain question (an
  agent in ``waiting_for_user``) goes to the orchestrator first when one is
  alive, the item's mandate is not ``none`` (the user's "keep for me"), the
  answer is not ``reversible: no`` (the mandate says escalate in both
  columns, so the user gets it at once), and the caps are not reached. The
  brief is then held by the orchestrator (``holder: "orchestrator"``): it
  leaves the user's inbox, the row reads "orchestrator · looking", and the
  orchestrator is woken through the same queue as review replies (sent
  when its turn is over, never mid-turn) with one fixed line. Nothing
  wakes it on a timer. A tool-permission approval is never routed.
- **Resolution.** ``decision_answer`` (checked against the mandate and the
  caps) or ``decision_escalate`` (to the user's zone by class, with an
  optional suggestion). After ``[orchestrator] escalate_after_min`` (10)
  the engine escalates on its own ("orchestrator did not answer"); at once
  when the orchestrator exits or the user keeps the item.
- **Presence and mandate.** ``present`` while a client reported user input
  in the last ``away_after_min`` (15) minutes, or the user's override; no
  UI connected is ``away``. The allowlist per presence is
  :data:`AWAY_ACTIONS` / :data:`PRESENT_ACTIONS`; ``[orchestrator]
  away_allow`` and ``allow_outward`` only shorten it. :data:`NEVER_ALONE`
  is fixed here. A claim (Pass to orchestrator) carries the away list it
  was made with. The engine enforces only its own methods (answers,
  spawns, worktree removal); direct tracker or ``gh`` calls bypass it.
- **Log and revert.** Every orchestrator answer or action adds a timeline
  entry ``{actor: orchestrator, mandate, action, reason, inverse?}`` and a
  line in the worker's notes (Decisions). ``decision_revert`` (the user's)
  sends the worker the override and runs the recorded inverses: stop an
  agent the orchestrator spawned for the item; reset the branch to the
  commit it had when the answer was given, only while those commits are on
  no remote, the worktree has no running agent and ``git reset --keep``
  can keep local changes (otherwise it is recorded as skipped).
- **Caps.** ``max_decisions_per_item_day`` (3) and ``max_decisions_day``
  (20): past either, items go to the user (To sit down with) for the rest
  of the (local) day. ``auto_actions`` and ``auto_reverted`` are counted
  per day and shown in ``status_list`` counts.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from lazyagent.engine import hierarchy as hierarchy_mod
from lazyagent.engine.decisions import OWN, RETIRE
from lazyagent.engine.decisions import asker as _asker
from lazyagent.engine.decisions import orch_actor
from lazyagent.engine.hierarchy import MAIN
from lazyagent.engine.overlay import one_line
from lazyagent.engine.registry import ORCHESTRATOR_KEY

if TYPE_CHECKING:
    from lazyagent.engine.engine import Engine

log = logging.getLogger(__name__)

DECISION_ANSWERED = "decision.answered"

# §5c's mandate table, by action. Present: what the orchestrator does on
# its own while the user is around; the rest of AWAY_ACTIONS it proposes
# (decision_escalate with a suggestion).
AWAY_ACTIONS = (
    "answer_quick",  # reversible: yes, class quick
    "answer_reversible",  # reversible: yes, class deep
    "answer_partly",  # reversible: partly (or not given)
    "relay",
    "restore_owner",
    "ci_rerun",
    "rebase_via_owner",
    "spawn_worker",
    "next_project_task",
    # File an attestation that a nondeterministic check's red is not the
    # branch's (engine/attest.py): it may make Merge appear, never merge.
    "attest_ci",
)
PRESENT_ACTIONS = ("answer_quick", "relay", "restore_owner", "ci_rerun")
# A part orchestrator's default (phase H6): quick briefs only.
PART_NOT_BY_DEFAULT = ("answer_reversible", "answer_partly")
# Outward but routine, as its instructions say (best effort: the engine
# cannot see these calls).
OUTWARD_KINDS = ("tracker", "github_comment", "pr_create")
# Never alone, whatever the config says.
NEVER_ALONE = (
    "merge_default_branch",
    "publish",
    "force_push_shared",
    "delete_unpushed",
    "close_reopen_pr",
)
MODES = ("auto", "present", "away")

REASON_CHARS = 300
COMMENT_CHARS = 500
NOTE_CHARS = 200
CHOICE_CHARS = 200

# What orchestrator_actions lists of its timeline entries.
ACTION_KINDS = ("action", "decision", "delegate")

LOOKING = "orchestrator · looking"
DID_NOT_ANSWER = "orchestrator did not answer"
GONE = "orchestrator gone"
KEPT = "kept for you"


def wake_text(record: dict[str, Any]) -> str:
    kind = "question" if record.get("source") == "question" else "decision"
    return f"Item {record['key']}: {kind} {record['id']}. Read it with status_list / decision_get."


def holder_id(record: dict[str, Any]) -> str:
    """The orchestrator holding a routed ``record``: ``routed.holder_id``
    (phase H2b, with ``[hierarchy] enabled``), else main."""
    return (record.get("routed") or {}).get("holder_id") or MAIN


def actor(orch_id: str) -> str:
    """The timeline actor of an orchestrator: ``orchestrator`` (main),
    ``orch:<id>``."""
    return orch_actor(orch_id)


def answer_action(record: dict[str, Any]) -> str | None:
    """The mandate row an answer to ``record`` falls in; None: escalate
    (``reversible: no``). Not given counts as ``partly``."""
    reversible = record["brief"].get("reversible")
    if reversible == "no":
        return None
    if reversible == "yes":
        return "answer_quick" if record["class"] == "quick" else "answer_reversible"
    return "answer_partly"


def _day(now: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(now))


class Presence:
    """Whether the user is around: ``auto`` follows the clients' input
    reports, ``present`` / ``away`` is the user's override; no UI
    connected is always away."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self.mode = "auto"
        self.input_at: float | None = None
        self._effective: str | None = None
        self.since: float | None = None
        # Tests: whether a UI is connected (else the engine's servers say).
        self.connected: Callable[[], bool] | None = None

    def _connected(self) -> bool:
        if self.connected is not None:
            return self.connected()
        return self._engine.ui_connected()

    def report(self, input_at: Any, now: float) -> None:
        if isinstance(input_at, bool) or not isinstance(input_at, (int, float)):
            raise ValueError("input_at must be a Unix time (seconds)")
        at = min(float(input_at), now)
        if self.input_at is None or at > self.input_at:
            self.input_at = at

    def set(self, mode: Any) -> None:
        if mode not in MODES:
            raise ValueError(f"mode must be one of {', '.join(MODES)}")
        self.mode = mode

    def effective(self, now: float) -> str:
        if not self._connected():
            effective = "away"
        elif self.mode != "auto":
            effective = self.mode
        else:
            window = self._engine.config.orchestrator.away_after_min * 60
            recent = self.input_at is not None and now - self.input_at < window
            effective = "present" if recent else "away"
        if effective != self._effective:
            self._effective = effective
            self.since = now
        return effective

    def to_dict(self, now: float) -> dict[str, Any]:
        effective = self.effective(now)
        return {"mode": self.mode, "effective": effective, "since": self.since}


@dataclass
class _Letter:
    slot: tuple[str, str]
    text: str
    tag: str | None = None
    on_sent: Callable[[], None] | None = None
    on_gone: Callable[[], None] | None = None
    # The work item it is about, for a line to the orchestrator.
    key: str | None = None
    # A last look right before it is typed: its text then, or None: drop it
    # (its sender posts it again if it still has to go).
    before: Callable[[], Awaitable[str | None]] | None = None
    # Dropped after it left the queue: not typed unless it is being typed.
    dropped: bool = False


def _keys(letters: list[_Letter]) -> list[str]:
    return list(dict.fromkeys(x.key for x in letters if x.key))


class Mailbox:
    """Lines for agents, sent once the agent's turn is over (never in the
    middle of one) and the prompt holds nothing of a person's (notices.py):
    the review-reply delivery path."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._letters: list[_Letter] = []
        self._sending: set[tuple[str, str]] = set()
        # Typed into the agent's terminal right now.
        self._in_flight: list[_Letter] = []

    def post(self, slot: tuple[str, str], text: str, **kw: Any) -> None:
        self._letters.append(_Letter(slot, text, **kw))

    def drop(self, tag: str) -> None:
        self._letters = [x for x in self._letters if x.tag != tag]
        for letter in self._in_flight:
            # A last look may take seconds, with the whole batch out here.
            if letter.tag == tag:
                letter.dropped = True

    def has(self, tag: str) -> bool:
        return any(x.tag == tag for x in self._letters)

    def pending(self, tag: str) -> bool:
        """Waiting, or being typed now."""
        return self.has(tag) or any(x.tag == tag for x in self._in_flight)

    def amend(self, tag: str, text: str) -> bool:
        """Rewrite a letter still waiting; False when none is."""
        for letter in self._letters:
            if letter.tag == tag:
                letter.text = text
                return True
        return False

    def send_now(self, slot: tuple[str, str]) -> bool:
        """Type ``slot``'s letters now, idle or not, draft or not (the user's
        Send anyway); False when there are none, or they are being typed."""
        letters = [x for x in self._letters if x.slot == slot]
        if not letters or slot in self._sending:
            return False
        self._send(slot, letters, force=True)
        return True

    def ready(self, slot: tuple[str, str]) -> bool:
        """``slot``'s letters go on the next flush: its agent is free, and
        no one has text at its prompt."""
        return self._idle(slot) is True and not self._held(slot) \
            and not self._engine.notices.why(slot)

    def typing(self, path: str) -> bool:
        """A letter is being typed to an agent in ``path``."""
        return any(slot[0] == path for slot in self._sending)

    def _held(self, slot: tuple[str, str]) -> bool:
        """A reviewer reads the worktree: its agent hears nothing new until
        the review is over (engine/owner_review.py)."""
        return self._engine.owner_review.holds(slot)

    def _idle(self, slot: tuple[str, str]) -> bool | None:
        """True idle, False busy, None gone."""
        from lazyagent.engine.status import _IDLE

        path, agent_id = slot
        if agent_id not in self._engine.agent_ids(path):
            return None
        state = self._engine.agent_states(path).get(agent_id)
        if state is None:
            return False
        idle = set(_IDLE)
        if hierarchy_mod.session_orch(path) is None:
            # A worker at a question waits for exactly this.
            idle.add("waiting_for_user")
        return state.status.value in idle or state.at_prompt_on_background

    def flush(self) -> None:
        slots: dict[tuple[str, str], list[_Letter]] = {}
        for letter in self._letters:
            slots.setdefault(letter.slot, []).append(letter)
        for slot, letters in slots.items():
            if slot in self._sending:
                continue
            idle = self._idle(slot)
            if idle is None:
                self._letters = [x for x in self._letters if x.slot != slot]
                for letter in letters:
                    if letter.on_gone is not None:
                        letter.on_gone()
                continue
            if not idle or self._held(slot) or self._engine.notices.blocked(slot, _keys(letters)):
                continue
            self._send(slot, letters)

    def _send(
        self, slot: tuple[str, str], letters: list[_Letter], *, force: bool = False
    ) -> None:
        self._letters = [x for x in self._letters if x.slot != slot]
        self._sending.add(slot)
        self._in_flight.extend(letters)
        engine = self._engine

        def landed() -> None:
            self._sending.discard(slot)
            self._in_flight = [x for x in self._in_flight if x.slot != slot]

        def back() -> None:
            self._letters = [x for x in letters if not x.dropped] + self._letters

        async def send() -> None:
            nonlocal letters
            try:
                if any(x.before is not None for x in letters):
                    letters = await self._last_look(letters)
                    if not letters:
                        return
                    if not force and (self._idle(slot) is not True or self._held(slot)):
                        # A turn or a review started meanwhile, or it is gone.
                        back()
                        return
                text = "\n".join(x.text for x in letters)
                if force:
                    await engine.send_agent_input(slot[0], slot[1], text)
                    engine.notices.delivered(slot)
                elif not await engine.notices.deliver(slot, text, _keys(letters)):
                    back()
                    return
            except (ValueError, OSError) as e:
                log.warning("could not send to %s/%s: %s", slot[0], slot[1] or "orchestrator", e)
                back()
            else:
                for letter in letters:
                    if letter.on_sent is not None:
                        letter.on_sent()
            finally:
                landed()

        try:
            engine._spawn(send())
        except RuntimeError:  # no loop (a sync test): on the next pass
            landed()
            back()

    async def _last_look(self, letters: list[_Letter]) -> list[_Letter]:
        out = []
        for letter in letters:
            if letter.before is not None:
                text = await letter.before()
                if text is None:
                    continue
                letter.text = text
            out.append(letter)
        return [x for x in out if not x.dropped]


class FirstResponder:
    """The engine's first-responder rules; see the module docstring."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self.presence = Presence(engine)
        self.mailbox = Mailbox(engine)

    @property
    def clock(self) -> Callable[[], float]:
        return self._engine.status.clock

    @property
    def _config(self) -> Any:
        return self._engine.config.orchestrator

    def alive(self) -> bool:
        return self._engine.has_agent(ORCHESTRATOR_KEY)

    # --- Mandate ---

    def away_allowed(self, orch_id: str = MAIN) -> tuple[str, ...]:
        """What ``orch_id`` may do alone while the user is away: ``[orchestrator]
        away_allow``, and for a project orchestrator also ``[hierarchy.mandate.project]
        away_allow``; for a part, also ``[hierarchy.mandate.part] away_allow``
        (default: no reversible or partly reversible deep answers). A child's
        list is a subset of its parent's."""
        allow = self._config.away_allow
        out = AWAY_ACTIONS if allow is None else tuple(a for a in AWAY_ACTIONS if a in allow)
        if orch_id != MAIN:
            config = self._engine.config.hierarchy
            project = config.project_away_allow
            if project is not None:
                out = tuple(a for a in out if a in project)
            record = self._engine.hierarchy.get(orch_id)
            if record is not None and record.level == "part":
                part = config.part_away_allow
                out = tuple(a for a in out if a in part) if part is not None else \
                    tuple(a for a in out if a not in PART_NOT_BY_DEFAULT)
        return out

    def mandate(self, key: str, now: float | None = None, orch_id: str = MAIN) -> str:
        """``none`` (kept for the user), ``claim`` (passed to the
        orchestrator: main's only), else the presence: ``present`` or
        ``away``."""
        if key in self._engine.overlay.kept:
            return "none"
        if orch_id == MAIN and self._engine.claims.get(key) is not None:
            return "claim"
        return self.presence.effective(self.clock() if now is None else now)

    def verdict(self, action: str, key: str, now: float | None = None,
                orch_id: str = MAIN) -> tuple[str, str]:
        """``(allow | propose | refuse, mandate)`` for ``action`` on ``key``
        by ``orch_id`` (main by default)."""
        mandate = self.mandate(key, now, orch_id)
        if action in NEVER_ALONE or mandate == "none":
            return "refuse", mandate
        if action in OUTWARD_KINDS:
            return ("allow" if action in self._config.allow_outward else "refuse"), mandate
        if mandate == "claim":
            claim = self._engine.claims.get(key) or {}
            return ("allow" if action in claim.get("allowed", ()) else "propose"), mandate
        if action not in self.away_allowed(orch_id):
            return "propose", mandate
        if mandate == "away" or action in PRESENT_ACTIONS:
            return "allow", mandate
        return "propose", mandate

    # --- Today's counts ---

    def _today(self, now: float) -> dict[str, Any]:
        overlay = self._engine.overlay
        counts = overlay.orchestrator
        if counts.get("day") != _day(now):
            counts.clear()
            counts.update(day=_day(now), decisions=0, auto_actions=0, auto_reverted=0, items={})
            overlay.changed()
        return counts

    def counts(self, now: float) -> dict[str, int]:
        today = self._today(now)
        return {"auto_actions": today["auto_actions"], "auto_reverted": today["auto_reverted"]}

    def _counts_of(self, now: float, orch_id: str) -> dict[str, Any]:
        """Today's decision counts of ``orch_id``: main's are the day's own
        (as before the hierarchy), the others' under ``orchs``."""
        today = self._today(now)
        if orch_id == MAIN:
            return today
        mine = today.setdefault("orchs", {}).setdefault(orch_id, {"decisions": 0, "items": {}})
        return mine

    def decisions_today(self, now: float, orch_id: str = MAIN) -> int:
        """How many briefs ``orch_id`` answered today (read only)."""
        today = self._today(now)
        if orch_id == MAIN:
            return int(today.get("decisions") or 0)
        return int(((today.get("orchs") or {}).get(orch_id) or {}).get("decisions") or 0)

    def capped(self, key: str, now: float, orch_id: str = MAIN) -> str | None:
        """Why ``orch_id`` may decide nothing more on ``key`` today (the
        caps apply per orchestrator)."""
        today = self._counts_of(now, orch_id)
        per_item = self._config.max_decisions_per_item_day
        per_day = self._config.max_decisions_day
        if per_item and today["items"].get(key, 0) >= per_item:
            return f"{per_item} orchestrator decisions on this item today"
        if per_day and today["decisions"] >= per_day:
            return f"{per_day} orchestrator decisions today"
        return None

    def _count(self, now: float, *, key: str | None = None, decision: bool = False,
               reverted: bool = False, orch_id: str = MAIN) -> None:
        today = self._today(now)
        if reverted:
            today["auto_reverted"] += 1
        else:
            today["auto_actions"] += 1
        if decision and key is not None:
            mine = self._counts_of(now, orch_id)
            mine["decisions"] += 1
            mine["items"][key] = mine["items"].get(key, 0) + 1
        self._engine.overlay.changed()

    # --- Routing ---

    def route(self, record: dict[str, Any], now: float) -> None:
        """Called for a new brief before it is announced: hold it for the
        orchestrator when the rules allow, else leave it to the user (a
        capped one in To sit down with). With ``[hierarchy] enabled``: for
        the nearest alive orchestrator on the item's owner chain."""
        if hierarchy_mod.enabled(self._engine):
            self._route_chain(record, now)
            return
        key = record["key"]
        if not self.alive() or self.mandate(key, now) == "none":
            return
        if answer_action(record) is None:
            return
        capped = self.capped(key, now)
        if capped is not None:
            record["class"] = "deep"
            record["capped"] = capped
            return
        record["holder"] = "orchestrator"
        record["routed"] = {"at": now, "mandate": self.mandate(key, now)}
        self.mailbox.post((ORCHESTRATOR_KEY, ""), wake_text(record), tag=f"wake:{record['id']}",
                          key=record["key"])

    def _route_chain(self, record: dict[str, Any], now: float) -> None:
        """Phase H2b: the first responder is the item's owner, else the
        nearest alive orchestrator above it; one that reached its caps
        passes it one hop up at once."""
        key = record["key"]
        if self.mandate(key, now) == "none" or answer_action(record) is None:
            return
        chain = hierarchy_mod.responders(self._engine, key)
        if not chain:
            return
        oid: str | None = chain[0]
        capped = None
        while oid is not None:
            capped = self.capped(key, now, oid)
            if capped is None:
                break
            oid = hierarchy_mod.next_hop(self._engine, oid)
        if oid is None:
            record["class"] = "deep"
            record["capped"] = capped
            return
        self._assign(record, oid, now, hops=0)

    def _assign(self, record: dict[str, Any], oid: str, now: float, *, hops: int) -> None:
        """Hold ``record`` for ``oid`` and post its wake line."""
        record["holder"] = "orchestrator"
        record["routed"] = {
            "at": now, "mandate": self.mandate(record["key"], now, oid), "holder_id": oid,
            "hops": hops, "escalates_at": now + hierarchy_mod.window_s(self._engine, oid),
        }
        self.mailbox.post((hierarchy_mod.session_key(oid), ""), wake_text(record),
                          tag=f"wake:{record['id']}", key=record["key"])

    def reroute(self, record: dict[str, Any], now: float, note: str) -> str | None:
        """Phase H4: ``record``'s item has a new owner; hand the routed
        brief to the new first responder (the nearest running orchestrator
        on the new chain that is not capped). Returns its id, or None when
        it went to the user. The old holder's wake line goes."""
        engine = self._engine
        was = holder_id(record)
        oid: str | None = None
        for candidate in hierarchy_mod.responders(engine, record["key"]):
            if self.capped(record["key"], now, candidate) is None:
                oid = candidate
                break
        if oid == was:
            return oid
        self.mailbox.drop(f"wake:{record['id']}")
        if oid is None:
            self._escalate(record, now, "engine", note)
            return None
        self._assign(record, oid, now, hops=0)
        engine.overlay.add(record["key"], "decision", "engine",
                           f"{note}: {hierarchy_mod.label(engine, oid)} holds it now",
                           ref=record["id"])
        engine.decisions.changed()
        return oid

    def held(self, key: str) -> bool:
        return key in self.held_keys()

    def held_keys(self, orch_id: str | None = None) -> set[str]:
        """The keys with an open decision an orchestrator holds (``orch_id``
        only, when given); one scan of the decisions, for a status pass
        over every row."""
        return {
            r["key"] for r in self._engine.overlay.decisions.values()
            if r["state"] == "open" and r.get("holder") == "orchestrator"
            and (orch_id is None or holder_id(r) == orch_id)
        }

    def held_by(self) -> dict[str, str]:
        """key → the orchestrator holding an open routed item there."""
        return {
            r["key"]: holder_id(r) for r in self._engine.overlay.decisions.values()
            if r["state"] == "open" and r.get("holder") == "orchestrator"
        }

    def check(self, now: float) -> None:
        """On each status pass: route agents' plain questions, close the
        ones answered elsewhere, escalate what waited too long, send what
        waits to be sent."""
        engine = self._engine
        decisions = engine.decisions
        alive = self.alive()
        waiting: dict[tuple[str, str], str] = {}
        for wt in engine.worktrees:
            for agent_id, state in engine.agent_states(wt.path).items():
                if state.status.value == "waiting_for_user" \
                        and not engine.is_reviewer(wt.path, agent_id):
                    waiting[(wt.path, agent_id)] = state.detail
        records = list(engine.overlay.decisions.values())
        for record in records:
            slot = (record["worktree_path"], record["agent"])
            if record.get("source") == "question" and record["state"] == "open" \
                    and slot not in waiting:
                decisions.close(record, "resolved", now, "engine", "answered in the terminal")
        covered = {
            (r["worktree_path"], r["agent"])
            for r in records
            if r["state"] == "open"
            or (r.get("source") == "question" and r["state"] == "answered"
                and not (r.get("answer") or {}).get("delivered_at"))
        }
        chained = hierarchy_mod.enabled(engine)
        if alive or chained:
            for slot, detail in waiting.items():
                if slot in covered:
                    continue
                key = engine.status.key_of(slot[0])
                if key is None or self.mandate(key, now) == "none":
                    continue
                closed_at = engine.actionables.closed.get(key)
                if closed_at and (engine.status.since(*slot) or 0.0) <= closed_at:
                    # The user closed the row over this dialog: not a new ask.
                    continue
                if chained:
                    first = hierarchy_mod.responders(engine, key)
                    if not first or self.capped(key, now, first[0]):
                        continue
                elif self.capped(key, now):
                    continue
                decisions.question(
                    key=key, worktree_path=slot[0], agent_id=slot[1], detail=detail, now=now
                )
        if chained:
            self._check_chain(now)
        else:
            window = self._config.escalate_after_min * 60
            for record in engine.overlay.decisions.values():
                if record["state"] != "open" or record.get("holder") != "orchestrator":
                    continue
                if not alive:
                    self._escalate(record, now, "engine", GONE)
                elif self.mandate(record["key"], now) == "none":
                    self._escalate(record, now, "engine", KEPT)
                elif now - record["routed"]["at"] >= window:
                    self._escalate(record, now, "engine", DID_NOT_ANSWER)
        self._redeliver()
        engine.explainer.prune(now)
        for record in engine.overlay.decisions.values():
            tag = f"wake:{record['id']}"
            if (record["state"] != "open" or record.get("holder") != "orchestrator") \
                    and self.mailbox.has(tag):
                self.mailbox.drop(tag)
        self.mailbox.flush()

    def _check_chain(self, now: float) -> None:
        """Phase H2b: a routed brief whose holder is gone skips to the next
        alive orchestrator up; one it did not answer in its level's window
        climbs one hop; a kept item goes to the user at once."""
        engine = self._engine
        for record in list(engine.overlay.decisions.values()):
            if record["state"] != "open" or record.get("holder") != "orchestrator":
                continue
            oid = holder_id(record)
            if self.mandate(record["key"], now) == "none":
                self._escalate(record, now, "engine", KEPT)
            elif not hierarchy_mod.alive(engine, oid):
                self._hop(record, now, "engine", GONE if oid == MAIN else f"orch:{oid} gone")
            elif now - record["routed"]["at"] >= hierarchy_mod.window_s(engine, oid):
                note = DID_NOT_ANSWER if oid == MAIN else f"orch:{oid} did not answer"
                self._hop(record, now, "engine", note)

    def _hop(self, record: dict[str, Any], now: float, by: str, note: str,
             suggestion: str | None = None) -> None:
        """Hand a routed brief one hop up the owner chain (the next alive
        orchestrator that is not capped), else to the user."""
        engine = self._engine
        oid = holder_id(record)
        via = [*record.get("via", ()), oid]
        nxt = hierarchy_mod.next_hop(engine, oid)
        while nxt is not None and self.capped(record["key"], now, nxt) is not None:
            via.append(nxt)
            nxt = hierarchy_mod.next_hop(engine, nxt)
        record["via"] = via
        if nxt is None:
            self._escalate(record, now, by, note, suggestion)
            return
        self.mailbox.drop(f"wake:{record['id']}")
        hops = int((record.get("routed") or {}).get("hops") or 0) + 1
        self._assign(record, nxt, now, hops=hops)
        if suggestion:
            record["routed"]["suggestion"] = suggestion
        text = f"escalated to {hierarchy_mod.label(engine, nxt)}: {note}"
        if suggestion:
            text += f" (suggests {suggestion})"
        engine.overlay.add(record["key"], "decision", by, text, ref=record["id"],
                           action="escalate" if by != "engine" else None)
        engine.decisions.changed()

    # --- Escalation ---

    def _escalate(
        self, record: dict[str, Any], now: float, actor: str, note: str,
        suggestion: str | None = None,
    ) -> None:
        record["holder"] = "user"
        record["escalation"] = {"by": actor, "note": note, "suggestion": suggestion, "at": now}
        via = list(dict.fromkeys(record.get("via") or ()))
        if via and via != [MAIN]:
            # The hops it climbed (phase H2b), owner first.
            record["escalation"]["via"] = via
        self.mailbox.drop(f"wake:{record['id']}")
        text = f"escalated to you: {note}"
        if suggestion:
            text += f" (suggests {suggestion})"
        by_orchestrator = actor == "orchestrator" or actor.startswith(hierarchy_mod.REF_PREFIX)
        self._engine.overlay.add(
            record["key"], "decision", actor, text, ref=record["id"],
            mandate=(record.get("routed") or {}).get("mandate") if by_orchestrator else None,
            action="escalate" if by_orchestrator else None,
        )
        self._engine.decisions.changed()

    def escalate(self, decision_id: str, note: Any, suggestion: Any, now: float,
                 orch_id: str = MAIN) -> dict[str, Any]:
        """The orchestrator hands a brief it holds one hop up: main's goes to
        the user; with ``[hierarchy] enabled`` a project's goes to main
        (or the user, ``escalate_via_main`` false, or main not running)."""
        record = self._held(decision_id, orch_id)
        if not isinstance(note, str):
            raise ValueError("note must be a string")
        note = one_line(note, NOTE_CHARS) or "escalated by the orchestrator"
        if suggestion is not None:
            suggestion = self._choice(record, suggestion)[0]
        who = actor(orch_id)
        if hierarchy_mod.enabled(self._engine):
            self._hop(record, now, who, note, suggestion)
        else:
            self._escalate(record, now, who, note, suggestion)
        # Escalating hands the item on: the orchestrator's hold ends.
        target = "you" if record.get("holder") == "user" else \
            hierarchy_mod.label(self._engine, holder_id(record))
        self._engine.claims.end_hold(record["key"], f"escalated {decision_id} to {target}")
        self._engine.status.by(record["key"], who)
        return dict(record)

    def _held(self, decision_id: str, orch_id: str = MAIN) -> dict[str, Any]:
        record = self._engine.overlay.decisions.get(decision_id)
        if record is None:
            raise ValueError(f"No decision {decision_id!r}")
        if record["state"] != "open":
            raise ValueError(f"Decision {decision_id} is {record['state']}")
        if record.get("holder") != "orchestrator":
            raise ValueError(f"Decision {decision_id} is the user's now, not yours")
        if holder_id(record) != orch_id:
            raise ValueError(
                f"Decision {decision_id} is held by "
                f"{hierarchy_mod.label(self._engine, holder_id(record))}, not by you"
            )
        return record

    # --- Answers ---

    @staticmethod
    def _choice(record: dict[str, Any], choice: Any) -> tuple[str, str | None]:
        """``(choice, its label)``: an option's key, or free text when the
        brief has no options (a plain question)."""
        if not isinstance(choice, str) or not choice.strip():
            raise ValueError("choice is required: an option's key (or, with no options, the answer)")
        options = record["brief"]["options"]
        if not options:
            return one_line(choice, CHOICE_CHARS), None
        for option in options:
            if option["key"].casefold() == choice.strip().casefold():
                return option["key"], option["label"]
        raise ValueError(
            f"choice must be one of {', '.join(o['key'] for o in options)}"
        )

    async def answer(
        self,
        decision_id: str,
        choice: Any,
        *,
        comment: Any = None,
        reason: Any = None,
        by: str,
        now: float,
        orch_id: str = MAIN,
    ) -> dict[str, Any]:
        """``decision_answer``: by the orchestrator (a brief it holds,
        within the mandate and caps, with a reason) or by the user (any open
        brief)."""
        engine = self._engine
        if comment is not None and not isinstance(comment, str):
            raise ValueError("comment must be a string")
        comment = one_line(comment or "", COMMENT_CHARS)
        if by == "orchestrator":
            record = self._held(decision_id, orch_id)
            if not isinstance(reason, str) or not reason.strip():
                raise ValueError("reason is required: why this choice (shown to the user)")
            reason = one_line(reason, REASON_CHARS)
            key = record["key"]
            action = answer_action(record)
            if action is None:
                raise ValueError(
                    f"Decision {decision_id} is not reversible: never yours to answer. "
                    "Call decision_escalate with your suggestion."
                )
            verdict, mandate = self.verdict(action, key, now, orch_id)
            if verdict != "allow":
                why = "the user is present" if mandate == "present" else f"mandate {mandate}"
                raise ValueError(
                    f"Not within your mandate ({why}; {action.replace('_', ' ')}): call "
                    f"decision_escalate(id={decision_id!r}, note, suggestion) instead."
                )
            capped = self.capped(key, now, orch_id)
            if capped is not None:
                raise ValueError(
                    f"Cap reached ({capped}): call decision_escalate; the rest of today's "
                    "items on it go one hop up."
                    if orch_id != MAIN else
                    f"Cap reached ({capped}): call decision_escalate; the rest of today's "
                    "items on it go to the user."
                )
            presence = "claim" if mandate == "claim" else mandate
        else:
            record = engine.overlay.decisions.get(decision_id)
            if record is None:
                raise ValueError(f"No decision {decision_id!r}")
            if record["state"] != "open":
                raise ValueError(f"Decision {decision_id} is {record['state']}")
            action, mandate, presence, reason = None, None, None, None
        choice, label = self._choice(record, choice)
        if record.get("source") == RETIRE:
            # Accepting main's proposal to retire an orchestrator does it.
            from lazyagent.engine import retire

            retire.answered(engine, record, choice)
        key = record["key"]
        answer: dict[str, Any] = {"choice": choice, "at": now}
        if label is not None:
            answer["label"] = label
        if comment:
            answer["comment"] = comment
        if reason:
            answer["reason"] = reason
        if presence is not None:
            answer["presence"] = presence
        record["state"] = "answered"
        record["closed_at"] = now
        record["answer"] = answer
        record["answered_by"] = by
        record["revertible"] = by == "orchestrator"
        self.mailbox.drop(f"wake:{decision_id}")
        inverse: list[dict[str, Any]] = []
        if by == "orchestrator":
            head = await engine.head_sha(record["worktree_path"])
            wt = engine.worktree(record["worktree_path"])
            if head:
                inverse.append({"kind": "git_reset", "sha": head,
                                "branch": wt.branch if wt is not None else None})
            record["inverse"] = inverse
            self._count(now, key=key, decision=True, orch_id=orch_id)
        # Delivered like a review reply: when the agent is idle.
        self._deliver(record)
        who_acts = actor(orch_id) if by == "orchestrator" else by
        question = record["brief"]["question"]
        name = "orchestrator" if orch_id == MAIN else f"orch:{orch_id}"
        who = f"{name}, {presence}" if by == "orchestrator" else "user"
        self._notes(record, f"{_date(now)} · {question} → {choice} ({who}): "
                    f"{reason if by == 'orchestrator' else comment}".rstrip(": "), by)
        timeline = (
            f"decided by {name} ({presence}): {question} → {choice}"
            if by == "orchestrator" else f"answered: {question} → {choice}"
        )
        engine.overlay.add(
            key, "decision", who_acts, timeline, ref=decision_id,
            mandate=mandate, action=action, reason=reason,
            inverse=inverse or None if by == "orchestrator" else None,
        )
        engine.status.by(key, who_acts)
        # Answered: the agent has what it waited for, the hold is over. An
        # orchestrator that asked for itself still holds what it holds.
        if record.get("source") != OWN:
            engine.claims.end_hold(key, f"{name if by == 'orchestrator' else 'you'} "
                                        f"answered {decision_id}")
        engine.events.emit(DECISION_ANSWERED, {"decision": dict(record)})
        engine.decisions.changed()
        self.mailbox.flush()
        return dict(record)

    def _deliver(self, record: dict[str, Any]) -> None:
        """Post the answer's line for the agent, sent once its turn is over.
        An agent gone by then gets it when it is back (restored)."""
        engine = self._engine
        answer = record["answer"]

        def sent() -> None:
            answer["delivered_at"] = self.clock()
            answer.pop("delivery", None)
            if record.get("source") == "question":
                engine.status.mark_dirty()
            engine.overlay.changed()

        def gone() -> None:
            answer["delivery"] = "agent gone"
            engine.overlay.changed()

        self.mailbox.post(_asker(record), answer_text(record),
                          tag=f"answer:{record['id']}", on_sent=sent, on_gone=gone)

    def _redeliver(self) -> None:
        """Answers that found their agent gone: posted again once an agent
        with that id runs there (a restore). Its notes already have them."""
        engine = self._engine
        for record in engine.overlay.decisions.values():
            answer = record.get("answer") or {}
            if record["state"] != "answered" or answer.get("delivered_at"):
                continue
            # An orchestrator's also when the engine stopped before it went.
            if answer.get("delivery") != "agent gone" and record.get("source") != OWN:
                continue
            if self.mailbox.pending(f"answer:{record['id']}"):
                continue
            session = engine.get_session(*_asker(record))
            if session is not None and session.running:
                answer["delivery"] = "after restore"
                self._deliver(record)

    def _notes_id(self, record: dict[str, Any]) -> str | None:
        """The worker's notes: its live ones, else its restorable entry's
        (they come back with it)."""
        engine = self._engine
        slot = _asker(record)
        notes_id = engine.notes_id(*slot)
        if notes_id is not None or engine.manifest is None:
            return notes_id
        for entry in engine.manifest.restorable.values():
            if (entry.worktree_path, entry.agent_id) == slot:
                return entry.notes_id
        return None

    def _notes(self, record: dict[str, Any], line: str, by: str) -> None:
        """Append to the worker's notes, section Decisions (append only)."""
        engine = self._engine
        notes_id = self._notes_id(record)
        if engine.notes is None or notes_id is None or notes_id not in engine.notes:
            return
        try:
            engine.notes.append(notes_id, "Decisions", line, by)
        except Exception as e:  # notes are a convenience: never fail the answer
            log.warning("could not log decision %s in notes: %s", record["id"], e)

    # --- Actions on held items ---

    def holds(self, key: str | None, orch_id: str = MAIN) -> bool:
        """``orch_id`` acts on ``key`` as a delegate: it holds a brief there,
        or the item was passed to it (main), or it holds it itself (a
        project orchestrator's hold)."""
        if key is None:
            return False
        if orch_id != MAIN:
            hold = self._engine.claims.holds.get(key)
            return key in self.held_keys(orch_id) or (
                hold is not None and hold.holder == hierarchy_mod.ref(orch_id))
        if hierarchy_mod.enabled(self._engine):
            return key in self.held_keys(MAIN) or self._engine.claims.get(key) is not None
        return self.held(key) or self._engine.claims.get(key) is not None

    def check_action(self, action: str, key: str, orch_id: str = MAIN) -> str:
        """Raise unless ``orch_id`` may do ``action`` on ``key`` now;
        returns the mandate."""
        verdict, mandate = self.verdict(action, key, orch_id=orch_id)
        if verdict == "allow":
            return mandate
        if verdict == "propose":
            raise ValueError(
                f"Not within your mandate ({mandate}): propose "
                f"{action.replace('_', ' ')} to the user (decision_escalate, or "
                "orchestrator_release with a note) instead of doing it."
            )
        raise ValueError(f"{action.replace('_', ' ')} on {key} is never yours to do alone")

    def record_action(
        self, key: str, action: str, *, mandate: str, inverse: dict[str, Any] | None,
        text: str, reason: str | None = None, orch_id: str = MAIN,
    ) -> None:
        """An action the orchestrator took as a delegate: on the timeline,
        counted, and its inverse attached to its latest revertible answer on
        the item (Revert runs it)."""
        now = self.clock()
        engine = self._engine
        if inverse is not None:
            latest = None
            for record in engine.overlay.decisions.values():
                if record["key"] == key and record.get("revertible"):
                    if latest is None or record["answer"]["at"] > latest["answer"]["at"]:
                        latest = record
            if latest is not None:
                latest.setdefault("inverse", []).append(inverse)
        engine.overlay.add(key, "action", actor(orch_id), text, mandate=mandate,
                           action=action, reason=reason, inverse=inverse)
        self._count(now)
        engine.decisions.changed()

    # --- What it did (the user's view) ---

    def actions(self, since: float | None = None) -> list[dict[str, Any]]:
        """The orchestrator's timeline entries (``action``, ``decision``,
        ``delegate``) since ``since`` (local midnight today by default),
        newest first: ``{key, at, kind, action, text, reason, mandate,
        decision_id, revertible}``, the decision being the entry's ref."""
        if since is None:
            since = midnight(self.clock())
        decisions = self._engine.overlay.decisions
        out = []
        for key, ring in self._engine.overlay.timeline.items():
            for entry in ring:
                if entry["actor"] != "orchestrator" or entry["at"] < since \
                        or entry["kind"] not in ACTION_KINDS:
                    continue
                record = decisions.get(entry.get("ref") or "")
                out.append({
                    "key": key,
                    "at": entry["at"],
                    "kind": entry["kind"],
                    "action": entry.get("action"),
                    "text": entry["text"],
                    "reason": entry.get("reason"),
                    "mandate": entry.get("mandate"),
                    "decision_id": record["id"] if record is not None else None,
                    "revertible": bool(record is not None and record.get("revertible")
                                       and record.get("answered_by") == "orchestrator"),
                })
        return sorted(out, key=lambda a: (-a["at"], a["key"]))

    def report(self) -> dict[str, Any]:
        """``status_list``'s ``orchestrator``: alive, its own last report
        and the passes and holds in force."""
        report = self._engine.overlay.orchestrator_report
        return {
            "alive": self.alive(),
            "report": dict(report) if report is not None else None,
            "queue": self._engine.claims.queue(),
        }

    # --- Revert ---

    async def revert(self, decision_id: str, choice: Any, comment: Any, now: float) -> dict[str, Any]:
        """The user overrides an orchestrator answer: the worker is told,
        and the recorded inverses run where safe."""
        engine = self._engine
        record = engine.overlay.decisions.get(decision_id)
        if record is None:
            raise ValueError(f"No decision {decision_id!r}")
        if record.get("answered_by") != "orchestrator":
            raise ValueError(f"Decision {decision_id} was not answered by the orchestrator")
        if not record.get("revertible"):
            raise ValueError(f"Decision {decision_id} was already reverted")
        if comment is not None and not isinstance(comment, str):
            raise ValueError("comment must be a string")
        comment = one_line(comment or "", COMMENT_CHARS)
        label = None
        if choice is not None:
            choice, label = self._choice(record, choice)
        results = []
        inverses = record.get("inverse") or []
        for inverse in [i for i in inverses if i["kind"] == "stop_agent"]:
            results.append(self._stop(inverse))
        for inverse in [i for i in inverses if i["kind"] == "git_reset"]:
            results.append(await self._reset(record, inverse))
        text = f"Decision {decision_id} overridden by the user"
        if choice is not None:
            text += f": {choice}" + (f" — {label}" if label else "")
        text += "." + (f" {comment}" if comment else "")
        self.mailbox.post((record["worktree_path"], record["agent"]), text,
                          tag=f"revert:{decision_id}")
        record["revertible"] = False
        record["reverted"] = {"at": now, "choice": choice, "comment": comment, "results": results}
        self._count(now, reverted=True)
        question = record["brief"]["question"]
        self._notes(record, f"{_date(now)} · {question} → {choice or 'reverted'} "
                    f"(user, revert): {comment}".rstrip(": "), "user")
        engine.overlay.add(
            record["key"], "decision", "user",
            f"reverted orchestrator's {record['answer']['choice']}"
            + (f" → {choice}" if choice else ""),
            ref=decision_id, action="revert",
        )
        engine.status.by(record["key"], "user")
        engine.events.emit(DECISION_ANSWERED, {"decision": dict(record)})
        engine.decisions.changed()
        self.mailbox.flush()
        return dict(record)

    def _stop(self, inverse: dict[str, Any]) -> str:
        path, agent_id = inverse["worktree_path"], inverse["agent_id"]
        if agent_id not in self._engine.agent_ids(path):
            return f"agent {agent_id} already gone"
        try:
            # The user's override undoes it.
            self._engine.stop_agent(path, agent_id, notes="keep", by="user")
        except ValueError as e:
            return f"could not stop agent {agent_id}: {e}"
        return f"stopped agent {agent_id}"

    async def _reset(self, record: dict[str, Any], inverse: dict[str, Any]) -> str:
        """``git reset --keep`` to the pre-answer commit, only when safe."""
        from lazyagent.engine.status import _RUNNING

        engine = self._engine
        path, sha = record["worktree_path"], inverse["sha"]
        wt = engine.worktree(path)
        if wt is None:
            return "reset skipped: the worktree is gone"
        if inverse.get("branch") and wt.branch != inverse["branch"]:
            return "reset skipped: the worktree is on another branch"
        if any(s.status.value in _RUNNING for s in engine.agent_states(path).values()):
            return "reset skipped: an agent is working there (it was told)"
        head = await _git(path, "rev-parse", "HEAD")
        if head is None:
            return "reset skipped: no HEAD"
        if head == sha:
            return "nothing to reset: no commit since the answer"
        if await _git(path, "merge-base", "--is-ancestor", sha, "HEAD") is None:
            return "reset skipped: the answer's commit is not under HEAD"
        total = await _git(path, "rev-list", "--count", f"{sha}..HEAD")
        local = await _git(path, "rev-list", "--count", f"{sha}..HEAD", "--not", "--remotes")
        if total is None or local is None or total != local:
            return "reset skipped: commits since the answer were pushed"
        if await _git(path, "reset", "--keep", sha) is None:
            return "reset skipped: local changes would be lost"
        return f"reset to {sha[:7]} (was {head[:7]})"

    # --- Never alone (the engine's own methods) ---

    async def check_remove(self, path: str) -> None:
        """The orchestrator may not delete a worktree with unpushed work."""
        why = await unpushed(path)
        if why is not None:
            raise ValueError(
                f"Never alone: deleting a worktree with unpushed work ({why}). Ask the user."
            )


def answer_text(record: dict[str, Any]) -> str:
    """``Decision <id>: <choice> — <label>. <comment>``, and what an
    orchestrator had asked when the answer waited for its session: a new one
    does not know."""
    answer = record["answer"]
    text = f"Decision {record['id']}: {answer['choice']}"
    if answer.get("label"):
        text += f" — {answer['label']}"
    text += "." + (f" {answer['comment']}" if answer.get("comment") else "")
    if record.get("source") == OWN and answer.get("delivery"):
        text += f" (You had asked: {record['brief']['question']})"
    return text


def midnight(now: float) -> float:
    """Local midnight of ``now``'s day."""
    day = time.localtime(now)
    return time.mktime((day.tm_year, day.tm_mon, day.tm_mday, 0, 0, 0, 0, 0, -1))


def _date(now: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(now))


async def _git(path: str, *args: str) -> str | None:
    """Run git in ``path``: its stdout stripped, or None when it failed."""
    from lazyagent.worktree_manager import NO_OPTIONAL_LOCKS

    try:
        proc = await asyncio.create_subprocess_exec(
            "git", "-C", path, *args,
            env={**os.environ, **NO_OPTIONAL_LOCKS},
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), 10.0)
        except asyncio.TimeoutError:
            proc.kill()
            return None
    except OSError:
        return None
    return out.decode().strip() if proc.returncode == 0 else None


async def unpushed(path: str) -> str | None:
    """Why ``path`` holds work that is on no remote, or None."""
    status = await _git(path, "status", "--porcelain")
    if status is None:
        return "git status failed"
    if status:
        return "uncommitted changes"
    count = await _git(path, "rev-list", "--count", "HEAD", "--not", "--remotes")
    if count is None:
        return "git rev-list failed"
    if count != "0":
        return f"{count} commits on no remote"
    return None
