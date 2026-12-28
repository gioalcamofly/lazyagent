"""The inbox queue: what needs the user, kept by the engine (proposal 0013,
docs/design/inbox-plan.md I2; proposal 0012 A1 without the score).

An **actionable** lives while its condition holds (an agent waits for an
approval, an open PR is red, an agent exited on its own, a job failed) and
resolves itself when the condition clears: the desktop's attention queue
(desktop/crates/app/src/attention.rs), now derived once, in the engine, with
no UI open. Its ``occurrence`` is ``id@since``: dismissing hides that
occurrence, not a later one.

Each kind has a fixed level (:data:`KINDS`: ``now`` or ``round``, no score)
and a fixed class (I4): **quick** (decided from the row in under a minute:
Now and Round) or **deep** (needs reading: level ``deep``, the "To sit down
with" zone, shown against ``[inbox] deep_max`` but never capped). A brief
(engine/decisions.py) carries its own class. Inside a level items sort by
blocks a live agent, the work item's priority (medium until a feeder sets
one) and age, oldest first (Q-B8).

The user's marks are the engine's too, so every client sees them: dismiss
(one occurrence), park until a time or an event (``ci_done``,
``agent_stopped``, ``human_review``), unpark, undismiss (Home's Undo: what
the dismissal made the engine forget, an exit or a failed job, comes back
within :data:`UNDO_FOR`). Marks and first-seen times are
kept in ``$XDG_STATE_HOME/lazyagent/actionables/<repo hash>.json`` (0600) by
the engine that owns the repo; agent exits and failed jobs are this engine's
only, as they were the desktop's.

**Closed rows.** On a row whose PR is merged or closed (or already merged),
or that the user closed, only what an agent asks stays in the queue
(:data:`ASK_KINDS`): a brief, an approval, a question, a failure or a hang, an
exit while it worked, a ``needs_user`` said after the PR ended, and an item the
orchestrator handed back. The dead PR's red CI, review and conflicts, and a
plain finished turn, do not. On a row the user closed, only an ask first seen
after that (:attr:`ActionableQueue.closed`, set by the status projection).

New kinds plug in with :func:`register_kind` and a detector
(:meth:`ActionableQueue.add_detector`): a function from a :class:`Snapshot`
to items.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from lazyagent.engine.actions import (
    CiVerdict,
    ci_verdict,
    run_detail,
    run_info,
    run_title,
)
from lazyagent.engine.events import AGENT_EXITED, JOB_FINISHED, JOB_STARTED
from lazyagent.engine.notes import _atomic_write
from lazyagent.engine import rules
from lazyagent.engine.registry import ORCHESTRATOR_KEY
from lazyagent.engine.rules.facts import ItemContext
from lazyagent.engine.runtime import repo_digest, state_dir
from lazyagent.engine.status import (
    _RUNNING,
    request_of,
    request_pr,
    DEFAULT_PRIORITY,
    LEVELS,
    PRIORITY_ORDER,
    STARTING,
    ci_state,
    clip_words,
    format_age,
    repo_name,
    work_item_key,
)
from lazyagent.models import AgentStatus, PrInfo

if TYPE_CHECKING:
    from lazyagent.engine.engine import Engine
    from lazyagent.engine.events import EngineEvent
    from lazyagent.engine.trackers import TrackerHub

log = logging.getLogger(__name__)

ACTIONABLE_CREATED = "actionable.created"
ACTIONABLE_UPDATED = "actionable.updated"
ACTIONABLE_RESOLVED = "actionable.resolved"

VERSION = 1
# Dismissals older than this can no longer matter.
KEEP_DISMISSED = 7 * 86400.0
# After a restart, a condition seen again within this long keeps its first-
# seen time (and so its occurrence: a dismissal holds across restarts). PR
# info takes one poll to come back.
CARRY_GRACE = 300.0
# Agent exits and failed jobs kept, newest last.
MAX_EVENTS = 50

PARK_EVENTS = ("ci_done", "agent_stopped", "human_review", "change", "indefinite")
# A park ``until: "tomorrow"`` ends at this local hour the next day.
TOMORROW_HOUR = 8
MARK_ACTIONS = ("dismiss", "park", "unpark", "undismiss")
# How long a dismissal can be undone with everything it made the engine
# forget (an exit, a failed job, a delegation, a claim handed back).
UNDO_FOR = 600.0


@dataclass(frozen=True)
class Kind:
    """A kind of actionable and its fixed place in the inbox."""

    name: str
    level: str
    title: str
    # Inside a level, after blocks / priority / age: the old attention rank.
    rank: int
    # An agent waits on the answer: first in its level.
    blocks_agent: bool = False
    # The branch's agent can resolve it (Delegate, d); the orchestrator can
    # act on it (Pass, ⇧O): the catalog's, by the verb (rules/catalog.py).
    delegable: bool = False
    passable: bool = True

    @property
    def cls(self) -> str:
        """``deep`` for the "To sit down with" level, else ``quick``."""
        return "deep" if self.level == "deep" else "quick"


KINDS: dict[str, Kind] = {}


def register_kind(kind: Kind) -> Kind:
    if kind.level not in LEVELS:
        raise ValueError(f"level must be one of {LEVELS}")
    KINDS[kind.name] = kind
    return kind


# The kinds, their levels, titles and ranks, from the rules catalog
# (engine/rules/builtin.toml, 0013 "Kinds → level" and "Class per kind"): a
# change request and a finished branch with no PR need reading (deep); the
# rest are decided from the row (quick). Where a detector reads the engine's
# state, the kind's condition and state text are the catalog's too.
_CATALOG = rules.builtin()
for _k in _CATALOG.kinds:
    register_kind(Kind(_k.id, _k.level, _k.title, _k.rank, _k.blocks_agent,
                       _k.can_delegate, _k.can_pass))
APPROVAL = KINDS["approval"]
QUESTION = KINDS["question"]
# A finished turn that ends with a prose question to the user (I4h).
TURN_QUESTION = KINDS["turn_question"]
HANGED = KINDS["hanged"]
FAILED = KINDS["failed"]
EXITED = KINDS["exited"]
CI = KINDS["ci"]
# A fresh red Actions run on the head of a branch with no PR (I7).
CI_FAILED = KINDS["ci_failed"]
# Every failing check is unrelated, and the base has fixed it since (R4).
SYNC_BASE = KINDS["sync_base"]
# R4c: a red policy check (a label check) once the merge is next.
CI_POLICY = KINDS["ci_policy"]
# R5: confirm an agent's attestation (engine/attest.py).
ATTESTATION_CONFIRM = KINDS["attestation_confirm"]
REVIEW = KINDS["review"]
CONFLICT = KINDS["conflict"]
REVIEW_REQUEST = KINDS["review_request"]
DONE = KINDS["done"]
JOB = KINDS["job"]
# A linked tracker task entered a status mapped with a level (its own).
TRACKER_STATUS = KINDS["tracker_status"]
# An agent's status_report with needs_user (overlay.py).
REPORT = KINDS["report"]
# A brief (decisions.py): deep unless it failed validation or says quick;
# its level and blocks_agent are the item's own.
DECISION = KINDS["decision"]
# An item rule's item (proposal 0014 R2, Q-R22: the built-in Merge, a user
# rule with ball you): its title, verb and state are the rule's.
RULE = register_kind(Kind("rule", "round", "Rule", 5))


@dataclass
class Item:
    """One actionable, as a detector finds it."""

    id: str
    kind: str
    # The work item row's state while this is its top item (≤ 5 words).
    state: str
    label: str = ""
    detail: str = ""
    work_item: str | None = None
    worktree_path: str | None = None
    agent_id: str | None = None
    pr: dict[str, Any] | None = None
    job_id: str | None = None
    exit_code: int | None = None
    priority: str = DEFAULT_PRIORITY
    since: float = 0.0
    # The kind's level unless the item carries its own (tracker_status,
    # decision).
    level: str | None = None
    # The kind's blocks_agent unless the item says (a blocking brief).
    blocks_agent: bool | None = None
    decision_id: str | None = None
    # ci / ci_failed: the red Actions run on the head (actions.run_info).
    run: dict[str, Any] | None = None
    # rule: the rule that makes it, its verb and its title.
    rule_id: str | None = None
    verb: str | None = None
    title: str | None = None
    # attestation_confirm: the attestation and its evidence (attest.public).
    attestation: dict[str, Any] | None = None
    # The kind's unless the item says (a rule item: its rule's).
    delegable: bool | None = None
    passable: bool | None = None
    # An orchestrator's own item (its session's dialog, its brief), on no
    # work item: that orchestrator, as a row's owner (hierarchy.fact).
    owner: dict[str, Any] | None = None
    # A live ask on a closed row; None: by its kind (ASK_KINDS).
    asks: bool | None = None

    @property
    def is_ask(self) -> bool:
        return self.kind in ASK_KINDS if self.asks is None else self.asks

    @property
    def can_delegate(self) -> bool:
        return KINDS[self.kind].delegable if self.delegable is None else self.delegable

    @property
    def can_pass(self) -> bool:
        return KINDS[self.kind].passable if self.passable is None else self.passable

    @property
    def occurrence(self) -> str:
        return f"{self.id}@{self.since}"

    def to_dict(self, park: dict[str, Any] | None = None) -> dict[str, Any]:
        kind = KINDS[self.kind]
        level = self.level or kind.level
        return {
            "id": self.id,
            "occurrence": self.occurrence,
            "kind": self.kind,
            "level": level,
            "class": "deep" if level == "deep" else "quick",
            "title": self.title or kind.title,
            "label": self.label,
            "detail": self.detail,
            "state": self.state,
            "work_item": self.work_item,
            "worktree_path": self.worktree_path,
            "agent_id": self.agent_id,
            "pr": self.pr,
            "job_id": self.job_id,
            "exit_code": self.exit_code,
            "blocks_agent": kind.blocks_agent if self.blocks_agent is None else self.blocks_agent,
            "priority": self.priority,
            "since": self.since,
            "park": park,
            "decision_id": self.decision_id,
            "run": self.run,
            "delegable": self.can_delegate,
            "passable": self.can_pass,
        } | ({"rule_id": self.rule_id, "verb": self.verb} if self.rule_id is not None else {}) \
          | ({"attestation": self.attestation} if self.attestation is not None else {}) \
          | ({"owner": self.owner} if self.owner is not None else {})


# The kinds read from the PR info (and the item rules on it, the built-in
# Merge): found with it, not seen happen, when the engine first reads it.
FOUND_KINDS = frozenset({"ci", "review", "conflict", "rule"})


def sort_key(item: dict[str, Any]) -> tuple:
    """Level; blocks a live agent; priority; oldest first (Q-B8)."""
    kind = KINDS.get(item["kind"])
    return (
        LEVELS.index(item["level"]) if item["level"] in LEVELS else len(LEVELS),
        not item["blocks_agent"],
        PRIORITY_ORDER.get(item["priority"], 1),
        item["since"],
        kind.rank if kind is not None else 99,
        item["id"],
    )


# What an agent asks of the user: these stay open on a closed row. ``Item.asks``
# decides where the kind alone does not.
ASK_KINDS = frozenset({"approval", "question", "turn_question", "hanged", "failed",
                       "decision"})
# Of those, the ones an agent's status makes.
AGENT_KINDS = ASK_KINDS - {"decision"}


# Items that tell the user something rather than ask a step of them: an
# agent's report says the ball is theirs, the work item's other items say
# what to do.
CONTEXT_KINDS = frozenset({"report"})


def lead_first(items: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """One work item's open items (sorted by :func:`sort_key`), with what
    to do ahead of what is only news: a report goes behind every other item,
    whatever its level, and leads only when it is alone. The line keeps the
    most urgent level among them (``items.level``)."""
    items = list(items)
    return [i for i in items if i["kind"] not in CONTEXT_KINDS] \
        + [i for i in items if i["kind"] in CONTEXT_KINDS]


# ----------------------------------------------------------------------
# What the detectors see
# ----------------------------------------------------------------------


@dataclass(frozen=True)
class AgentSeen:
    agent_id: str
    status: str
    detail: str = ""
    label: str = ""
    # The question its finished turn ends with (engine/questions.py).
    question: str = ""
    # Whether it has had a turn since it started (AgentState.turned).
    turned: bool = True


@dataclass(frozen=True)
class Place:
    """A worktree (or the orchestrator) and what is going on in it."""

    path: str
    work_item: str | None
    agents: tuple[AgentSeen, ...] = ()
    pr: PrInfo | None = None
    # The worktree's head commit (a park "until something changes").
    head: str | None = None
    # Actions on the head: the PR's head with an open PR, else the branch's
    # (engine/actions.py); None when Actions has no run on the branch.
    ci: CiVerdict | None = None
    # The agent whose status_report ball holds on the work item (overlay
    # working): its finished turn is not "done", it works on (a review
    # still shows).
    reported: str | None = None
    # The user's GitHub login (pr.mine), the review request on the PR and
    # whether the search answered (engine/review_requests.py).
    me: str | None = None
    review_request: dict[str, Any] | None = None
    requests_known: bool = False
    # The agent holds the ball by its own report (overlay.holding, I4i).
    report_holds: bool = False
    # Mechanism A on the head (engine/ci_tests.py): None while no check has
    # tests_from.
    tests: Any = None
    # [review] not_human of the rule files (pr.human_approvals).
    not_human: frozenset[str] = frozenset()
    # False while GitHub fails and the PR poller never answered here (a
    # None pr is then unknown, not "no PR"; status.Facts.pr_known).
    pr_known: bool = True

    @property
    def running(self) -> bool:
        return any(a.status in _RUNNING for a in self.agents)

    @property
    def agent_holds(self) -> bool:
        """An agent here has the item's ball: it runs, or its report holds."""
        return self.running or self.report_holds


@dataclass(frozen=True)
class Exit:
    """An agent that exited on its own."""

    path: str
    agent_id: str
    label: str
    exit_code: int | None
    at: float
    work_item: str | None = None
    # It was in the middle of a turn.
    working: bool = False


@dataclass(frozen=True)
class JobEnd:
    job_id: str
    title: str
    exit_code: int | None


@dataclass
class Snapshot:
    places: list[Place] = field(default_factory=list)
    exits: list[Exit] = field(default_factory=list)
    jobs: list[JobEnd] = field(default_factory=list)

    def place(self, path: str | None) -> Place | None:
        return next((p for p in self.places if p.path == path), None)


Detector = Callable[[Snapshot], Iterable[Item]]
# Runs on every pass's items (by id) and may drop some: a brief stands for
# its agent's question.
Filter = Callable[[dict[str, Item]], None]

def _id(kind: Kind, rest: str) -> str:
    # The desktop's ids (attention.rs): "Approval:/path/a1".
    return f"{kind.name.capitalize()}:{rest}"


def _default_label(path: str, agent_id: str) -> str:
    from lazyagent.engine.hierarchy import MAIN, session_orch

    orch = session_orch(path)
    if orch is None:
        return f"Agent {agent_id}"
    return "Orchestrator" if orch == MAIN else f"Orchestrator {orch}"


def agent_items(snap: Snapshot) -> Iterable[Item]:
    """Agents waiting on the user, failed, hung, or done with their turn
    (the catalog's ``agents`` kinds, first match per agent). "Your turn"
    only when nothing else runs there and there is no PR yet (then the PR
    says what is next), and never for the orchestrator, whose prompt is
    where it waits."""
    kinds = _CATALOG.kinds_of("agents")
    for place in snap.places:
        for a in place.agents:
            ctx = ItemContext(place, a)
            rule = next((k for k in kinds if k.matches(ctx)), None)
            if rule is None:
                continue
            kind = KINDS[rule.id]
            who = a.label or _default_label(place.path, a.agent_id)
            asks = kind is TURN_QUESTION
            yield Item(
                _id(kind, f"{place.path}/{a.agent_id}"),
                kind.name,
                rule.state_of(ctx),
                # The question itself; who asks it in the detail.
                label=a.question if asks else who,
                detail=f"{who} asks · answer in its terminal" if asks else a.detail or a.status,
                work_item=place.work_item,
                worktree_path=place.path,
                agent_id=a.agent_id,
            )


def _actions_check(url: str) -> bool:
    return "/actions/runs/" in url


def pr_red(pr: PrInfo, ci: CiVerdict | None) -> bool:
    """The PR's checks are red on its head. Actions, when it has runs on the
    branch, makes it precise: a newer run on another sha (the head moved),
    or a re-run that is running or passed, clears a red that only Actions
    checks gave (another CI's red is left as the checks say)."""
    if ci_state(pr) != "red":
        return False
    if ci is None or ci.state == "red":
        return True
    if ci.state == "moved":
        return False
    failing = [c for c in pr.checks if c.conclusion.upper() == "FAILURE"]
    return not all(_actions_check(c.details_url) for c in failing)


def _pr_detail(kind: Kind, place: Place, pr: PrInfo) -> tuple[str, Any]:
    """An open PR item's detail, and the red run for ``ci``."""
    if kind is CI:
        red = place.ci.red if place.ci is not None else ()
        if _explained(place):
            return place.tests.related_detail(), red[0] if red else None
        if red:
            return run_detail(red[0]), red[0]
        failed = [c.name for c in pr.checks if c.conclusion.upper() == "FAILURE"]
        return ", ".join(failed), None
    if kind is CI_POLICY:
        t = place.tests
        names = [n for o, n in t.others if o in t.policy_failures] if t is not None else []
        names += [c.job for c in (t.checks if t is not None else ())
                  if c.check in t.policy_failures]
        return f"policy check red: {', '.join(names)}; the rest is ready to merge", None
    if kind is REVIEW:
        return "a reviewer asked for changes", None
    return "conflicts with the base branch", None


def _explained(place: Place) -> bool:
    """Mechanism A has explained part of the red, or named new failing
    tests: the item's detail says which checks are the branch's."""
    t = place.tests
    return t is not None and bool(t.unrelated_checks or any(
        c.new or c.attest_note or c.attestation is not None for c in t.checks))


def pr_items(snap: Snapshot) -> Iterable[Item]:
    """An open PR that is red or conflicting with no agent at work on it, or
    whose reviewer asked for changes (the catalog's ``pr`` kinds)."""
    kinds = _CATALOG.kinds_of("pr")
    for place in snap.places:
        pr = place.pr
        if pr is None:
            continue
        ctx = ItemContext(place)
        for rule in kinds:
            if not rule.matches(ctx):
                continue
            kind = KINDS[rule.id]
            detail, run = _pr_detail(kind, place, pr)
            yield Item(
                _id(kind, f"{place.path}:{pr.number}"),
                kind.name,
                rule.state_of(ctx),
                label=f"#{pr.number} {pr.title}",
                detail=detail,
                work_item=place.work_item,
                worktree_path=place.path,
                pr={"number": pr.number, "title": pr.title, "url": pr.url},
                run=run_info(run) if run is not None else None,
            )


def actions_items(snap: Snapshot) -> Iterable[Item]:
    """A fresh red Actions run on the head of a branch with no PR, while no
    agent is at work there (I7, the catalog's ``actions`` kinds). The id is
    the branch's: the item clears when a newer run on the head goes green or
    the head moves, and a later red is a new occurrence."""
    kinds = _CATALOG.kinds_of("actions")
    for place in snap.places:
        ci = place.ci
        if ci is None:
            continue
        ctx = ItemContext(place)
        for rule in kinds:
            if not rule.matches(ctx):
                continue
            kind = KINDS[rule.id]
            run = ci.red[0]
            if kind is SYNC_BASE:
                detail = place.tests.fixed_detail()
            elif _explained(place):
                detail = place.tests.related_detail()
            else:
                detail = run_detail(run)
            yield Item(
                _id(kind, f"{place.path}:{ci.branch}"),
                kind.name,
                rule.state_of(ctx),
                label=ci.branch,
                detail=detail,
                work_item=place.work_item,
                worktree_path=place.path,
                run=run_info(run),
            )


def attest_items(snap: Snapshot) -> Iterable[Item]:
    """An agent's attestation waiting for the user's confirmation (R5, the
    catalog's ``attest`` kinds): one item per work item, for its first
    pending attestation; a newer one is a new item."""
    kinds = _CATALOG.kinds_of("attest")
    for place in snap.places:
        t = place.tests
        if t is None or not t.attestation_pending:
            continue
        ctx = ItemContext(place)
        for rule in kinds:
            if not rule.matches(ctx):
                continue
            kind = KINDS[rule.id]
            c = next(c for c in t.checks if c.attest_pending)
            att = dict(c.attestation or {})
            pr = place.pr
            yield Item(
                _id(kind, f"{place.path}:{att.get('id')}"),
                kind.name,
                rule.state_of(ctx),
                label=f"#{pr.number} {pr.title}" if pr is not None else (
                    place.ci.branch if place.ci is not None else ""),
                detail=f"{att.get('actor_text')} says {c.name}'s failure is unrelated: "
                       f"{att.get('text')}; {att.get('range_text')}",
                work_item=place.work_item,
                worktree_path=place.path,
                agent_id=att.get("agent_id"),
                pr={"number": pr.number, "title": pr.title, "url": pr.url} if pr else None,
                attestation=att,
            )


def review_request_items(snap: Snapshot) -> Iterable[Item]:
    """An open PR, not a draft, whose author asked the user (or a team of
    theirs) for a review, until the user reviews, the request goes or the
    PR closes (the catalog's ``review_requests`` kinds). The id carries the
    request's time: a later request is a new occurrence, and the item dates
    from it."""
    kinds = _CATALOG.kinds_of("review_requests")
    for place in snap.places:
        request = place.review_request
        if request is None or place.pr is None:
            continue
        ctx = ItemContext(place)
        for rule in kinds:
            if not rule.matches(ctx):
                continue
            kind = KINDS[rule.id]
            asked = f"team {request['team']}" if request.get("team") else "you"
            yield Item(
                _id(kind, f"#{request['number']}:{int(request['requested_at'])}"),
                kind.name,
                rule.state_of(ctx),
                label=f"#{request['number']} {request['title']}",
                detail=f"{request['author']} asked {asked} for a review",
                work_item=place.work_item,
                worktree_path=place.path or None,
                pr={"number": request["number"], "title": request["title"],
                    "url": request["url"]},
                since=request["requested_at"],
            )


def _exit_id(e: Exit) -> str:
    return _id(EXITED, f"{e.path}/{e.agent_id}:{e.at}")


def exit_items(snap: Snapshot) -> Iterable[Item]:
    for e in snap.exits:
        yield Item(
            _exit_id(e),
            EXITED.name,
            _CATALOG.kind["exited"].state_of(None),
            label=e.label,
            detail="exited" if e.exit_code is None else f"exited with code {e.exit_code}",
            work_item=e.work_item,
            worktree_path=e.path,
            agent_id=e.agent_id,
            exit_code=e.exit_code,
            asks=e.working,
        )


def job_items(snap: Snapshot) -> Iterable[Item]:
    for j in snap.jobs:
        if j.exit_code == 0:
            continue
        yield Item(
            _id(JOB, j.job_id),
            JOB.name,
            _CATALOG.kind["job"].state_of(None),
            label=j.title,
            detail="killed" if j.exit_code is None else f"exit {j.exit_code}",
            job_id=j.job_id,
            exit_code=j.exit_code,
        )


DEFAULT_DETECTORS: tuple[Detector, ...] = (
    agent_items, pr_items, actions_items, review_request_items, exit_items, job_items,
    attest_items,
)


def tracker_items(hub: TrackerHub, snap: Snapshot) -> Iterable[Item]:
    """The tracker items open now (engine/trackers: a task that entered a
    status mapped with a level, until it leaves), on the work item whose
    branch links the task. The id stays while the task stays, so a
    dismissal holds; entering again is a new occurrence."""
    if not hub.items:
        return
    for place in snap.places:
        branch = (place.work_item or "").rpartition(":")[2]
        if not branch or branch.startswith("@"):
            continue
        for feed, key in hub.links(branch):
            t = hub.items.get((feed.name, key))
            if t is None:
                continue
            yield Item(
                t.id,
                TRACKER_STATUS.name,
                clip_words(t.state),
                label=t.title,
                detail=t.url,
                work_item=place.work_item,
                worktree_path=place.path,
                level=t.level,
            )


def derive(
    snap: Snapshot, detectors: Iterable[Detector] = DEFAULT_DETECTORS
) -> dict[str, Item]:
    """Every actionable whose condition holds now, by id (first detector
    wins on a duplicate id)."""
    found: dict[str, Item] = {}
    for detect in detectors:
        for item in detect(snap):
            found.setdefault(item.id, item)
    return found


# ----------------------------------------------------------------------
# Parks
# ----------------------------------------------------------------------


def tomorrow_at(now: float, hour: int = TOMORROW_HOUR) -> float:
    """The next day's ``hour`` o'clock, local time (the engine's clock)."""
    t = time.localtime(now)
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday + 1, hour, 0, 0, 0, 0, -1))


def check_until(until: Any, now: float) -> float | str:
    """A park's ``until``: a future Unix time, ``tomorrow`` (08:00 local,
    kept as that time) or one of :data:`PARK_EVENTS`."""
    if until == "tomorrow":
        return tomorrow_at(now)
    if isinstance(until, str) and until in PARK_EVENTS:
        return until
    if isinstance(until, (int, float)) and not isinstance(until, bool) and until > now:
        return float(until)
    raise ValueError(
        "until must be a future Unix time, tomorrow, or one of " + ", ".join(PARK_EVENTS)
    )


def _change_basis(place: Place | None) -> dict[str, Any]:
    """What "until something changes" watches: CI, the review, the head
    commit and the agents' statuses."""
    pr = place.pr if place is not None else None
    return {
        "ci": ci_state(pr),
        "review": (pr.review_decision or "") if pr is not None else "",
        "head": place.head if place is not None else None,
        "agents": sorted([a.agent_id, a.status] for a in place.agents) if place else [],
    }


def new_park(until: float | str, place: Place | None, now: float, by: str) -> dict[str, Any]:
    """A park, with what its event is measured against."""
    park: dict[str, Any] = {"until": until, "at": now, "by": by}
    if until == "ci_done":
        park["seen"] = place is not None and ci_state(place.pr) == "running"
    elif until == "agent_stopped":
        park["seen"] = place is not None and place.running
        park["agents"] = sorted(a.agent_id for a in place.agents) if place else []
    elif until == "human_review":
        park["review"] = (place.pr.review_decision or "") if place and place.pr else ""
    elif until == "change":
        park["basis"] = _change_basis(place)
    return park


def park_holds(park: dict[str, Any], place: Place | None, now: float) -> bool:
    """Whether a park still hides its item; updates what it has seen.

    ``ci_done``: CI ran (at park time or since) and is no longer running.
    ``agent_stopped``: an agent ran and none runs now, or one of the agents
    there at park time is gone. ``human_review``: the PR's review decision
    changed. ``change``: CI, the review, the head commit or an agent's
    status moved. ``indefinite``: until unparked."""
    until = park["until"]
    if not isinstance(until, str):
        return now < until
    if until == "indefinite":
        return True
    if until == "change":
        basis = park.setdefault("basis", _change_basis(place))
        return basis == _change_basis(place)
    if until == "ci_done":
        running = place is not None and ci_state(place.pr) == "running"
        park["seen"] = park.get("seen", False) or running
        return running or not park["seen"]
    if until == "agent_stopped":
        live = {a.agent_id for a in place.agents} if place else set()
        if set(park.get("agents", ())) - live:
            return False
        running = place is not None and place.running
        park["seen"] = park.get("seen", False) or running
        return running or not park["seen"]
    if until == "human_review":
        review = (place.pr.review_decision or "") if place and place.pr else ""
        return review == park.get("review", "")
    return False


def _public_park(park: dict[str, Any] | None) -> dict[str, Any] | None:
    if park is None:
        return None
    return {"until": park["until"], "at": park["at"], "by": park.get("by", "user")}


# ----------------------------------------------------------------------
# The queue
# ----------------------------------------------------------------------


def actionables_path(repo_root: str) -> Path:
    return state_dir() / "actionables" / f"{repo_digest(repo_root)}.json"


class ActionableQueue:
    """An engine's inbox queue; see the module docstring.

    :meth:`flush` re-derives it and emits ``actionable.created`` (an item
    became visible: new, or unparked), ``actionable.updated`` (a visible
    item changed) and ``actionable.resolved {id, occurrence, reason}``
    (``cleared`` · ``dismissed`` · ``parked``). The status projection
    flushes it on each of its passes, so it moves with the same events.
    """

    def __init__(self, engine: Engine, *, clock: Callable[[], float] | None = None) -> None:
        self._engine = engine
        self._clock = clock
        self.detectors: list[Detector] = [*DEFAULT_DETECTORS, self._rule_items]
        # The item rules' items, found by the status projection's pass over
        # the rows (StatusProjection.compute) just before it flushes.
        self.rule_items: list[Item] = []
        # work item → its last sign of work, for rows whose PR info the
        # projection reads for the first time (StatusProjection.compute).
        self.found_at: dict[str, float] = {}
        self.filters: list[Filter] = []
        # The closed rows: work item → from when an ask opens it again (0.0:
        # any live one). Set by the status projection's pass, as rule_items.
        self.closed: dict[str, float] = {}
        self._path: Path | None = None
        # id → first seen, for the conditions that hold now.
        self._since: dict[str, float] = {}
        # Loaded from disk, waiting to be seen again (CARRY_GRACE).
        self._carried: dict[str, float] = {}
        self._carry_until = 0.0
        self._dismissed: dict[str, float] = {}
        self._parked: dict[str, dict[str, Any]] = {}
        # Items hidden because their work item is parked (R4c), with that
        # park; flush keeps it.
        self._row_parked: dict[str, dict[str, Any]] = {}
        self._exits: list[Exit] = []
        self._jobs: list[JobEnd] = []
        self._job_titles: dict[str, str] = {}
        self._labels: dict[tuple[str, str], str] = {}
        self._items: dict[str, Item] = {}
        self._visible: dict[str, dict[str, Any]] = {}
        self._saved: str | None = None
        self._unsubscribe: Callable[[], None] | None = None
        # Called with an item the user (or the orchestrator) dismissed; a
        # hook may return a function that undoes what it forgot.
        self.on_dismiss: list[Callable[[Item], Callable[[], None] | None]] = []
        # id → what a dismissal forgot, for undismiss (UNDO_FOR, memory only).
        self._undo: dict[str, dict[str, Any]] = {}

    @property
    def clock(self) -> Callable[[], float]:
        # The projection's clock unless given one: tests move one clock.
        if self._clock is not None:
            return self._clock
        status = getattr(self._engine, "status", None)
        return status.clock if status is not None else time.time

    @clock.setter
    def clock(self, clock: Callable[[], float]) -> None:
        self._clock = clock

    def _rule_items(self, snap: Snapshot) -> list[Item]:
        return [replace(item) for item in self.rule_items]

    def add_detector(self, detector: Detector) -> None:
        if detector not in self.detectors:
            self.detectors.append(detector)

    # --- Lifecycle ---

    def start(self) -> None:
        if self._unsubscribe is None:
            self._unsubscribe = self._engine.events.subscribe(
                self._on_event, (AGENT_EXITED, JOB_STARTED, JOB_FINISHED)
            )

    def stop(self) -> None:
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None

    def open(self, path: Path | str) -> None:
        """Keep marks and first-seen times in ``path`` (load them now)."""
        self._path = Path(path)
        now = self.clock()
        try:
            data = json.loads(self._path.read_text())
        except FileNotFoundError:
            return
        except (OSError, ValueError) as e:
            log.warning("could not read actionables from %s: %s", self._path, e)
            return
        if not isinstance(data, dict) or data.get("version") != VERSION:
            return

        def numbers(value: Any) -> dict[str, float]:
            if not isinstance(value, dict):
                return {}
            return {
                k: float(v)
                for k, v in value.items()
                if isinstance(k, str) and isinstance(v, (int, float))
            }

        self._carried = numbers(data.get("since"))
        self._carry_until = now + CARRY_GRACE
        self._dismissed = {
            k: at
            for k, at in numbers(data.get("dismissed")).items()
            if now - at < KEEP_DISMISSED
        }
        parked = data.get("parked")
        if isinstance(parked, dict):
            for item_id, park in parked.items():
                try:
                    if not isinstance(park, dict) or not isinstance(park.get("at"), (int, float)):
                        continue
                    until = park.get("until")
                    if isinstance(until, str):
                        check_until(until, now)
                    elif not isinstance(until, (int, float)) or until <= now:
                        continue
                    self._parked[item_id] = park
                except ValueError:
                    continue
        self._saved = self._serialize()

    def _on_event(self, event: EngineEvent) -> None:
        data = event.data if isinstance(event.data, dict) else {}
        if event.event == JOB_STARTED:
            self._job_titles[data.get("job_id", "")] = data.get("title") or ""
        elif event.event == JOB_FINISHED:
            job_id = data.get("job_id", "")
            title = self._job_titles.pop(job_id, "") or job_id
            if data.get("exit_code") != 0:
                self._jobs = [*self._jobs, JobEnd(job_id, title, data.get("exit_code"))]
                self._jobs = self._jobs[-MAX_EVENTS:]
        elif event.event == AGENT_EXITED and data.get("stopped") is False \
                and data.get("session_id") not in self._engine.owner_review.sessions:
            path, agent_id = data.get("worktree_path", ""), data.get("agent_id", "")
            label = self._labels.get((path, agent_id)) or _default_label(path, agent_id)
            exit_ = Exit(path, agent_id, label, data.get("exit_code"), self.clock(),
                         self._work_item(path), self._engine.status.mid_turn(path, agent_id))
            self._exits = [*self._exits, exit_][-MAX_EVENTS:]
        else:
            return
        self._engine.status.mark_dirty()

    # --- Deriving ---

    def _work_item(self, path: str) -> str | None:
        engine = self._engine
        wt = next((w for w in engine.worktrees if w.path == path), None)
        return work_item_key(repo_name(engine), wt) if wt is not None else None

    def snapshot(self, now: float | None = None) -> Snapshot:
        engine = self._engine
        now = self.clock() if now is None else now
        repo = repo_name(engine)
        # The live agents' labels, for the exit that may come next.
        self._labels = {}
        places = [Place(ORCHESTRATOR_KEY, None, self._agents(ORCHESTRATOR_KEY))]
        # Project orchestrators' sessions (proposal 0015 H2): their
        # approvals and questions reach the user like main's.
        places += [Place(key, None, self._agents(key))
                   for key in getattr(engine, "orchestrator_sessions", lambda: ())()]
        overlay = getattr(engine, "overlay", None)
        requests_hub = getattr(engine, "review_requests", None)
        me = requests_hub.viewer if requests_hub is not None else None
        known = bool(requests_hub is not None and requests_hub.enabled and requests_hub.known)
        requests = list(requests_hub.requests) if known else []
        hub = getattr(engine, "actions", None)
        tests = getattr(hub, "tests", None)
        if tests is not None and not tests.active:
            tests = None
        if tests is not None:
            tests.attestations = getattr(engine, "attestations", None)
        catalog = getattr(getattr(engine, "status", None), "catalog", None)
        known_pr = getattr(engine, "pr_known", lambda path: True)
        not_human = getattr(catalog, "not_human", frozenset())
        for wt in engine.worktrees:
            if wt.is_bare:
                continue
            pr = engine.get_pr_info(wt.path)
            key = work_item_key(repo, wt)
            report = overlay.working(key) if overlay is not None else None
            verdict = ci_verdict(engine, wt.branch, pr)
            request = request_of(requests, pr, wt.branch)
            if pr is None and request is not None:
                pr = request_pr(request)
            places.append(
                Place(
                    wt.path,
                    key,
                    self._agents(wt.path),
                    pr,
                    getattr(wt, "head", None),
                    verdict,
                    report["agent"] if report and report["worktree_path"] == wt.path else None,
                    tests=tests.analysis(wt.branch, verdict, pr) if tests is not None else None,
                    me=me,
                    review_request=request.to_dict() if request is not None else None,
                    requests_known=known,
                    not_human=not_human,
                    report_holds=overlay is not None and overlay.holding(key, now) is not None,
                    pr_known=pr is not None or known_pr(wt.path),
                )
            )
        # The review requests no worktree holds: places with no path.
        status = getattr(engine, "status", None)
        for key, facts in (getattr(status, "remote", None) or {}).items():
            places.append(Place("", key, (), facts.pr, me=me,
                                review_request=facts.review_request, requests_known=True))
        # An exit is answered once an agent runs in its slot again, or
        # another one runs on its worktree (I4i).
        live = {(p.path, a.agent_id) for p in places for a in p.agents}
        busy = {p.path for p in places if p.running}
        self._exits = [e for e in self._exits
                       if (e.path, e.agent_id) not in live and e.path not in busy]
        return Snapshot(places, list(self._exits), list(self._jobs))

    def _agents(self, path: str) -> tuple[AgentSeen, ...]:
        engine = self._engine
        states = engine.agent_states(path)
        ids = list(states) + [a for a in engine.agent_ids(path) if a not in states]
        out = []
        for agent_id in ids:
            if engine.is_reviewer(path, agent_id):
                # Its asks show with its review (engine/owner_review.py).
                continue
            state = states.get(agent_id)
            status = state.status.value if state is not None else STARTING
            if status == AgentStatus.NO_AGENT.value:
                status = STARTING
            info = engine.get_agent(path, agent_id)
            label = info.label if info is not None else ""
            self._labels[(path, agent_id)] = label
            out.append(AgentSeen(agent_id, status, state.detail if state else "", label,
                                 state.question if state else "",
                                 state.turned if state else True))
        return tuple(out)

    def flush(self, now: float | None = None) -> list[dict[str, Any]]:
        """Re-derive the queue, emit what changed, and return the visible
        items, sorted."""
        now = self.clock() if now is None else now
        snap = self.snapshot(now)
        found = derive(snap, self.detectors)
        for keep in self.filters:
            keep(found)
        if now >= self._carry_until:
            self._carried.clear()
        since = {}
        for item_id, item in found.items():
            at = self._since.get(item_id)
            if at is None:
                at = self._carried.pop(item_id, None)
            if at is None and item.since:
                # An item that knows when it happened (a review request).
                at = min(item.since, now)
            if at is None:
                # A PR item found with the PR info (the engine's start, the
                # poller's first answer) dates from the last sign of work.
                work = self.found_at.get(item.work_item or "") if item.kind in FOUND_KINDS else None
                at = min(work, now) if work is not None else now
            item.since = since[item_id] = at
            item.owner = self._owner(item)
        self._since = since
        self._items = found

        visible: dict[str, dict[str, Any]] = {}
        reasons: dict[str, str] = {}
        self._row_parked = {}
        for item_id, item in found.items():
            if item.occurrence in self._dismissed:
                reasons[item_id] = "dismissed"
                continue
            closed_at = self.closed.get(item.work_item or "")
            if closed_at is not None and not self._asks_after(item, closed_at):
                continue
            row_park = self._work_item_park(item, now)
            if row_park is not None:
                reasons[item_id] = "parked"
                self._row_parked[item_id] = row_park
                continue
            park = self._parked.get(item_id)
            if park is not None:
                if park_holds(park, snap.place(item.worktree_path), now):
                    reasons[item_id] = "parked"
                    continue
                del self._parked[item_id]
            visible[item_id] = item.to_dict()
        restarting = now < self._carry_until
        for item_id, park in list(self._parked.items()):
            # A park on an event goes with its item (unless it may still come
            # back after a restart); one until a time stays until then.
            until = park["until"]
            if isinstance(until, str):
                if item_id not in found and not restarting:
                    del self._parked[item_id]
            elif until <= now:
                del self._parked[item_id]
        self._dismissed = {
            k: at for k, at in self._dismissed.items() if now - at < KEEP_DISMISSED
        }

        events = self._engine.events
        for item_id, item in visible.items():
            before = self._visible.get(item_id)
            if before is None:
                events.emit(ACTIONABLE_CREATED, {"item": item})
            elif before != item:
                events.emit(ACTIONABLE_UPDATED, {"item": item})
        for item_id, before in self._visible.items():
            if item_id not in visible:
                events.emit(
                    ACTIONABLE_RESOLVED,
                    {
                        "id": item_id,
                        "occurrence": before["occurrence"],
                        "reason": reasons.get(item_id)
                        or (
                            "dismissed"
                            if before["occurrence"] in self._dismissed
                            else "cleared"
                        ),
                    },
                )
        self._visible = visible
        self._save()
        return sorted(visible.values(), key=sort_key)

    def _owner(self, item: Item) -> dict[str, Any] | None:
        """The orchestrator whose session an item with no work item is from,
        while the hierarchy is on: Home shows it under its project."""
        from lazyagent.engine import hierarchy as hierarchy_mod

        if item.work_item is not None or not item.worktree_path:
            return None
        orch_id = hierarchy_mod.session_orch(item.worktree_path)
        engine = self._engine
        if orch_id is None or not hierarchy_mod.enabled(engine) \
                or engine.hierarchy.get(orch_id) is None:
            return None
        return engine.hierarchy.fact_of(orch_id)

    def _asks_after(self, item: Item, closed_at: float) -> bool:
        """The item is an ask, made after its row closed at ``closed_at``
        (0.0: any time). What an agent's status says dates from that status:
        a dialog a brief stood for shows as an item only later."""
        if not item.is_ask or not closed_at:
            return item.is_ask
        since = None
        if item.agent_id is not None and item.kind in AGENT_KINDS:
            since = self._engine.status.since(item.worktree_path or "", item.agent_id)
        return (item.since if since is None else min(item.since, since)) > closed_at

    def parked_counts(self) -> dict[str, int]:
        """work item → how many of its items the row's park hides."""
        out: dict[str, int] = {}
        for item_id in self._row_parked:
            key = self._items[item_id].work_item
            if key is not None:
                out[key] = out.get(key, 0) + 1
        return out

    def is_parked(self, item_id: str) -> bool:
        """The user parked the item itself."""
        return item_id in self._parked

    def _work_item_park(self, item: Item, now: float) -> dict[str, Any] | None:
        """The park on the item's work item when it hides the item: every
        item but a ``now`` one (an agent blocked on an approval or an
        answer). The status projection drops a park that no longer holds
        (an event's) on its pass; one until a past time hides nothing."""
        overlay = getattr(self._engine, "overlay", None)
        gestures = getattr(overlay, "gestures", None)
        if (item.level or KINDS[item.kind].level) == "now" or not item.work_item \
                or not isinstance(gestures, dict):
            return None
        g = gestures.get(item.work_item)
        if not isinstance(g, dict) or g.get("kind") != "park" or not isinstance(g.get("park"), dict):
            return None
        until = g["park"].get("until")
        if isinstance(until, (int, float)) and until <= now:
            return None
        return g["park"]

    # --- Reads and marks ---

    def list(
        self, *, repo: str | None = None, include_hidden: bool = False,
        include_held: bool = False,
    ) -> dict[str, Any]:
        """``actionables_list``: the visible items the user has, as Home
        shows them (not the ones a pass or a hold keeps from the user; with
        ``include_held`` those too, ``held_by`` set), and the parked ones
        with ``include_hidden``, sorted, with counts."""
        self._prime()
        now = self.clock()
        claims = getattr(self._engine, "claims", None)
        if claims is not None:
            # A pass or hold that ran out is back now, its "delegation
            # lapsed" item with it, not at the next status pass.
            claims.check(now)
        visible, held = self._held(self._refresh(now))
        items = list(visible)
        if include_held:
            items = sorted(items + held, key=sort_key)
        parked = [
            self._items[i].to_dict(_public_park(self._parked[i]))
            for i in self._parked
            if i in self._items and i not in self._visible
            and self._items[i].occurrence not in self._dismissed
        ] + [
            self._items[i].to_dict(_public_park(park))
            for i, park in self._row_parked.items()
            if i in self._items and i not in self._visible and i not in self._parked
        ]
        if include_hidden:
            items = sorted(items + parked, key=sort_key)
        if repo is not None:
            items = [i for i in items if (i["work_item"] or "").startswith(f"{repo}:")]
        config = getattr(self._engine, "config", None)
        return {
            "items": items,
            "counts": {
                "now": sum(i["level"] == "now" for i in visible),
                "round": sum(i["level"] == "round" for i in visible),
                "deep": sum(i["level"] == "deep" for i in visible),
                "deep_max": config.inbox.deep_max if config is not None else 5,
                "parked": len(parked),
            },
            "generated_at": now,
        }

    def _held(
        self, visible: list[dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """``visible`` split as the status pass splits it: the items left to
        the user, and the ones the orchestrator's pass or hold keeps (with
        ``held_by``), by the same :meth:`Claims.filter`."""
        claims = getattr(self._engine, "claims", None)
        if claims is None:
            return visible, []
        by_key: dict[str, list[dict[str, Any]]] = {}
        for item in visible:
            if item["work_item"] is not None:
                by_key.setdefault(item["work_item"], []).append(item)
        kept: set[str] = set()
        holders: dict[str, dict[str, Any] | None] = {}
        for key, items in by_key.items():
            kept.update(i["id"] for i in claims.filter(key, items))
            holders[key] = claims.held_by(key)
        mine, held = [], []
        for item in visible:
            key = item["work_item"]
            if key is None or item["id"] in kept:
                mine.append(item)
            else:
                held.append(dict(item, held_by=holders[key]))
        return mine, held

    def found(self, item_id: str) -> Item | None:
        """The item as the last pass found it (its condition holds), shown,
        parked or dismissed."""
        return self._items.get(item_id)

    def _prime(self) -> None:
        """The item rules' items come from the status projection's pass:
        before its first one, run it (it flushes this queue)."""
        status = getattr(self._engine, "status", None)
        if status is not None and not getattr(status, "_primed", True):
            status.flush()

    def get(self, item_id: str) -> dict[str, Any]:
        self._prime()
        self._refresh(self.clock())
        item = self._items.get(item_id)
        if item is None or item.occurrence in self._dismissed:
            raise ValueError(f"No actionable {item_id!r}: it is resolved or dismissed")
        return item.to_dict(_public_park(self._parked.get(item_id)))

    def mark(
        self, item_id: str, action: str, *, until: Any = None, by: str = "user"
    ) -> dict[str, Any]:
        """Dismiss the item's current occurrence, park it until ``until``,
        or unpark it. Returns the item (``park`` set while parked)."""
        if action not in MARK_ACTIONS:
            raise ValueError(f"action must be one of {', '.join(MARK_ACTIONS)}")
        self._prime()
        now = self.clock()
        self._refresh(now)
        if action == "undismiss":
            return self._undismiss(item_id, now)
        item = self._items.get(item_id)
        if item is None or item.occurrence in self._dismissed:
            raise ValueError(f"No actionable {item_id!r}: it is resolved or dismissed")
        if action == "dismiss":
            self._dismissed[item.occurrence] = now
            self._parked.pop(item_id, None)
            # Nothing else clears these: forget them (undismiss brings them
            # back for a while).
            undo: dict[str, Any] = {
                "at": now,
                "occurrence": item.occurrence,
                "since": item.since,
                "exits": [e for e in self._exits if _exit_id(e) == item_id],
                "jobs": [j for j in self._jobs if _id(JOB, j.job_id) == item_id],
                "hooks": [],
            }
            self._exits = [e for e in self._exits if _exit_id(e) != item_id]
            self._jobs = [j for j in self._jobs if _id(JOB, j.job_id) != item_id]
            for hook in self.on_dismiss:
                back = hook(item)
                if back is not None:
                    undo["hooks"].append(back)
            self._undo = {k: u for k, u in self._undo.items() if now - u["at"] < UNDO_FOR}
            self._undo[item_id] = undo
        elif action == "park":
            until = check_until(until, now)
            place = self.snapshot().place(item.worktree_path)
            self._parked[item_id] = new_park(until, place, now, by)
        else:
            self._parked.pop(item_id, None)
        self._refresh(now)
        park = self._parked.get(item_id)
        return item.to_dict(_public_park(park))

    def _undismiss(self, item_id: str, now: float) -> dict[str, Any]:
        """Bring back the dismissed current occurrence of ``item_id``, and
        what its dismissal forgot (within :data:`UNDO_FOR`)."""
        undo = self._undo.pop(item_id, None)
        if undo is not None and now - undo["at"] >= UNDO_FOR:
            undo = None
        item = self._items.get(item_id)
        if item is not None and item.occurrence in self._dismissed:
            occurrence = item.occurrence
        elif undo is not None and undo["occurrence"] in self._dismissed:
            occurrence = undo["occurrence"]
        else:
            if undo is not None:
                self._undo[item_id] = undo
            raise ValueError(f"Nothing to undo: {item_id!r} is not dismissed")
        del self._dismissed[occurrence]
        if undo is not None and undo["occurrence"] == occurrence:
            self._exits = [*self._exits, *undo["exits"]][-MAX_EVENTS:]
            self._jobs = [*self._jobs, *undo["jobs"]][-MAX_EVENTS:]
            for back in undo["hooks"]:
                back()
            # The same occurrence, not a new one.
            self._since.setdefault(item_id, undo["since"])
        self._refresh(now)
        item = self._items.get(item_id)
        if item is None:
            raise ValueError(f"{item_id!r} came back but its condition has cleared")
        return item.to_dict(_public_park(self._parked.get(item_id)))

    def items_of(self, work_item: str, kinds: Iterable[str]) -> list[Item]:
        """The items the last pass found on ``work_item`` (shown, parked or
        dismissed) of ``kinds``, in inbox order."""
        kinds = set(kinds)
        found = [i for i in self._items.values() if i.work_item == work_item and i.kind in kinds]
        return sorted(found, key=lambda i: sort_key(i.to_dict()))

    def _refresh(self, now: float) -> list[dict[str, Any]]:
        """:meth:`flush`, and the rows follow when the queue changed."""
        before = self._visible
        visible = self.flush(now)
        if self._visible != before:
            self._engine.status.mark_dirty()
        return visible

    # --- Store ---

    def _serialize(self) -> str:
        return json.dumps(
            {
                "version": VERSION,
                "since": dict(sorted({**self._carried, **self._since}.items())),
                "dismissed": dict(sorted(self._dismissed.items())),
                "parked": dict(sorted(self._parked.items())),
            },
            indent=1,
        )

    def _save(self) -> None:
        if self._path is None:
            return
        text = self._serialize()
        if text == self._saved:
            return
        try:
            self._path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            _atomic_write(self._path, text.encode())
            self._saved = text
        except OSError as e:
            log.warning("could not write actionables to %s: %s", self._path, e)



def format_items(result: dict[str, Any], now: float | None = None) -> str:
    """``actionables_list``'s answer as plain text, one item a line."""
    now = time.time() if now is None else now
    counts = result["counts"]
    head = f"NOW {counts['now']}   ROUND {counts['round']}"
    if counts.get("deep"):
        head += f"   TO SIT DOWN WITH {counts['deep']} of {counts.get('deep_max', 5)}"
    if counts.get("parked"):
        head += f"   ({counts['parked']} parked)"
    lines = [head]
    for item in result["items"]:
        where = item["work_item"] or item["worktree_path"] or ""
        where = where.partition(":")[2] if item["work_item"] else where
        text = " · ".join(p for p in (where, item["label"], item["detail"]) if p)
        parked = " (parked)" if item.get("park") else ""
        lines.append(
            f"{item['level']:<6} {item['title']}: {text}{parked}  "
            f"{format_age(now - item['since'])}"
        )
    if len(lines) == 1:
        lines.append("nothing needs you")
    return "\n".join(lines)
