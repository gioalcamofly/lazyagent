"""``[rule.delegate]``: a user rule that hands its row to the branch's agent.

::

    [[rule]]
    id = "verify"
    when = '...'
    [rule.then]
    ball = "you"                       # it is an inbox item
    state = "approved: verify it"
    [rule.delegate]
    brief = '''
    PR #{pr.number} ({pr.url}) is approved at {pr.head_sha}. Verify it ...
    '''
    once = 'pr.head_sha'               # the default

``brief`` is text with placeholders, each a fact's name in braces, read when
the brief is sent (``{{`` and ``}}`` are plain braces). A fact's value is put
in as text on one line, never read as a placeholder or an expression.

``once`` is a text expression: the rule fires once per value of it (by
default the PR's head commit, else the worktree's). Once the agent says it is
done, the rule stops matching for that value, so the rules below it decide
the row; a new value may fire it again.

Who gets it, when, and how it ends: engine/autodelegate.py ("A rule's
delegation") and engine/rule_runs.py.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from lazyagent.engine.rules.lang import UNKNOWN, Env, Expr, RuleError, _suggest, compile_expr

DELEGATE_KEYS = frozenset({"brief", "once"})
BRIEF_CHARS = 4000
VALUE_CHARS = 300
KEY_CHARS = 300
UNKNOWN_TEXT = "(unknown)"
# The facts the default ``once`` reads.
DEFAULT_ONCE = ("pr.head_sha", "item.head_sha")

_PART = re.compile(r"\{\{|\}\}|\{([^{}]*)\}|[{}]")


@dataclass(frozen=True)
class Delegate:
    """A compiled ``[rule.delegate]``."""

    brief: str
    # Plain text, or ``(fact name,)`` for a placeholder.
    parts: tuple[str | tuple[str], ...]
    once: Expr | None = None

    @property
    def facts(self) -> frozenset[str]:
        names = {p[0] for p in self.parts if isinstance(p, tuple)}
        return frozenset(names | (self.once.facts if self.once is not None
                                  else set(DEFAULT_ONCE)))

    def text(self, ctx: Any) -> str:
        """The brief with its placeholders filled from ``ctx``."""
        return "".join(p if isinstance(p, str) else _value(p[0], ctx) for p in self.parts).strip()

    def key(self, ctx: Any) -> str | None:
        """What it fires once for; None while that is unknown (or empty)."""
        if self.once is not None:
            value = self.once.fn(ctx)
            return None if value is UNKNOWN or value == "" else str(value)[:KEY_CHARS]
        for name in DEFAULT_ONCE:
            value = ctx.fact(name)
            if value is not UNKNOWN and value:
                return str(value)
        return None

    def done(self, ctx: Any, rule_id: str) -> bool:
        """The agent already said it is done, for the current ``once``."""
        run = (ctx.facts.rule_runs or {}).get(rule_id)
        return run is not None and run.get("outcome") == "done" \
            and self.key(ctx) in run.get("keys", ())

    def gate(self, cond: Callable[[Any], Any], rule_id: str) -> Callable[[Any], Any]:
        """``cond``, false once the agent is done with it."""
        def fn(ctx: Any) -> Any:
            value = cond(ctx)
            return False if value is True and self.done(ctx, rule_id) else value

        return fn

    def to_dict(self) -> dict[str, Any]:
        return {"brief": self.brief.strip(),
                "once": None if self.once is None else " ".join(self.once.source.split())}


def _value(name: str, ctx: Any) -> str:
    from lazyagent.engine.overlay import one_line
    from lazyagent.engine.rules.doc import shown
    from lazyagent.engine.rules.facts import FACTS

    value = ctx.fact(name)
    if value is UNKNOWN or value is None:
        return UNKNOWN_TEXT
    if isinstance(value, bool):
        text = "yes" if value else "no"
    elif isinstance(value, (set, frozenset)):
        text = ", ".join(sorted(map(str, value))) or "none"
    elif FACTS[name].type.kind in ("duration", "time"):
        text = shown(FACTS[name].type.kind, value, ctx.now)
    else:
        text = str(value)
    return one_line(text, VALUE_CHARS)


def parse(raw: Any, env: Env) -> Delegate:
    """``[rule.delegate]`` checked and compiled; raises :class:`RuleError`
    (its message starts with the key at fault)."""
    if not isinstance(raw, Mapping):
        raise RuleError("delegate is a table ([rule.delegate])")
    extra = set(raw) - DELEGATE_KEYS
    if extra:
        raise RuleError(f"unknown delegate key(s) {', '.join(sorted(extra))}")
    brief = raw.get("brief")
    if not isinstance(brief, str) or not brief.strip():
        raise RuleError("brief is required in [rule.delegate]: what the agent is asked to do")
    if len(brief) > BRIEF_CHARS:
        raise RuleError(f"brief is longer than {BRIEF_CHARS} characters")
    once = None
    if "once" in raw:
        if not isinstance(raw["once"], str):
            raise RuleError("once is a text expression, such as 'pr.head_sha'")
        try:
            once = compile_expr(raw["once"], env, "text")
        except RuleError as e:
            raise RuleError(f"once: {e}") from None
    return Delegate(brief, _parts(brief, env), once)


def _parts(brief: str, env: Env) -> tuple[str | tuple[str], ...]:
    out: list[str | tuple[str]] = []
    at = 0
    for m in _PART.finditer(brief):
        out.append(brief[at:m.start()])
        at = m.end()
        if m.group() in ("{{", "}}"):
            out.append(m.group()[0])
            continue
        name = m.group(1)
        if name is None:
            raise RuleError(f"brief: a lone {m.group()!r}: write {m.group() * 2!r} for a brace")
        fact = env.facts.get(name)
        if fact is None:
            raise RuleError(f"brief: no fact {name!r}" + _suggest(name, env.facts)
                            + " (a placeholder is a fact's name; write '{{' for a brace)")
        if fact.kind == "raw":
            raise RuleError(f"brief: {name} cannot be put in text")
        out.append((name,))
    out.append(brief[at:])
    return tuple(p for p in out if p)
