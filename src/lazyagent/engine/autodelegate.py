"""Opt-in auto-delegation of stalled items (proposal 0013, inbox-plan.md §7,
Q-B33).

Off by default. ``[inbox] auto_delegate`` in ``.lazyagent.toml`` lists the
kinds it acts on; ``inbox_config_set`` writes the same keys (the file stays
the source of truth). When a stalled item of a listed kind is in the inbox,
the engine does what the manual Delegate key does, with no model deciding:

- target ``owner`` (default): the branch's owner agent gets a fixed brief.
  A live one when idle (a busy one once its turn is over); a dead one is
  restored with its notes first; only with no owner at all is one spawned
  with the brief, within the spawn caps.
- target ``orchestrator``: a claim (Pass to orchestrator, claims.py), as the
  gesture makes, while an orchestrator runs.

Limits, as code: at most :data:`MAX_ATTEMPTS` attempts per item while its
condition lasts (the "fingerprint": the item open, gone while an agent
works on it, back when it stops; it resets once the condition clears),
``[inbox] auto_delegate_max_per_day`` (10) a day, never on the default or a
protected branch, never on a teammate's branch (the branch's last commit is
by someone else). After two failed attempts the item becomes an engine
brief in To sit down with (what was tried, the agent's last lines).

Kinds: ``conflict_with_base`` (the inbox's ``conflict``), ``agent_dead``
(``exited``) and ``ci_red`` (``ci`` and ``ci_failed``: a fresh red run on
the branch's head, engine/actions.py, with no agent at work). A CI brief
carries the failed-log summary, as the Delegate key's line does.

**The skip list.** ``[inbox] auto_delegate_skip_checks`` names failing
checks no agent can fix (a nondeterministic eval, a label gate): check,
workflow or job names, fnmatch globs, compared without case. A red whose
failing checks are all on it is not delegated: the item stays the user's,
and the row says ``auto-delegation skipped: <check> is on the skip list``
(``auto_delegate`` on the row, and in Why?). With other failing checks too,
it is delegated, and the brief names the ones to leave alone. A red Actions
run is one check per failed job (its job or its workflow name may match),
or its workflow while its jobs are unknown; a failing PR check that is not
an Actions run counts by its name, and so does every failing PR check when
Actions has no red run on the head.

**Nondeterministic checks** (``[ci] nondeterministic`` in rules.toml,
proposal 0014 R5). A red check listed there and *not* on the skip list is
delegated like any other, but its brief asks the agent to investigate, not
to "fix the test": read the suite's recent runs on the base, run it on the
head itself (through the user's slot or lock for that suite, when its
instructions define one), then fix a real regression or file ``ci_attest``
with the evidence. A check on both lists is skipped: the skip list wins,
the item stays the user's. To let agents attest a suite, take it off the
skip list.

**Waiting is not failing.** An attempt whose agent ends its turn waiting
on the user (an open brief or question of its own, a tool approval, its
``waiting_for_user``) has not failed: it is not counted, and nothing is
sent again while the wait lasts.

**Never against the agent.** Nothing is sent, and no attempt counted,
while an agent on the branch runs or holds the ball by its own
``status_report`` (``ball: "agent"``, or ``"others"`` with an ``until``
ahead; ``overlay.holding``): it is at it. The item is folded into the row
meanwhile (``place.agent_holds``), and its attempts are kept: they start
again only once the condition stayed cleared for :data:`RESET_AFTER` with
nobody holding it. At most one engine brief per item is open at a time.

**Not the agent's to touch** (proposal 0015, U1). Nothing is sent about
an item whose row is parked (the user's park or a feeder's ``waiting``),
or held by an orchestrator or passed to it by the user. An approved PR (a
reviewer's approval, or the user's ``owner_approve``) is no reason: its red
CI or its conflict is delegated, and the agent follows the user's PR flow (a
clean base merge pushed and mentioned; a real conflict resolution or code
change needs a new review). To keep an approved PR untouched while it
waits to be merged, park it. A dismissed item, or one the user parked by itself, never reaches this pass
(``actionables.flush`` hides it). The row says why
(``auto-delegation skipped: <reason>``, in Why? too), and the engine log
says it once per reason; no attempt is counted.

**A full cap is not a failure** (U2). A spawn refused by ``[orchestrator]
max_concurrent_agents`` or ``max_spawns_per_day`` uses up no attempt and
nothing of the day's count: the row says ``auto-delegation waiting for a
free agent slot`` (one timeline line per wait), and the attempt runs again
on the first pass the caps have room.

**The engine's brief closes itself** (``resolved``) once its item no longer
holds with no agent at work, and is ``superseded`` when the branch's agent
files a brief of its own after it: each with a timeline line.

**A failed attempt says why.** Each attempt's line in the final brief says
what the agent did: whether it committed (the worktree's head before and
after), its last ``status_report`` line, and the last bullets of its notes'
Pending and Doubts.

**Under the hierarchy** (proposal 0015, phase H5b-2; only with
``[hierarchy] enabled``, and only for an item a project owns: main's items
keep all of the above). The fix runs on behalf of the item's owner
orchestrator:

- A spawn takes from the owner project's share (``[hierarchy.shares]``,
  lowered by the project's ``limits``) as well as from the global caps; a
  project at its share waits for a free slot (U2), it is never over-spawned.
  The spawned agent's finished turns are held for the owner orchestrator
  (``orch:<id>``), as any worker it spawns itself.
- Its mandate: a spawn needs ``spawn_worker`` in the owner's ``away_allow``
  (``[orchestrator]`` and ``[hierarchy.mandate.project]``). Without it no
  agent is spawned; the item goes to the owner orchestrator at once.
- What it cannot fix (two failed attempts) is the same engine brief, routed
  as H2b routes an agent's brief: to the nearest alive orchestrator on the
  item's owner chain, which answers it (a free-text line to the agent) or
  escalates it one hop at a time up to the user. With no orchestrator
  alive on the chain, or the item kept for the user, it is the user's.
- ``base_sync``: a real project's integration branch (its ``base_branch``)
  that has fallen behind the repo's base (``origin/<default>`` as of the
  last fetch, else the local branch) is an item of its own, ``base_behind``;
  the brief asks its owner agent (the project worker) to merge the base in,
  push, and open no PR. It is read every :data:`BEHIND_POLL` seconds, and
  only while no agent works in that worktree.

**A rule's delegation.** ``auto_delegate`` may also name a rule of the user's
with a ``[rule.delegate]`` table, as ``rule:<id>`` (rules/delegate.py): while
its item is in the inbox, the branch's agent gets the rule's brief. Everything
above applies (idle agent first, restore, spawn within the caps, attempts, the
day's count, the parked / held / passed and protected or teammate's branches),
except that:

- it always goes to the branch's agent (``auto_delegate_target`` is for the
  kinds above);
- it fires once per value of the rule's ``once``, by default the PR's head
  (rule_runs.py, kept over a restart), one rule's work at a time per row;
- the row is ``on_it`` meanwhile, over several turns, also while the agent
  waits for the user (delegation.py). A turn that ends with none of the ends
  the brief names is a failed attempt; ``cannot`` uses them all up;
- the brief is the user's text and widens nothing: the letter says that what
  is never done alone (orchestrator.py ``NEVER_ALONE``) stays the user's.
"""

from __future__ import annotations

import asyncio
import fnmatch
import logging
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from lazyagent.agent_providers import resolve_permission_mode
from lazyagent.engine import actions
from lazyagent.engine import hierarchy as hierarchy_mod
from lazyagent.engine.delegation import CI_KINDS, SUMMARY_WAIT, with_summary
from lazyagent.engine.methods import SpawnCapRefused
from lazyagent.engine.orchestrator import _git
from lazyagent.engine.rule_runs import OPEN, RULE_PREFIX, agent_text
from lazyagent.engine.rules.catalog import ID_RE
from lazyagent.models import default_base

if TYPE_CHECKING:
    from lazyagent.engine.engine import Engine

log = logging.getLogger(__name__)

# Config name → the inbox kinds it acts on.
KINDS: dict[str, tuple[str, ...]] = {
    "conflict_with_base": ("conflict",),
    "agent_dead": ("exited",),
    "ci_red": ("ci", "ci_failed"),
    # Phase H5b-2: only with [hierarchy] enabled (its item is the engine's).
    "base_sync": ("base_behind",),
}
BASE_BEHIND = "base_behind"
# How often a project's integration branch is compared with its base.
BEHIND_POLL = 600.0
TARGETS = ("owner", "orchestrator")
MAX_ATTEMPTS = 2
# How long an item must stay cleared, with no agent holding it, before its
# attempts start again: a PR's mergeability reads unknown for a while
# after a push, and the item coming back then is the same one (I4i).
RESET_AFTER = 600.0
PROTECTED = ("main", "master")
_RUNNING = ("running", "starting")
# The agent waits on the user: its attempt has not failed.
_WAITING = ("waiting_for_user", "waiting_for_approval")
# At its prompt: before its first turn (a restore given the brief by
# letter), the agent has not tried yet, so its attempt has not failed.
_AT_PROMPT = ("waiting",)
_ASKS = ("approval", "question", "turn_question")
_WHAT = {
    "conflict": "a merge conflict with its base",
    "exited": "an agent that exited",
    "ci": "red CI on its head",
    "ci_failed": "red CI on its head",
    BASE_BEHIND: "fallen behind its base",
}
WAITING_SLOT = "auto-delegation waiting for a free agent slot"


# Notes sections whose last bullets say where a failed attempt stopped.
NOTES_SECTIONS = ("Pending", "Doubts")
NOTES_BULLETS = 2


def is_kind(name: Any) -> bool:
    """A name ``[inbox] auto_delegate`` takes: a kind, or ``rule:<id>``."""
    if not isinstance(name, str):
        return False
    return name in KINDS or (
        name.startswith(RULE_PREFIX) and ID_RE.match(name[len(RULE_PREFIX):]) is not None)


def _letter_tag(slot: tuple[str, str]) -> str:
    return f"auto_delegate:{slot[0]}:{slot[1]}"


class NotInMandate(ValueError):
    """The owner orchestrator's mandate does not allow spawning a worker:
    the item goes to it at once (phase H5b-2)."""


def base_sync_text(branch: str, state: str, base: str, attempt: int) -> str:
    """The brief of a ``base_behind`` item: merge the base in, no PR."""
    return (
        f"lazyagent auto-delegation (attempt {attempt} of {MAX_ATTEMPTS}): branch "
        f"{branch}, your project's base branch, has {_WHAT[BASE_BEHIND]} ({state}). "
        f"Fetch, merge {base} into {branch} (resolve any conflict; run the tests), push "
        f"{branch}, then end your turn. Open no PR and merge nothing else; ask with "
        "request_decision if a conflict needs a choice."
    )


def brief_text(branch: str, kind: str, state: str, attempt: int,
               leave: list[str] | None = None,
               nondeterministic: list[str] | None = None) -> str:
    text = (
        f"lazyagent auto-delegation (attempt {attempt} of {MAX_ATTEMPTS}): branch "
        f"{branch} has {_WHAT.get(kind, kind)} ({state}). Fix it on this branch, then "
        "end your turn. Do not merge it, and ask with request_decision if it needs "
        "a choice."
    )
    if leave:
        text += (
            f" Leave the failing {_names(leave)} alone: "
            f"{'it is' if len(leave) == 1 else 'they are'} on the user's skip list "
            "([inbox] auto_delegate_skip_checks), not yours to fix."
        )
    if nondeterministic:
        one = len(nondeterministic) == 1
        text += (
            f" {_names(nondeterministic)} {'is' if one else 'are'} nondeterministic (the pass "
            "rate varies run to run; the user's [ci] nondeterministic): do not edit the test "
            "to make it pass. Investigate: read its recent runs on the base branch (at least "
            "5, with their pass rates) and run it on this head yourself (at least 3 times; if "
            "your instructions define a slot or lock for running this suite, request it "
            "before each run and release it after). If your runs are clearly worse than the "
            "base's, fix the regression; otherwise file ci_attest with that evidence."
        )
    return text


def nondeterministic_checks(engine: Any, key: str, names: list[str]) -> list[str]:
    """Of ``names`` (failing checks as :func:`failing_checks` shows them),
    those ``[ci] nondeterministic`` lists, by their job's name."""
    from lazyagent.engine.ci_tests import bare_job, check_id

    config = engine.status.catalog.ci
    if not config.nondeterministic:
        return []
    try:
        _, runs = actions.red_runs(engine, key)
    except ValueError:
        return []
    out: list[str] = []
    for run in runs:
        for job in run.failed_jobs or ():
            if job.name in names and config.is_nondeterministic(check_id(run, job.name), job.name) \
                    and bare_job(job.name) not in out:
                out.append(bare_job(job.name))
    return out


def _names(names: list[str]) -> str:
    return ", ".join(names)


def skip_reason(engine: Any, row: dict[str, Any]) -> str | None:
    """Why auto-delegation leaves ``row``'s items alone (U1), or None."""
    gesture = row.get("gesture") or {}
    if row.get("zone") == "parked" or gesture.get("kind") == "park":
        by = gesture.get("by") or ""
        if gesture.get("waiting") or by.startswith("feeder:"):
            text = gesture.get("text")
            return f"waiting ({text})" if text else "waiting"
        return "parked"
    hold = row.get("hold")
    if hold is not None and not hold.get("auto"):
        return f"held by {hold.get('holder') or 'the orchestrator'}"
    claim = row.get("claim")
    if claim is not None and claim.get("by") != "engine":
        return "passed to the orchestrator"
    # An approval (a reviewer's or the user's) is no reason: an approved PR
    # with red CI or a conflict is delegated. Parking it keeps it untouched.
    return None


def skipped_text(names: list[str]) -> str:
    """``auto-delegation skipped: eval-suite is on the skip list``."""
    verb = "is" if len(names) == 1 else "are"
    return f"auto-delegation skipped: {_names(names)} {verb} on the skip list"


def failing_checks(engine: Any, key: str) -> list[tuple[str, tuple[str, ...]]]:
    """A CI item's failing checks: ``(name shown, names it matches by)``;
    see "The skip list" in the module docstring."""
    try:
        _, runs = actions.red_runs(engine, key)
    except ValueError:
        return []
    out: list[tuple[str, tuple[str, ...]]] = []
    for run in runs:
        jobs = run.failed_jobs or ()
        if jobs:
            out += [(j.name, (j.name, run.workflow)) for j in jobs]
        else:
            out.append((run.workflow, (run.workflow,)))
    path = engine.status.path_of(key)
    pr = engine.get_pr_info(path) if path is not None else None
    if pr is not None and pr.state.upper() == "OPEN":
        if runs:
            names = [c["name"] for c in actions.other_checks(pr)]
        else:
            names = [c.name for c in pr.checks
                     if c.conclusion.upper() in ("FAILURE", "ERROR", "TIMED_OUT")]
        out += [(n, (n,)) for n in names]
    return list({shown: (shown, names) for shown, names in out}.values())


def split_skipped(
    checks: list[tuple[str, tuple[str, ...]]], patterns: list[str]
) -> tuple[list[str], list[str]]:
    """The failing checks on the skip list (by the name that matched) and
    the rest."""
    skipped: list[str] = []
    rest: list[str] = []
    folded = [p.casefold() for p in patterns]
    for shown, names in checks:
        hit = next((n for n in names
                    if any(fnmatch.fnmatchcase(n.casefold(), p) for p in folded)), None)
        if hit is None:
            rest.append(shown)
        elif hit not in skipped:
            skipped.append(hit)
    return skipped, rest


class AutoDelegate:
    """The engine's auto-delegation; see the module docstring."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        # (key, kind) → {count, in_flight, agent, tries: [text], briefed}
        self.attempts: dict[tuple[str, str], dict[str, Any]] = {}
        self._day = ""
        self.today = 0
        self._busy: set[tuple[str, str]] = set()
        # key → "auto-delegation skipped: …" (the skip list), last pass.
        self.skipped: dict[str, str] = {}
        # key → what became of the work a rule handed over (rule_runs.py).
        self.lines: dict[str, str] = {}
        # The rule: names already warned about (no such rule, or no brief).
        self._warned: set[str] = set()
        # key → the U1 reason last logged (once per reason).
        self._logged: dict[str, str] = {}
        # Whether a branch is a teammate's (tests replace it).
        self.teammate: Callable[[str, str], Awaitable[bool]] = _teammate
        # base_sync: integration worktree path → (commits behind, base), and
        # when they were last read; how to count them (tests replace it).
        self.behind: dict[str, tuple[int, str]] = {}
        self._behind_at = 0.0
        # Passes are numbered; path → the last pass an agent was at work
        # there: a count read on or before it is stale (the agent may have
        # merged the base meanwhile).
        self._pass = 0
        self._read_pass = -1
        self._worked: dict[str, int] = {}
        self._behind_busy = False
        self.count_behind: Callable[[str, str], Awaitable[int | None]] = _count_behind

    def check(self, rows: dict[str, dict[str, Any]], items: list[dict[str, Any]], now: float) -> None:
        config = self._engine.config.inbox
        self.lines = {}
        for key, row in rows.items():
            line = self._engine.rule_runs.line(key)
            if line is not None:
                self.lines[key] = row["auto_delegate"] = line
        if not config.auto_delegate:
            self.attempts.clear()
            self.skipped = {}
            return
        day = time.strftime("%Y-%m-%d", time.localtime(now))
        if day != self._day:
            self._day, self.today = day, 0
        wanted = {kind for name in config.auto_delegate for kind in KINDS.get(name, ())}
        if BASE_BEHIND in wanted:
            items = [*items, *self._base_items(rows, now)]
        open_items = {
            (i["work_item"], i["kind"]): i
            for i in items
            if i["kind"] in wanted and i["work_item"] is not None
            # The catalog may say an agent cannot resolve it (I4h).
            and i.get("delegable", True)
        }
        rule_items = self._rule_items(items, config.auto_delegate)
        for slot, attempt in list(self.attempts.items()):
            if slot[1].startswith(RULE_PREFIX):
                continue
            if slot in open_items:
                if attempt["in_flight"] and attempt.get("left") and slot not in self._busy:
                    if self._engine.first_responder.mailbox.pending(_letter_tag(slot)):
                        continue  # it has not even read the brief: nothing sent again
                    if self._waiting(slot[0], attempt, items) or self._at_it(rows.get(slot[0]), now):
                        continue  # on the user: not a failure, nothing sent again
                    # Back after the agent's go: that attempt failed.
                    attempt["in_flight"] = attempt["left"] = False
                continue
            if attempt["in_flight"]:
                # The agent is at it (or the condition cleared).
                attempt["left"] = True
            row = rows.get(slot[0])
            if row is not None and self._at_it(row, now):
                attempt.pop("gone", None)  # folded while the agent holds it
                continue
            # The condition cleared (or the item went away): reset, once it
            # stayed so for a while.
            gone = attempt.setdefault("gone", now)
            if (row is None or now - gone >= RESET_AFTER) and slot not in self._busy:
                del self.attempts[slot]
        skipped: dict[str, str] = {}
        logged: dict[str, str] = {}
        for slot, item in open_items.items():
            row = rows.get(slot[0])
            reason = skip_reason(self._engine, row) if row is not None else None
            if reason is not None and not self._at_it(row, now):
                # Not the agent's to touch (U1): visible, never counted.
                text = f"auto-delegation skipped: {reason}"
                skipped[slot[0]] = row["auto_delegate"] = text
                logged[slot[0]] = reason
                if self._logged.get(slot[0]) != reason:
                    log.info("%s on %s: %s", slot[1], slot[0], text)
                continue
            attempt = self.attempts.setdefault(
                slot, {"count": 0, "in_flight": False, "agent": None, "tries": [], "briefed": False}
            )
            attempt.pop("gone", None)
            if slot[1] in CI_KINDS:
                checks = failing_checks(self._engine, slot[0])
                leave, rest = split_skipped(checks, config.auto_delegate_skip_checks or [])
                if leave and not rest:
                    skipped[slot[0]] = skipped_text(leave)
                    if row is not None:
                        row["auto_delegate"] = skipped[slot[0]]
                    continue
                attempt["leave"] = leave
                # The skip list wins over [ci] nondeterministic.
                attempt["nondeterministic"] = nondeterministic_checks(self._engine, slot[0], rest)
            if attempt["in_flight"] or slot in self._busy or attempt["briefed"] or attempt.get("skip"):
                continue
            if attempt.get("capped"):
                if self._engine.spawn_caps.full(self._engine, self._share(slot[0])) is not None:
                    skipped[slot[0]] = WAITING_SLOT
                    if row is not None:
                        row["auto_delegate"] = WAITING_SLOT
                    continue  # still full: try again once a slot frees
            if row is None or row["worktree_path"] is None:
                continue
            if self._at_it(row, now):
                continue  # the agent is on it: never fight it
            if attempt["count"] >= MAX_ATTEMPTS:
                attempt["briefed"] = True
                if self._open_brief(slot):
                    continue  # one already stands (an engine restart forgot it)
                self._busy.add(slot)
                self._spawn(self._brief(slot, row, item, attempt, now))
                continue
            if config.auto_delegate_max_per_day and self.today >= config.auto_delegate_max_per_day:
                continue
            if self._protected(row):
                continue
            self._busy.add(slot)
            self._spawn(self._attempt(slot, row, item, attempt))
        self._check_rules(rows, rule_items, items, skipped, logged, now)
        self.skipped = skipped
        self._logged = logged
        self._close_briefs(rows, open_items | rule_items)

    # --- A rule's delegation ---

    def _rule_items(self, items: list[dict[str, Any]],
                    names: list[str]) -> dict[tuple[str, str], dict[str, Any]]:
        """``(key, "rule:<id>")`` → the item of each rule opted in."""
        runs = self._engine.rule_runs
        wanted = {n for n in names if n.startswith(RULE_PREFIX)}
        for name in wanted - self._warned:
            if runs.rule(name[len(RULE_PREFIX):]) is None:
                self._warned.add(name)
                log.warning("[inbox] auto_delegate %r: no rule of that id with [rule.delegate]",
                            name)
        return {
            (i["work_item"], RULE_PREFIX + i["rule_id"]): i
            for i in items
            if i.get("rule_id") and RULE_PREFIX + i["rule_id"] in wanted
            and i["work_item"] is not None and runs.rule(i["rule_id"]) is not None
        }

    def _check_rules(self, rows: dict[str, dict[str, Any]],
                     items: dict[tuple[str, str], dict[str, Any]], shown: list[dict[str, Any]],
                     skipped: dict[str, str], logged: dict[str, str], now: float) -> None:
        engine = self._engine
        runs = engine.rule_runs
        config = engine.config.inbox
        for slot in [s for s in self.attempts if s[1].startswith(RULE_PREFIX)]:
            if slot not in items and slot not in self._busy and (
                    slot[0] not in rows or (run := runs.get(slot[0], slot[1][len(RULE_PREFIX):]))
                    is None or run["outcome"] not in OPEN):
                del self.attempts[slot]
        for slot, item in items.items():
            key, rule_id = slot[0], item["rule_id"]
            row = rows.get(key)
            if row is None or row["worktree_path"] is None or slot in self._busy:
                continue
            d = engine.delegations.store.get(key)
            if d is not None and d["phase"] == "on_it":
                continue  # its agent has it, or has something else first
            run = runs.get(key, rule_id)
            fresh = runs.key_of(key, runs.rule(rule_id))
            going = run is not None and run["outcome"] in OPEN and run["by"] == "engine"
            if run is not None and not going and (fresh is None or fresh in run["keys"]):
                continue  # once per key: it was handed over already
            if self._at_it(row, now) or self._waiting(key, {}, shown):
                continue  # at work, or waiting for the user's answer
            reason = skip_reason(engine, row)
            if reason is None and fresh is None and not going:
                reason = "what the rule fires once for is unknown"
            if reason is not None:
                text = f"auto-delegation skipped: {reason}"
                skipped[key] = row["auto_delegate"] = text
                logged[key] = reason
                if self._logged.get(key) != reason:
                    log.info("%s on %s: %s", slot[1], key, text)
                continue
            count = run["attempts"] if going and run is not None else 0
            attempt = self.attempts.get(slot)
            if attempt is None or (not going and attempt["key"] != fresh):
                attempt = self.attempts[slot] = {
                    "count": count, "in_flight": False, "agent": run["agent"] if going else None,
                    "tries": [], "briefed": False, "key": fresh}
            attempt["count"] = count
            if attempt.get("skip"):
                continue
            if attempt.get("capped") and engine.spawn_caps.full(
                    engine, self._share(key)) is not None:
                skipped[key] = row["auto_delegate"] = WAITING_SLOT
                continue
            if count >= MAX_ATTEMPTS:
                runs.end(key, rule_id, "gave_up", (run or {}).get("note") or "")
                if not self._open_brief(slot):
                    self._busy.add(slot)
                    self._spawn(self._brief(slot, row, item, attempt, now))
                continue
            if config.auto_delegate_max_per_day and self.today >= config.auto_delegate_max_per_day:
                continue
            if self._protected(row):
                continue
            self._busy.add(slot)
            self._spawn(self._attempt(slot, row, item, attempt))

    def _counted(self, slot: tuple[str, str], attempt: dict[str, Any], count: int) -> None:
        """``slot``'s attempts so far; a rule's are kept over a restart."""
        attempt["count"] = count
        if slot[1].startswith(RULE_PREFIX):
            self._engine.rule_runs.count(slot[0], slot[1][len(RULE_PREFIX):], count)

    # --- The hierarchy (phase H5b-2) ---

    def owner(self, key: str) -> str | None:
        """The orchestrator (a project or a part) the fix runs for: ``key``'s
        owner with ``[hierarchy] enabled``; None for main's items and with
        the hierarchy off (today's behaviour)."""
        engine = self._engine
        if not hierarchy_mod.enabled(engine):
            return None
        owner = hierarchy_mod.owner_of(engine, key)
        return None if owner == hierarchy_mod.MAIN else owner

    def _share(self, key: str) -> str | None:
        """The project whose share a spawn for ``key`` takes from."""
        owner = self.owner(key)
        return self._engine.hierarchy.project_of(owner) if owner is not None else None

    def _integration(self) -> list[tuple[str, str]]:
        """``(worktree path, base branch)`` of each active real project's
        integration worktree."""
        engine = self._engine
        out: list[tuple[str, str]] = []
        for record in engine.hierarchy.records.values():
            if record.level != "project" or record.kind != "project" \
                    or record.state != "active" or not record.base_branch:
                continue
            wt = next((w for w in engine.worktrees
                       if w.branch == record.base_branch and not w.is_main
                       and not getattr(w, "is_bare", False)), None)
            if wt is not None:
                out.append((wt.path, record.base_branch))
        return out

    def _base_items(self, rows: dict[str, dict[str, Any]], now: float) -> list[dict[str, Any]]:
        """``base_behind`` items: integration branches behind their base,
        while no agent works there (the item is "gone" while one does, as
        an inbox item is)."""
        engine = self._engine
        if not hierarchy_mod.enabled(engine):
            return []
        integration = self._integration()
        self._pass += 1
        out: list[dict[str, Any]] = []
        stale = False
        for path, _branch in integration:
            key = engine.status.key_of(path)
            row = rows.get(key) if key is not None else None
            if row is None:
                continue
            if self._at_it(row, now):
                self._worked[path] = self._pass
                continue
            if self._worked.get(path, -1) >= self._read_pass:
                stale = True  # read again before acting on it
                continue
            count, base = self.behind.get(path, (0, ""))
            if count <= 0:
                continue
            plural = "commit" if count == 1 else "commits"
            out.append({"work_item": key, "kind": BASE_BEHIND, "base": base,
                        "state": f"{count} {plural} behind {base}"})
        if integration and not self._behind_busy \
                and (stale or now - self._behind_at >= BEHIND_POLL):
            self._behind_at = now
            self._read_pass = self._pass
            self._behind_busy = True
            self._spawn(self._read_behind(integration))
        return out

    async def _read_behind(self, integration: list[tuple[str, str]]) -> None:
        engine = self._engine
        try:
            base = default_base(engine.config.default_branch, engine.worktrees)
            behind: dict[str, tuple[int, str]] = {}
            for path, _branch in integration:
                count = await self.count_behind(path, base)
                if count is not None:
                    behind[path] = (count, base)
            changed = behind != self.behind
            self.behind = behind
            if changed:
                engine.status.mark_dirty()
        finally:
            self._behind_busy = False

    def _waiting(self, key: str, attempt: dict[str, Any], items: list[dict[str, Any]]) -> bool:
        """The attempt's agent waits on the user (an open brief or question
        of its own, an approval, or its status says so), or has not had its
        first turn yet."""
        engine = self._engine
        agent_id = attempt.get("agent")
        path = engine.status.path_of(key)
        if path is not None and agent_id:
            state = engine.agent_states(path).get(agent_id)
            if state is not None and (
                state.status.value in _WAITING
                or (state.status.value in _AT_PROMPT and not state.turned)
            ):
                return True
        if any(i["work_item"] == key and i["kind"] in _ASKS
               and (not agent_id or i.get("agent_id") in (None, agent_id)) for i in items):
            return True
        return any(
            r["key"] == key and r["state"] == "open" and r.get("source") != "auto_delegate"
            and (not agent_id or r["agent"] == agent_id)
            for r in engine.decisions.store.values()
        )

    def _at_it(self, row: dict[str, Any] | None, now: float) -> bool:
        """An agent on the row runs, or holds the ball by its own report
        (``overlay.holding``: ball agent, or others with an until ahead)."""
        if row is None:
            return False
        if any(a["status"] in _RUNNING for a in row["agents"]):
            return True
        return self._engine.overlay.holding(row["key"], now) is not None

    def _open_brief(self, slot: tuple[str, str]) -> bool:
        """An engine brief about ``slot``'s item is open."""
        return any(
            r.get("source") == "auto_delegate" and r["state"] == "open" and r["key"] == slot[0]
            and r.get("item_kind") in (None, slot[1])
            for r in self._engine.decisions.store.values()
        )

    def _close_briefs(self, rows: dict[str, dict[str, Any]],
                      open_items: dict[tuple[str, str], dict[str, Any]]) -> None:
        """The engine's open briefs that no longer stand: their item cleared
        (no agent at work), or the agent filed a brief of its own since."""
        decisions = self._engine.decisions
        now = self._engine.status.clock()
        for record in list(decisions.store.values()):
            if record.get("source") != "auto_delegate" or record["state"] != "open":
                continue
            key = record["key"]
            mine = next(
                (r for r in decisions.store.values()
                 if r["key"] == key and r["state"] == "open" and r.get("source") is None
                 and r.get("created_at", 0) >= record.get("created_at", 0)),
                None,
            )
            if mine is not None:
                decisions.close(record, "superseded", now, "engine", f"replaced by {mine['id']}")
                continue
            kind = record.get("item_kind")
            holds = any(k == key and kind in (None, slot_kind, i["kind"])
                        for (k, slot_kind), i in open_items.items())
            row = rows.get(key)
            running = row is not None and any(a["status"] in _RUNNING for a in row["agents"])
            if not holds and not running:
                decisions.close(record, "resolved", now, "engine",
                                "resolved: its item no longer holds")

    def _protected(self, row: dict[str, Any]) -> bool:
        wt = self._engine.worktree(row["worktree_path"])
        branch = row["branch"]
        if wt is None or wt.is_main or not branch:
            return True
        return branch in (self._engine.config.default_branch, *PROTECTED)

    def _spawn(self, coro: Any) -> None:
        try:
            self._engine._spawn(coro)
        except RuntimeError:  # no loop: never in the engine
            coro.close()

    async def _attempt(
        self, slot: tuple[str, str], row: dict[str, Any], item: dict[str, Any],
        attempt: dict[str, Any],
    ) -> None:
        engine = self._engine
        key, kind = slot
        path = row["worktree_path"]
        try:
            if await self.teammate(path, row["branch"]):
                attempt["skip"] = True  # never: leave it to the user
                return
            await self._outcome(key, path, attempt)
            n = attempt["count"] + 1
            rule = engine.rule_runs.rule(item.get("rule_id")) \
                if kind.startswith(RULE_PREFIX) else None
            if rule is not None:
                text = agent_text(rule.id, row["branch"], engine.rule_runs.brief(key, rule),
                                  attempt=n, of=MAX_ATTEMPTS)
            elif kind.startswith(RULE_PREFIX):
                return  # the rule went meanwhile
            elif kind == BASE_BEHIND:
                text = base_sync_text(row["branch"], item["state"], item.get("base") or "", n)
            else:
                text = brief_text(row["branch"], kind, item["state"], n, attempt.get("leave"),
                                  attempt.get("nondeterministic"))
            if kind in CI_KINDS:
                text = await self._ci_summary(key, text)
            target = engine.config.inbox.auto_delegate_target
            if rule is not None:
                def adopt(agent_id: str, sent: bool) -> None:
                    engine.delegations.adopt(key, item, agent_id, text, rule, sent=sent)

                done = await self._to_owner(path, text, attempt, _letter_tag(slot), key, adopt)
            elif target == "orchestrator":
                if engine.claims.get(key) is not None:
                    return
                engine.claims.claim(key, by="engine")
                done = "passed to the orchestrator"
            else:
                done = await self._to_owner(path, text, attempt, _letter_tag(slot), key)
            self._counted(slot, attempt, n)
            attempt["in_flight"] = True
            attempt["tries"].append(f"{time.strftime('%H:%M')} {done}")
            attempt["sent"] = {"head": await engine.head_sha(path), "at": engine.status.clock()}
            self.today += 1
            attempt.pop("capped", None)
            if rule is not None:
                # Handed over again: an older head's give-up brief is moot.
                for record in list(engine.decisions.store.values()):
                    if record.get("item_kind") == kind and record["key"] == key \
                            and record["state"] == "open":
                        engine.decisions.close(record, "resolved", engine.status.clock(),
                                               "engine", "resolved: handed to the agent again")
            engine.overlay.add(key, "delegate", "engine",
                               f"auto-delegated {kind} (attempt {n}): {done}")
            engine.status.mark_dirty()
        except NotInMandate as e:
            # Not the engine's to spawn for this owner: its orchestrator's.
            log.info("auto-delegation of %s on %s: %s", kind, key, e)
            self._counted(slot, attempt, MAX_ATTEMPTS)
            attempt["tries"].append(f"{time.strftime('%H:%M')} no agent spawned: {e}")
            engine.overlay.add(key, "delegate", "engine", f"auto-delegation: {e}")
            engine.status.mark_dirty()
        except SpawnCapRefused as e:
            # A full cap is not a failed attempt (U2): wait for a free slot.
            if not attempt.get("capped"):
                log.info("auto-delegation of %s on %s waits for a free agent slot: %s",
                         kind, key, e)
                engine.overlay.add(key, "delegate", "engine", f"{WAITING_SLOT}: {e}")
            attempt["capped"] = str(e)
            engine.status.mark_dirty()
        except (ValueError, OSError) as e:
            log.warning("auto-delegation of %s on %s failed: %s", kind, key, e)
            self._counted(slot, attempt, attempt["count"] + 1)
            attempt["tries"].append(f"{time.strftime('%H:%M')} could not delegate: {e}")
        finally:
            self._busy.discard(slot)

    async def _ci_summary(self, key: str, text: str) -> str:
        engine = self._engine
        try:
            runs = actions.red_runs(engine, key)[1]
        except ValueError:
            return text
        if not runs:
            return text
        try:
            summary = await asyncio.wait_for(engine.actions.summary(runs), SUMMARY_WAIT)
        except (asyncio.TimeoutError, OSError, ValueError):
            summary = None
        return with_summary(text, summary, runs)

    async def _to_owner(self, path: str, text: str, attempt: dict[str, Any], tag: str,
                        key: str | None = None,
                        adopt: Callable[[str, bool], None] | None = None) -> str:
        """``text`` to the branch's agent: a live one, a restored one, else
        a new one. ``adopt(agent, sent)`` instead of a plain letter: a
        rule's work is a delegation of its own (``sent``: the agent was
        started with it)."""
        engine = self._engine
        mailbox = engine.first_responder.mailbox

        def post(agent_id: str) -> None:
            if adopt is not None:
                adopt(agent_id, False)
            else:
                mailbox.post((path, agent_id), text, tag=tag)

        mailbox.drop(tag)  # at most one brief per item waits in the queue
        live = engine.agent_ids(path)
        if live:
            agent_id = live[0]
            post(agent_id)
            mailbox.flush()
            attempt["agent"] = agent_id
            return f"sent to agent {agent_id}"
        manifest = engine.manifest
        entries = [e for e in (manifest.restorable.values() if manifest is not None else ())
                   if e.worktree_path == path]
        if entries:
            result = await engine.restore_agents([entries[-1].id])
            restored = result.get("restored") or []
            if restored:
                agent_id = restored[0].get("agent_id", "")
                post(agent_id)
                attempt["agent"] = agent_id
                return f"restored agent {agent_id} with the brief"
        owner = self.owner(key) if key is not None else None
        if owner is not None and "spawn_worker" not in \
                engine.first_responder.away_allowed(owner):
            raise NotInMandate(
                f"spawn worker is not within {hierarchy_mod.ref(owner)}'s mandate")
        caps = engine.spawn_caps
        reserved = caps.reserve(engine, self._share(key) if key is not None else None)
        try:
            info = await engine.spawn_agent(path, text, permission_mode=self.permissions(path))
        except BaseException:
            caps.release(reserved)
            raise
        caps.done(reserved)
        attempt["agent"] = info.agent_id
        if adopt is not None:
            adopt(info.agent_id, True)
        if owner is not None:
            # On the owner orchestrator's behalf: its finished turns are
            # held for it, as for a worker it spawned itself.
            engine.hold_for_project(path, info.agent_id, owner)
            return f"spawned agent {info.agent_id} with the brief for {hierarchy_mod.ref(owner)}"
        return f"spawned agent {info.agent_id} with the brief"

    async def _outcome(self, key: str, path: str, attempt: dict[str, Any]) -> None:
        """What the agent did on the last attempt, after its line in
        ``tries``: a commit or none, its report, its notes."""
        sent = attempt.pop("sent", None)
        if sent is None or not attempt["tries"]:
            return
        engine = self._engine
        head = await engine.head_sha(path)
        said: list[str] = []
        if sent["head"] and head:
            said.append("no commit was made" if head == sent["head"]
                        else f"it committed (head now {head[:7]})")
        agent_id = attempt.get("agent") or ""
        report = engine.overlay.reports.get(key)
        if report is not None and report.get("agent") == agent_id \
                and report.get("at", 0) >= sent["at"] and report.get("note"):
            said.append(f'its last report: "{report["note"]}"')
        notes = self._notes(path, agent_id)
        if notes:
            said.append("its notes: " + "; ".join(notes))
        if said:
            attempt["tries"][-1] += " · " + " · ".join(said)

    def _notes(self, path: str, agent_id: str) -> list[str]:
        """The last bullets of the agent's notes' Pending and Doubts."""
        engine = self._engine
        store = engine.notes
        if store is None or not agent_id:
            return []
        notes_id = engine.notes_id(path, agent_id)
        if notes_id is None or notes_id not in store:
            return []
        out: list[str] = []
        for name in NOTES_SECTIONS:
            bullets = store.section_bullets(notes_id, name)[-NOTES_BULLETS:]
            out += [f"{name}: {b}" for b in bullets]
        return out

    def permissions(self, path: str) -> str:
        """The permission mode of an agent spawned in ``path``: the mode of
        the worktree's most recent agent on record (running or restorable),
        else bypass with ``[inbox] auto_delegate_skip_permissions``, else
        ``[agents] permission_mode`` (cli when not set, or bypass)."""
        engine = self._engine
        recorded = engine.recorded_permission_mode(path)
        if recorded is not None:
            return recorded
        return resolve_permission_mode(
            None,
            engine.config.inbox.auto_delegate_skip_permissions,
            engine.config.agent.permission_mode,
        )

    async def _brief(self, slot: tuple[str, str], row: dict[str, Any], item: dict[str, Any],
                     attempt: dict[str, Any], now: float) -> None:
        try:
            await self._outcome(slot[0], row["worktree_path"], attempt)
            self._write_brief(row, item, attempt, now, slot[1])
        finally:
            self._busy.discard(slot)

    def _write_brief(self, row: dict[str, Any], item: dict[str, Any], attempt: dict[str, Any],
                     now: float, kind: str) -> None:
        engine = self._engine
        what = "Auto-delegation failed twice"
        run = engine.rule_runs.get(row["key"], item["rule_id"]) \
            if kind.startswith(RULE_PREFIX) else None
        if run is not None:
            what = f"Rule {item['rule_id']}: " + (
                f"agent {run['agent']} cannot do it" if run["note"] else "no agent got it done")
        lines: list[str] = []
        agent_id = attempt.get("agent") or ""
        if agent_id and agent_id in engine.agent_ids(row["worktree_path"]):
            try:
                lines, _ = engine.read_agent_output(row["worktree_path"], agent_id, 8)
            except ValueError:
                lines = []
        tried = "\n".join(attempt["tries"])
        if run is not None and run["note"]:
            tried += f"\nit said: {run['note']}"
        if lines:
            tried += "\nlast lines:\n" + "\n".join(lines)
        engine.decisions.engine_brief(
            key=row["key"],
            worktree_path=row["worktree_path"],
            agent_id=agent_id,
            question=f"{what}: {item['state']} on {row['branch']}",
            tried=tried,
            now=now,
            item_kind=kind,
            # A project's item: to its owner orchestrator first (H5b-2).
            route=self.owner(row["key"]) is not None,
        )


async def _count_behind(path: str, base: str) -> int | None:
    """How many commits of ``base`` (``origin/<base>`` when it resolves)
    the worktree's HEAD lacks; None when git cannot tell."""
    ref = f"origin/{base}"
    if await _git(path, "rev-parse", "--verify", "--quiet", ref) is None:
        ref = base
    out = await _git(path, "rev-list", "--count", f"HEAD..{ref}")
    try:
        return int(out) if out is not None else None
    except ValueError:
        return None


async def _teammate(path: str, branch: str) -> bool:
    """Whether the branch's last commit is by someone other than the user
    (``git config user.email``); unknown counts as the user's."""
    mine = await _git(path, "config", "user.email")
    theirs = await _git(path, "log", "-1", "--format=%ae", branch)
    return bool(mine and theirs and mine.casefold() != theirs.casefold())
