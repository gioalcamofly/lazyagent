"""The TUI's orchestrator cards (proposal 0015, phase H6): with the
hierarchy on and a project, the sidebar groups its rows under one bordered
card per orchestrator (main, each project with its parts inside), the level
glyph and the project's colour on the border; off, the flat list of before.

The snapshot is the sidebar's text as rendered (tests/snapshots/); set
``UPDATE_SNAPSHOTS=1`` to rewrite it after an intended change."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from lazyagent.config import Config, HierarchyConfig
from lazyagent.models import WorktreeInfo
from lazyagent.widgets.sidebar_cards import (
    MAIN_COLOR,
    PALETTE,
    OrchestratorCardItem,
    build_cards,
    project_color,
)
from lazyagent.widgets.worktree_list import OrchestratorListItem, WorktreeList, WorktreeListItem
from tests import test_orchestrator_panel as panel_tests
from tests.tui_backends import settle, tui_app

SNAPSHOT = Path(__file__).parent / "snapshots" / "tui_sidebar_cards.txt"


def _wt(path: str, branch: str, is_main: bool = False) -> WorktreeInfo:
    return WorktreeInfo(path=path, head="a" * 40, branch=branch, is_main=is_main, is_bare=False)


WORKTREES = [
    _wt("/repo", "main", is_main=True),
    _wt("/repo-fix-login", "fix-login"),
    _wt("/repo-billing-rework", "billing-rework"),
    _wt("/repo-api-invoices", "api-invoices"),
    _wt("/repo-csv-export", "csv-export"),
]


def _patch(monkeypatch, hierarchy: bool) -> None:
    panel_tests._patch_app(monkeypatch)
    monkeypatch.setattr(panel_tests, "WORKTREES", WORKTREES)
    config = Config(hierarchy=HierarchyConfig(enabled=hierarchy))
    monkeypatch.setattr("lazyagent.engine.engine.load_config", lambda repo_root: config)


def _tree(engine) -> None:
    """main owns fix-login; billing (real) its integration worktree; its
    part billing.api api-invoices; bugs (pseudo) csv-export."""
    store = engine.hierarchy
    store.create("billing", level="project", title="Billing rework", kind="project",
                 base_branch="billing-rework")
    store.create("billing.api", level="part", parent="billing", title="Invoices API")
    store.create("bugs", level="project", title="Bugs")
    for branch, owner in (("fix-login", "main"), ("billing-rework", "billing"),
                          ("api-invoices", "billing.api"), ("csv-export", "bugs")):
        store.default_owner(f"repo:{branch}", owner, "user")
    engine.status.mark_dirty()


def _sidebar_text(app) -> str:
    wt_list = app.query_one(WorktreeList)
    region = wt_list.region
    strips = app.screen._compositor.render_strips()
    lines = [strip.text[region.x:region.right].rstrip() for strip in strips[region.y:region.bottom]]
    while lines and not lines[-1].strip("│ "):
        lines.pop()
    return "\n".join(lines) + "\n"


async def _cards_shown(pilot) -> None:
    app = pilot.app
    for _ in range(40):
        await settle(pilot)
        wt_list = app.query_one(WorktreeList)
        await wt_list.wait_rebuilt()
        if any(isinstance(c, OrchestratorCardItem) for c in wt_list.children):
            await pilot.pause()
            return
    raise AssertionError("the cards never showed")


def test_build_cards_groups_worktrees_by_owner():
    data = {
        "orchestrators": [
            {"id": "main", "level": "main", "parent": None, "title": "Main"},
            {"id": "billing", "level": "project", "parent": "main", "title": "Billing",
             "kind": "project", "base_branch": "billing-rework"},
            {"id": "billing.api", "level": "part", "parent": "billing", "title": "API",
             "mode": "subagent"},
            {"id": "bugs", "level": "project", "parent": "main", "title": "Bugs",
             "kind": "pseudo"},
        ],
        "owners": {"/repo-api-invoices": "billing.api", "/repo-csv-export": "bugs",
                   "/repo-billing-rework": "billing"},
    }
    cards = build_cards(data, WORKTREES)
    assert [c.id for c in cards] == ["main", "billing", "bugs"]
    main, billing, bugs = cards
    assert [w.branch for w in main.worktrees] == ["main", "fix-login"]
    assert [w.branch for w in billing.worktrees] == ["billing-rework"]
    assert billing.subtitle == "base billing-rework" and bugs.subtitle == "pseudo"
    (api,) = billing.parts
    assert (api.glyph, api.color, api.subtitle) == ("▪", billing.color, "subagent")
    assert [w.branch for w in api.worktrees] == ["api-invoices"]
    assert (main.glyph, main.color, billing.glyph) == ("◆", MAIN_COLOR, "■")
    # Without a stored colour: a stable hue from the id.
    assert billing.color == project_color("billing") != project_color("bugs")
    assert project_color("billing").startswith("#") and len(project_color("billing")) == 7
    # A stored colour picks the palette's (the record's, as the desktop's).
    data["orchestrators"][1]["color"] = 3
    assert build_cards(data, WORKTREES)[1].color == PALETTE[3]
    # No project: the flat sidebar.
    data["orchestrators"][1].pop("color")
    assert build_cards({"orchestrators": data["orchestrators"][:1], "owners": {}},
                       WORKTREES) is None
    assert build_cards(None, WORKTREES) is None


@pytest.mark.asyncio
async def test_the_sidebar_shows_a_card_per_orchestrator(monkeypatch, backend_kind):
    _patch(monkeypatch, hierarchy=True)
    app = tui_app(backend_kind)
    async with app.run_test(size=(120, 60)) as pilot:
        _tree(app.backend.engine)
        app._queue_cards_refresh()
        await _cards_shown(pilot)
        wt_list = app.query_one(WorktreeList)
        rows = list(wt_list.children)
        kinds = [(type(r).__name__,
                  r.card.id if isinstance(r, OrchestratorCardItem) else
                  r.worktree.branch if isinstance(r, WorktreeListItem) else "main")
                 for r in rows]
        assert kinds == [
            ("OrchestratorListItem", "main"),
            ("WorktreeListItem", "main"),
            ("WorktreeListItem", "fix-login"),
            ("OrchestratorCardItem", "billing"),
            ("WorktreeListItem", "billing-rework"),
            ("OrchestratorCardItem", "billing.api"),
            ("WorktreeListItem", "api-invoices"),
            ("OrchestratorCardItem", "bugs"),
            ("WorktreeListItem", "csv-export"),
        ]
        # The border: the project's colour on every row of its card, its
        # part's rows included; the title on the card's first row.
        billing_rows = rows[3:7]
        # billing was created first: the palette's first colour; bugs the next.
        color = project_color("billing", 0)
        assert color == PALETTE[0] and project_color("bugs", 1) == PALETTE[1]
        for row in billing_rows:
            assert row.styles.border_left[1].hex.lower() == color
        assert rows[3].border_title == "■ billing"
        assert rows[0].border_title == "◆ main"
        assert rows[7].border_title == "■ bugs"

        text = _sidebar_text(app)
        if os.environ.get("UPDATE_SNAPSHOTS"):
            SNAPSHOT.parent.mkdir(exist_ok=True)
            SNAPSHOT.write_text(text)
        assert text == SNAPSHOT.read_text()

        # j/k walk the rows as before; a project's header selects no worktree.
        wt_list.focus()
        wt_list.index = 3
        await pilot.pause()
        assert app._get_selected_worktree() is None
        await pilot.press("j")
        await pilot.pause()
        assert app._get_selected_worktree().branch == "billing-rework"


@pytest.mark.asyncio
async def test_a_retired_projects_card_goes(monkeypatch, backend_kind):
    """Retired with no session running: hierarchy.changed alone redraws."""
    from lazyagent.engine.methods import EngineMethods

    _patch(monkeypatch, hierarchy=True)
    app = tui_app(backend_kind)
    async with app.run_test(size=(120, 60)) as pilot:
        _tree(app.backend.engine)
        app._queue_cards_refresh()
        await _cards_shown(pilot)
        wt_list = app.query_one(WorktreeList)
        await EngineMethods(app.backend.engine).orchestrator_retire({"id": "billing"})

        def shown():
            return [c.card.id for c in wt_list.children if isinstance(c, OrchestratorCardItem)]

        for _ in range(50):
            await settle(pilot)
            if shown() == ["bugs"]:
                break
        await wt_list.wait_rebuilt()
        assert shown() == ["bugs"]
        branches = [c.worktree.branch for c in wt_list.children if isinstance(c, WorktreeListItem)]
        assert sorted(branches) == sorted(w.branch for w in WORKTREES)


@pytest.mark.asyncio
async def test_off_the_sidebar_stays_flat(monkeypatch, backend_kind):
    _patch(monkeypatch, hierarchy=False)
    app = tui_app(backend_kind)
    async with app.run_test(size=(120, 60)) as pilot:
        # A store with projects, but the hierarchy is off.
        _tree(app.backend.engine)
        app._queue_cards_refresh()
        for _ in range(3):
            await settle(pilot)
        wt_list = app.query_one(WorktreeList)
        await wt_list.wait_rebuilt()
        assert app._hierarchy_cards is None
        assert not any(isinstance(c, OrchestratorCardItem) for c in wt_list.children)
        assert isinstance(wt_list.children[0], OrchestratorListItem)
        assert [c.worktree.branch for c in wt_list.children
                if isinstance(c, WorktreeListItem)] == [w.branch for w in WORKTREES]
        assert wt_list.children[0].border_title is None


@pytest.mark.asyncio
@pytest.mark.parametrize("hierarchy", [False, True])
async def test_a_tui_on_a_separate_engine_asks_for_the_tree_only_when_on(monkeypatch, hierarchy):
    """The engine's hello offers orchestrator_create only while the
    hierarchy is on: off, a worktree-list change sends no orchestrator_list."""
    _patch(monkeypatch, hierarchy=hierarchy)
    app = tui_app("remote")
    async with app.run_test(size=(120, 60)) as pilot:
        await settle(pilot)
        asked: list[str] = []
        request = app.backend.request

        async def spy(method, **params):
            asked.append(method)
            return await request(method, **params)

        monkeypatch.setattr(app.backend, "request", spy)
        _tree(app.backend.engine)
        app._queue_cards_refresh()
        for _ in range(3):
            await settle(pilot)
        assert ("orchestrator_list" in asked) is hierarchy
        assert (app._hierarchy_cards is not None) is hierarchy


def test_a_question_does_not_read_as_an_idle_agent():
    from lazyagent.models import AgentState, AgentStatus, LifecycleConfidence

    card = build_cards({"orchestrators": [{"id": "main", "level": "main"},
                                          {"id": "bugs", "level": "project", "parent": "main"}],
                        "owners": {}}, [])[1]

    def label(status: AgentStatus) -> str:
        state = AgentState(status=status, confidence=LifecycleConfidence.HIGH)
        return OrchestratorCardItem(card, {"": state})._build_label()

    idle = label(AgentStatus.WAITING)
    assert "waiting" in idle and "bold yellow" not in idle
    assert "[bold yellow]input" in label(AgentStatus.WAITING_FOR_USER)
    assert "[bold yellow]approving" in label(AgentStatus.WAITING_FOR_APPROVAL)
