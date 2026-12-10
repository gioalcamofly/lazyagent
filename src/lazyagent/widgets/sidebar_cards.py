"""The sidebar's orchestrator cards (proposal 0015, phase H6).

With ``[hierarchy] enabled`` and at least one project, the sidebar groups
its rows under one bordered container per orchestrator, as the desktop's
card sidebar does: main's card (its orchestrator row and the worktrees it
owns), then one card per project (its header, its own worktrees, then each
part's header and worktrees inside it). The border carries the level glyph
(◆ main, ■ project, ▪ part) and the project's colour; a part shares its
project's. No drag and no dialogs: the keyboard moves through the rows as
before, and a project's or part's header shows nothing in the center panel
(the TUI shows only main's terminal).

The rows stay the ListView's own children (a card is their borders, not a
container), so j/k, the highlight and every lookup by row type keep working.
"""

from __future__ import annotations

import colorsys
from dataclasses import dataclass, field
from typing import Any

from textual.widgets import ListItem, Static

from lazyagent.models import AgentState, WorktreeInfo, dominant_state

MAIN = "main"
SESSION_PREFIX = "__orch__:"
GLYPHS = {"main": "◆", "project": "■", "part": "▪"}
MAIN_COLOR = "#d7a54a"


# The projects' palette (the record's ``color`` indexes it), as the
# desktop's: hues far apart, readable on a dark or a light terminal.
PALETTE = ("#4f9de0", "#d9603b", "#3fae6a", "#a66bd6",
           "#d0a030", "#2fb1b1", "#d4579b", "#8a9a3a")


def project_color(orch_id: str, color: int | None = None) -> str:
    """The project's palette colour; without one, a stable hue from its id
    (FNV-1a, as the desktop's ``Theme::project_color``)."""
    if isinstance(color, int) and 0 <= color < len(PALETTE):
        return PALETTE[color]
    h = 0x811C9DC5
    for b in orch_id.encode():
        h = ((h ^ b) * 0x01000193) & 0xFFFFFFFF
    r, g, b = colorsys.hsv_to_rgb((h % 360) / 360.0, 0.55, 0.85)
    return f"#{round(r * 255):02x}{round(g * 255):02x}{round(b * 255):02x}"


@dataclass
class Card:
    """One orchestrator's card: main, or a project with its parts."""

    id: str
    level: str
    title: str
    color: str
    subtitle: str = ""
    worktrees: list[WorktreeInfo] = field(default_factory=list)
    parts: list[Card] = field(default_factory=list)

    @property
    def glyph(self) -> str:
        return GLYPHS.get(self.level, "■")


def build_cards(data: dict[str, Any] | None, worktrees: list[WorktreeInfo]) -> list[Card] | None:
    """The cards for ``data`` (a backend's ``hierarchy_cards``), with each
    worktree in its owner's card, in ``worktrees``' order; None: the flat
    sidebar."""
    if not data:
        return None
    records = {o["id"]: o for o in data.get("orchestrators") or () if o.get("id")}
    if not any(o.get("level") == "project" for o in records.values()):
        return None
    owners = data.get("owners") or {}
    main = Card(id=MAIN, level="main", title="main", color=MAIN_COLOR)
    cards: dict[str, Card] = {MAIN: main}
    projects: list[Card] = []
    for o in records.values():
        if o.get("level") != "project":
            continue
        if o.get("kind") == "project" and o.get("base_branch"):
            sub = f"base {o['base_branch']}"
        else:
            sub = "pseudo"
        card = Card(id=o["id"], level="project", title=o.get("title") or o["id"],
                    color=project_color(o["id"], o.get("color")), subtitle=sub)
        cards[card.id] = card
        projects.append(card)
    for o in records.values():
        parent = cards.get(o.get("parent") or "")
        if o.get("level") != "part" or parent is None or parent.level != "project":
            continue
        part = Card(id=o["id"], level="part", title=o.get("title") or o["id"],
                    color=parent.color,
                    subtitle="subagent" if o.get("mode") == "subagent" else "")
        cards[part.id] = part
        parent.parts.append(part)
    for wt in worktrees:
        owner = cards.get(owners.get(wt.path) or MAIN, main)
        owner.worktrees.append(wt)
    return [main, *projects]


class OrchestratorCardItem(ListItem):
    """A project's or a part's header row in its card."""

    DEFAULT_CSS = """
    OrchestratorCardItem {
        height: 2;
        padding: 0 1;
        color: $text;
        background: $primary-background-darken-1;
    }
    OrchestratorCardItem.-part {
        background: transparent;
    }
    OrchestratorCardItem.-highlight {
        background: $boost;
    }
    """

    def __init__(self, card: Card, agent_states: dict[str, AgentState] | None = None) -> None:
        super().__init__()
        self.card = card
        self._state = dominant_state((agent_states or {}).values())
        if card.level == "part":
            self.add_class("-part")

    @property
    def orch_id(self) -> str:
        return self.card.id

    @property
    def session_key(self) -> str:
        return SESSION_PREFIX + self.card.id

    def compose(self):
        yield Static(self._build_label(), markup=True, id="card-label")

    def _build_label(self) -> str:
        from lazyagent.widgets.worktree_list import format_agent_status

        card = self.card
        status = format_agent_status(self._state) if self._state is not None else (
            "[dim]no session[/dim]" if card.subtitle == "subagent" else "[dim]---[/dim]")
        if card.level == "part":
            what = "part" + (" · subagent" if card.subtitle == "subagent" else "")
        else:
            what = card.subtitle or "project"
        return (f"[{card.color}]{card.glyph}[/] [bold]{card.title}[/bold]\n"
                f"[dim]{what}[/dim] · {status}")

    def update_agent_states(self, states: dict[str, AgentState]) -> None:
        self._state = dominant_state(states.values())
        try:
            self.query_one("#card-label", Static).update(self._build_label())
        except Exception:
            pass


def frame(rows: list[tuple[ListItem, int]], card: Card) -> None:
    """Draw ``card``'s border around its ``rows`` (each with its height
    without the border): the top border, with the glyph and the title, on
    the first row; the sides on every row; the bottom on the last."""
    last = len(rows) - 1
    for i, (item, height) in enumerate(rows):
        styles = item.styles
        styles.border_left = ("round", card.color)
        styles.border_right = ("round", card.color)
        if i == 0:
            styles.border_top = ("round", card.color)
            item.border_title = f"{card.glyph} {card.title if card.level == 'main' else card.id}"
            styles.border_title_color = card.color
        if i == last:
            styles.border_bottom = ("round", card.color)
        styles.height = height + (i == 0) + (i == last)
