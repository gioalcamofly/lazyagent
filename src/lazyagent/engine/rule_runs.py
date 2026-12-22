"""What became of the work rules handed to the branch's agent
(``[rule.delegate]``, rules/delegate.py): one **run** per work item and rule,
kept in the overlay (``rule_runs``) so an engine restart neither fires a rule
twice nor forgets how often it was tried.

A run: ``{keys, outcome, agent, by, at, ended_at, attempts, note}``. ``keys``
are the values of the rule's ``once`` it stands for: the one it fired for,
and the one when it ended (the agent's own commits do not fire it again).
``by`` is ``engine`` (auto-delegation) or ``user`` (Delegate, ``d``).
``outcome``:

- ``on_it``: the agent has it (its delegation is ``on_it``);
- ``returned``: a turn ended with neither a report that it is done, a
  question to the user nor work in the background, or the agent is gone: a
  failed attempt. Auto-delegation tries again (``attempts`` counts on,
  whatever the head is now), then gives up;
- ``done``: the agent said so (``status_report(delegation="done")``). The
  rule stops matching for these keys;
- ``cleared``: the agent's turn ended and the rule's condition no longer
  holds;
- ``gave_up``: every attempt failed, or the agent said it cannot: the user's,
  with an engine brief;
- ``taken_back``: the user took it back.

Every outcome but ``on_it`` and ``returned`` ends the run: the same key does
not fire it again. A new key starts a new run.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from lazyagent.engine.overlay import NOTE_CHARS, one_line
from lazyagent.engine.rules.facts import RowContext

if TYPE_CHECKING:
    from lazyagent.engine.engine import Engine

OPEN = ("on_it", "returned")
# What an agent may end with (status_report's ``delegation``).
ENDS = ("done", "cannot")
MAX_KEYS = 20
RULE_PREFIX = "rule:"


def agent_text(rule_id: str, branch: str, brief: str, *, attempt: int = 1, of: int = 1) -> str:
    """The letter: the user's brief, and how the agent ends it."""
    again = ("" if attempt == 1 else
             "Your last turn ended without saying how this went; carry on from there.\n")
    tries = f", attempt {attempt} of {of}" if of > 1 else ""
    return (
        f"lazyagent: the user's rule \"{rule_id}\" hands you this on branch {branch}{tries}.\n"
        f"{again}\n{brief}\n\n"
        "It is yours until you end it, over as many turns as it takes:\n"
        "- done: status_report(delegation=\"done\", note=\"<result, one line>\"), then end your turn.\n"
        "- you cannot do it: status_report(delegation=\"cannot\", note=\"<why>\").\n"
        "- you need the user: request_decision, then end your turn; it stays yours, and the "
        "answer comes to you.\n"
        "- work goes on in the background: status_report(ball=\"agent\", note=..., until=\"45m\").\n"
        "A turn that ends with none of these counts as a failed attempt. This gives you no new "
        "permission: merging to the default branch, publishing, force-pushing, deleting unpushed "
        "work, and closing or reopening a PR stay the user's."
    )


class RuleRuns:
    """The engine's runs; see the module docstring."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    @property
    def store(self) -> dict[str, dict[str, Any]]:
        return self._engine.overlay.rule_runs

    def get(self, key: str, rule_id: str) -> dict[str, Any] | None:
        return self.store.get(key, {}).get(rule_id)

    def rule(self, rule_id: str | None) -> Any:
        """The effective rule of that id, if it delegates."""
        rule = self._engine.status.catalog.by_id.get(rule_id or "")
        return rule if rule is not None and rule.delegate is not None else None

    def context(self, key: str, head: str | None = None) -> RowContext | None:
        """``key``'s facts as of the last pass; with ``head``, as if that
        commit were already the PR's head (the poller learns it later)."""
        from dataclasses import replace

        from lazyagent.engine.status import evolve

        status = self._engine.status
        facts = status.facts(key)
        if facts is None:
            return None
        if head is not None:
            pr = facts.pr
            facts = evolve(facts, head=head,
                           pr=replace(pr, head_sha=head) if pr is not None else None)
        return RowContext(facts, status.clock(), status.clock(),
                          self._engine.config.status.stalled_hours, status.catalog.not_human)

    def key_of(self, key: str, rule: Any, head: str | None = None) -> str | None:
        """The rule's ``once`` on the row now."""
        ctx = self.context(key, head)
        return rule.delegate.key(ctx) if ctx is not None else None

    def brief(self, key: str, rule: Any) -> str:
        ctx = self.context(key)
        if ctx is None:
            raise ValueError(f"No work item {key!r}")
        return rule.delegate.text(ctx)

    # --- A run's life ---

    def start(self, key: str, rule_id: str, agent: str, by: str) -> dict[str, Any]:
        """The agent has it now: a new run, or the next attempt of one."""
        now = self._engine.status.clock()
        run = self.open_run(key, rule_id)
        run.update(outcome="on_it", agent=agent, by=by, at=now, ended_at=None, note="")
        self._engine.overlay.changed()
        return run

    def open_run(self, key: str, rule_id: str) -> dict[str, Any]:
        """The run to count an attempt on: the open one, else a new one for
        the current key."""
        run = self.get(key, rule_id)
        rule = self.rule(rule_id)
        fresh = self.key_of(key, rule) if rule is not None else None
        if run is None or (run["outcome"] not in OPEN and fresh not in run["keys"]):
            run = {"keys": [], "outcome": "returned", "agent": "", "by": "engine",
                   "at": self._engine.status.clock(), "ended_at": None, "attempts": 0, "note": ""}
            self.store.setdefault(key, {})[rule_id] = run
        self._add_key(run, fresh)
        return run

    def count(self, key: str, rule_id: str, attempts: int) -> None:
        self.open_run(key, rule_id)["attempts"] = attempts
        self._engine.overlay.changed()

    def end(self, key: str, rule_id: str, outcome: str, note: str = "") -> None:
        run = self.get(key, rule_id)
        if run is None:
            return
        run.update(outcome=outcome, ended_at=self._engine.status.clock(),
                   note=one_line(note, NOTE_CHARS))
        if outcome != "returned":
            rule = self.rule(rule_id)
            if rule is not None:
                self._add_key(run, self.key_of(key, rule))
            self._later(key, rule_id)
        self._engine.overlay.changed()
        self._engine.status.mark_dirty()

    def _add_key(self, run: dict[str, Any], value: str | None) -> None:
        if value is not None and value not in run["keys"]:
            run["keys"] = [*run["keys"], value][-MAX_KEYS:]

    async def settle(self, key: str, rule_id: str) -> None:
        """An ended run also stands for the commit the worktree is at now:
        one the agent just made is not known to the PR poller yet."""
        run, rule = self.get(key, rule_id), self.rule(rule_id)
        path = self._engine.status.path_of(key)
        if run is None or rule is None or path is None or run["outcome"] in OPEN:
            return
        head = await self._engine.head_sha(path)
        if head and run["outcome"] not in OPEN:
            self._add_key(run, self.key_of(key, rule, head))
            self._engine.overlay.changed()

    def _later(self, key: str, rule_id: str) -> None:
        coro = self.settle(key, rule_id)
        try:
            self._engine._spawn(coro)
        except RuntimeError:  # no loop: never in the engine
            coro.close()

    # --- The agent's end ---

    def ending(self, key: str, agent_id: str) -> str:
        """The rule whose work ``agent_id`` may end now; raises ValueError."""
        runs = [(run["at"], rule_id, run) for rule_id, run in self.store.get(key, {}).items()
                if run["agent"] == agent_id]
        if not runs:
            raise ValueError(
                "delegation ends work a rule of the user's handed you, and you have none: "
                "for anything else, just end your turn")
        # The one it has now, else the last one.
        _, rule_id, run = max(runs, key=lambda r: (r[2]["outcome"] == "on_it", r[0]))
        if run["outcome"] == "taken_back":
            raise ValueError(f"The user took rule {rule_id}'s work back: nothing to end")
        return rule_id

    def end_by_agent(self, key: str, agent_id: str, how: str, note: str) -> str:
        """``status_report(delegation=...)``: ``done``, or ``cannot`` (its
        attempts are used up: auto-delegation hands it to the user)."""
        from lazyagent.engine.autodelegate import MAX_ATTEMPTS

        rule_id = self.ending(key, agent_id)
        engine = self._engine
        run = self.get(key, rule_id)
        assert run is not None
        if how == "done":
            self.end(key, rule_id, "done", note)
            engine.delegations.rule_done(key, rule_id)
            text = f"agent {agent_id} done with {rule_id}"
        else:
            run["attempts"] = MAX_ATTEMPTS
            self.end(key, rule_id, "returned", note)
            engine.delegations.rule_returned(key, rule_id, f"agent {agent_id} cannot do it")
            text = f"agent {agent_id} cannot do {rule_id}"
        engine.overlay.add(key, "delegate", f"agent:{agent_id}",
                           f"{text}: {note}" if note else text)
        return rule_id

    # --- What the row says ---

    def line(self, key: str) -> str | None:
        """The row's line about its last run, while it stands for the current
        ``once``: who has it, or how it ended."""
        runs = self.store.get(key)
        if not runs:
            return None
        for rule_id, run in sorted(runs.items(), key=lambda r: -r[1]["at"]):
            rule = self.rule(rule_id)
            if rule is None:
                continue
            if run["outcome"] not in OPEN and self.key_of(key, rule) not in run["keys"]:
                continue
            return f"rule {rule_id}: {self._said(key, rule_id, run)}"
        return None

    def _said(self, key: str, rule_id: str, run: dict[str, Any]) -> str:
        agent, note = f"agent {run['agent']}", run.get("note")
        outcome = run["outcome"]
        if outcome == "on_it":
            d = self._engine.delegations.get(key)
            if d is not None and d.get("waits"):
                return f"{agent} waits for you"
            if d is not None and d.get("held"):
                return d["held"]
            return f"{agent} is on it"
        text = {
            "done": f"done by {agent}",
            "cleared": f"ended with {agent} when its condition stopped holding",
            "gave_up": f"given up, yours now ({agent})" if run["agent"] else "given up, yours now",
            "taken_back": f"you took it back from {agent}",
            "returned": "no agent could be given it" if not run["agent"]
            else f"{agent} ended its turn without saying it is done" if not note
            else f"{agent} cannot do it",
        }[outcome]
        return f"{text} · {note}" if note else text
