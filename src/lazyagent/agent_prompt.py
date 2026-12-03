"""What an agent CLI's prompt holds, read from its terminal screen.

The engine types notices into agents' terminals (engine/notices.py); it must
not do so over text a person has left there. A provider with a known input
box has a reader here (:attr:`AgentProvider.prompt_reader`).

Claude Code's box, as rendered by 2.1.318::

    ──────────────────────────────── my-session ─
    ❯ half a sentence
      a second line
    ──────────────────────────────────────────────
      ⏵⏵ auto mode on (shift+tab to cycle)

The marker is followed by a no-break space. The top rule may carry the
session's name. The box sits right under the conversation, not at the bottom
of the screen. Text the user did not type is drawn faint: the opening hint
and the suggestion after a turn are ``ESC[7m`` + their first character (the
cursor) + ``ESC[27m ESC[2m`` + the rest. An empty prompt is just the cursor,
a reversed space. A permission dialog has ``❯ 1. Yes`` with no rule above it:
that is not the input box, and reads as unknown.
"""

from __future__ import annotations

from typing import Any

EMPTY = "empty"
DRAFT = "draft"

_MARKER = "❯"
_RULE = "─"


def _text(screen: Any, y: int) -> str:
    row = screen.buffer[y]
    return "".join(row[x].data for x in range(screen.columns)).rstrip()


def _is_rule(line: str) -> bool:
    return line.startswith(_RULE * 2) and line.count(_RULE) * 2 >= len(line)


def read_claude_prompt(screen: Any) -> str | None:
    """:data:`EMPTY`, :data:`DRAFT`, or None when the screen shows no input
    box (a dialog, a menu, a provider's new look)."""
    marker = next(
        (y for y in range(screen.lines - 1, -1, -1) if _text(screen, y).startswith(_MARKER)),
        None,
    )
    if marker is None or marker == 0 or not _is_rule(_text(screen, marker - 1)):
        return None
    end = next(
        (y for y in range(marker + 1, screen.lines) if _is_rule(_text(screen, y))),
        None,
    )
    if end is None:
        return None
    cursor = faint = 0
    for y in range(marker, end):
        row = screen.buffer[y]
        for x in range(len(_MARKER) if y == marker else 0, screen.columns):
            cell = row[x]
            if not cell.data.strip():
                continue
            if cell.reverse:
                cursor += 1
            elif cell.dim:
                faint += 1
            else:
                return DRAFT
    # A suggestion is its cursor cell and faint text. A reversed character
    # alone is a one-letter draft with the cursor moved back onto it.
    return DRAFT if cursor and not faint else EMPTY
