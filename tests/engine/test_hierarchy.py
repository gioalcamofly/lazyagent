"""The orchestrator hierarchy's store (proposal 0015 H1): records, owners,
the moves log and their persistence; ownership defaulted from the creator;
the ``owner`` row fact and ``orchestrator_list``, only while ``[hierarchy]
enabled``."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from lazyagent.config import Config, HierarchyConfig, load_config
from lazyagent.engine.hierarchy import (
    MAIN,
    Hierarchy,
    HierarchyError,
    LimitError,
    hierarchy_path,
)
from lazyagent.engine.methods import EngineMethods
from lazyagent.engine.registry import ORCHESTRATOR_KEY
from lazyagent.models import AgentState, AgentStatus

from tests.engine.fakes import make_engine, worktree

REPO = "/tmp/repo"
FEAT = "/tmp/repo-feat"
LEAD = "/tmp/repo-lead"


def _tree(path=None, **limits) -> Hierarchy:
    """main → billing (real, parts api and ui) and bugs (pseudo)."""
    store = Hierarchy(clock=lambda: 1000.0, **limits)
    store.attach(path)
    store.create("billing", level="project", title="Billing rework", kind="project",
                 epic="BILL-1", base_branch="billing-rework")
    store.create("billing.api", level="part", parent="orch:billing", title="API")
    store.create("billing.ui", level="part", parent="billing", title="UI")
    store.create("bugs", level="project", title="Bugs")
    return store


def _engine(enabled=True):
    engine = make_engine(
        [worktree(REPO, "main"), worktree(FEAT, "feat", is_main=False),
         worktree(LEAD, "lead", is_main=False)],
        config=Config(hierarchy=HierarchyConfig(enabled=enabled)),
    )
    engine.status.clock = lambda: 1000.0
    return engine


# --- The store ---


def test_the_store_round_trips_across_a_restart(tmp_path):
    path = hierarchy_path("/srv/repo")
    assert str(path).startswith(str(tmp_path))  # the test's state dir
    store = _tree(path)
    store.default_owner("repo:feat", "orch:billing.api", "orchestrator")
    store.move(MAIN, "repo:feat", "bugs", note="belongs to bugs")

    again = Hierarchy()
    again.attach(path)
    assert set(again.records) == {MAIN, "billing", "billing.api", "billing.ui", "bugs"}
    billing = again.get("orch:billing")
    assert (billing.level, billing.kind, billing.base_branch, billing.epic) == (
        "project", "project", "billing-rework", "BILL-1")
    assert again.get("billing.api").parent == "billing"
    assert again.owner_id("repo:feat") == "bugs"
    [move] = again.moves
    assert (move["what"], move["from"], move["to"], move["by"], move["note"]) == (
        "repo:feat", "billing.api", "bugs", MAIN, "belongs to bugs")
    data = json.loads(path.read_text())
    assert data["version"] == 1 and MAIN not in [r["id"] for r in data["orchestrators"]]


def test_projects_get_distinct_colours_and_keep_them(tmp_path):
    """Each project takes the lowest palette index no other active project
    holds (H8); parts and main have none; a retired project's frees up."""
    path = tmp_path / "h.json"
    store = _tree(path)
    colors = {r.id: r.color for r in store.records.values()}
    assert colors == {MAIN: None, "billing": 0, "billing.api": None, "billing.ui": None, "bugs": 1}
    store.update("billing", state="retired")
    store.create("onboarding", level="project", title="Onboarding")
    assert store.get("onboarding").color == 0
    again = Hierarchy()
    again.attach(path)
    assert {r.id: r.color for r in again.records.values() if r.level == "project"} == {
        "billing": 0, "bugs": 1, "onboarding": 0}


def test_projects_from_before_colours_get_one_oldest_first(tmp_path):
    path = tmp_path / "h.json"
    path.write_text(json.dumps({"version": 1, "owners": {}, "moves": [], "orchestrators": [
        {"id": "onboarding", "level": "project", "parent": MAIN, "title": "O", "created_at": 30.0},
        {"id": "billing", "level": "project", "parent": MAIN, "title": "B", "created_at": 10.0},
        {"id": "bugs", "level": "project", "parent": MAIN, "title": "Bu", "created_at": 20.0, "color": 0},
        {"id": "bugs.x", "level": "part", "parent": "bugs", "title": "X", "color": 9}]}))
    store = Hierarchy()
    store.attach(path)
    assert {r.id: r.color for r in store.records.values() if r.id != MAIN} == {
        "bugs": 0, "billing": 1, "onboarding": 2, "bugs.x": None}


def test_a_bad_file_is_left_alone_and_main_stays(tmp_path):
    path = tmp_path / "h.json"
    path.write_text("{not json")
    store = Hierarchy()
    store.attach(path)
    assert list(store.records) == [MAIN]
    assert store.owner_id("repo:x") == MAIN


def test_a_record_whose_parent_is_gone_hangs_under_main(tmp_path):
    path = tmp_path / "h.json"
    path.write_text(json.dumps({"version": 1, "owners": {}, "moves": [], "orchestrators": [
        {"id": "lost.api", "level": "part", "parent": "lost", "title": "API"}]}))
    store = Hierarchy()
    store.attach(path)
    assert store.get("lost.api").parent == MAIN
    assert store.chain("orch:lost.api") == ["lost.api", MAIN]


def test_chain_and_subtree():
    store = _tree()
    store.default_owner("repo:api-fix", "billing.api", "orchestrator")
    assert store.chain("repo:api-fix") == ["billing.api", "billing", MAIN]
    assert store.chain("repo:unknown") == [MAIN]
    assert store.chain("orch:billing.ui") == ["billing.ui", "billing", MAIN]
    assert store.subtree("billing") == ["billing", "billing.api", "billing.ui"]
    assert store.subtree(MAIN) == [MAIN, "billing", "billing.api", "billing.ui", "bugs"]
    assert store.in_subtree("billing", "repo:api-fix")
    assert not store.in_subtree("bugs", "repo:api-fix")
    assert store.in_subtree(MAIN, "repo:api-fix")
    assert store.path_of("billing.api") == ["billing", "api"]
    assert store.path_of(MAIN) == []
    assert store.items("billing.api") == ["repo:api-fix"]


def test_the_first_creator_wins_and_a_feeders_project_owns_the_rest():
    store = _tree()
    assert store.default_owner("repo:a", "orch:bugs", "orchestrator") == "bugs"
    assert store.default_owner("repo:a", MAIN, "user") == "bugs"
    # Not recorded: the feeder's project, if it is a project here.
    assert store.owner_id("repo:b", project_id="billing") == "billing"
    assert store.owner_id("repo:b", project_id="nope") == MAIN
    assert store.owner_id("repo:b", project_id="billing.api") == MAIN  # a part is no project
    # An unknown owner is main's: never no owner.
    assert store.default_owner("repo:c", "orch:ghost", "orchestrator") == MAIN


def test_a_retired_owner_hands_its_items_to_its_nearest_active_ancestor():
    store = _tree()
    store.default_owner("repo:a", "billing.api", "orchestrator")
    store.records["billing.api"].state = "retired"
    assert store.owner_id("repo:a") == "billing"
    store.records["billing"].state = "retired"
    assert store.owner_id("repo:a") == MAIN


def test_records_are_checked():
    store = _tree()
    with pytest.raises(HierarchyError, match="exists"):
        store.create("bugs", level="project", title="Bugs again")
    with pytest.raises(HierarchyError, match="never under a project"):
        store.create("nested", level="project", parent="billing", title="Nested")
    with pytest.raises(HierarchyError, match="part goes under a project"):
        store.create("deep", level="part", parent="billing.api", title="Deep")
    with pytest.raises(HierarchyError, match="lowercase"):
        store.create("Bad Id", level="project", title="Bad")
    with pytest.raises(HierarchyError, match="no orchestrator"):
        store.create("orphan", level="part", parent="ghost", title="Orphan")


# --- Limits ---


def test_at_most_max_projects_projects():
    store = Hierarchy(max_projects=3)
    for i in range(3):
        store.create(f"p{i}", level="project", title=f"P{i}")
    with pytest.raises(LimitError, match="at most 3 projects"):
        store.create("p3", level="project", title="P3")
    # A retired project frees its place.
    store.records["p0"].state = "retired"
    store.create("p3", level="project", title="P3")


def test_at_most_max_parts_per_project_parts():
    store = _tree()
    assert store.max_parts_per_project == 2 and store.max_projects == 6
    with pytest.raises(LimitError, match="has 2 parts already"):
        store.create("billing.db", level="part", parent="billing", title="DB")
    store.create("bugs.ui", level="part", parent="bugs", title="Bug UI")


def test_the_limits_come_from_the_config(tmp_path):
    (tmp_path / ".lazyagent.toml").write_text(
        "[hierarchy]\nenabled = true\nmax_projects = 3\nmax_parts_per_project = -1\n")
    config = load_config(tmp_path)
    assert (config.hierarchy.enabled, config.hierarchy.max_projects,
            config.hierarchy.max_parts_per_project) == (True, 3, 2)
    assert load_config(tmp_path / "none").hierarchy == HierarchyConfig()
    engine = make_engine([worktree(REPO, "main")], config=config)
    engine.load_config()
    assert engine.hierarchy.max_projects == 3


# --- Moves ---


def test_a_project_cannot_move_into_a_project():
    store = _tree()
    ok, why = store.can_move("user", "orch:bugs", "billing")
    assert not ok and "project cannot move into a project" in why
    assert not store.can_move(MAIN, "orch:bugs", "billing.api")[0]
    assert store.can_move(MAIN, "orch:bugs", MAIN) == (True, "project")
    assert not store.can_move("user", "orch:main", "bugs")[0]


def test_main_moves_a_worktree_between_projects():
    store = _tree()
    store.default_owner("repo:feat", "billing", "orchestrator")
    assert store.can_move(MAIN, "repo:feat", "bugs") == (True, "item")
    assert store.can_move("orch:main", "repo:feat", "billing.ui") == (True, "item")
    assert store.can_move("user", "repo:feat", "bugs") == (True, "item")
    store.move("orch:main", "repo:feat", "bugs")
    assert store.chain("repo:feat") == ["bugs", MAIN]


def test_a_project_orchestrator_cannot_move_another_projects_worktrees():
    store = _tree()
    store.default_owner("repo:bug-1", "bugs", "orchestrator")
    store.default_owner("repo:api", "billing.api", "orchestrator")
    ok, why = store.can_move("billing", "repo:bug-1", "billing")
    assert not ok and "not in 'billing'" in why
    with pytest.raises(HierarchyError):
        store.move("billing", "repo:bug-1", "billing")
    assert store.owner_id("repo:bug-1") == "bugs"
    # Its own (its parts' included) only within its subtree.
    assert store.can_move("billing", "repo:api", "billing.ui") == (True, "item")
    assert not store.can_move("billing", "repo:api", "bugs")[0]
    # It moves no orchestrators.
    assert not store.can_move("billing", "orch:billing.api", "bugs")[0]


def test_a_part_moves_nothing_but_onto_itself():
    store = _tree()
    store.default_owner("repo:api", "billing.api", "orchestrator")
    assert store.can_move("billing.api", "repo:api", "billing.api") == (True, "item")
    assert not store.can_move("billing.api", "repo:api", "billing")[0]


def test_a_part_moves_to_another_project_within_its_part_limit():
    store = _tree()
    assert store.can_move("user", "orch:billing.api", "bugs") == (True, "part")
    assert not store.can_move("user", "orch:billing.api", MAIN)[0]
    store.create("bugs.a", level="part", parent="bugs", title="A")
    store.create("bugs.b", level="part", parent="bugs", title="B")
    ok, why = store.can_move("user", "orch:billing.api", "bugs")
    assert not ok and "has 2 parts already" in why
    # Within its own project it is not a new part.
    assert store.can_move("user", "orch:billing.api", "billing")[0]


def test_nothing_moves_to_a_retired_orchestrator():
    store = _tree()
    store.records["bugs"].state = "retired"
    assert not store.can_move("user", "repo:x", "bugs")[0]


# --- The engine: ownership defaults ---


@pytest.mark.asyncio
async def test_a_worktree_created_by_the_orchestrator_is_its():
    engine = _engine()
    engine._tokens["tok-orch"] = (ORCHESTRATOR_KEY, "")
    engine.create_worktree = AsyncMock(return_value=SimpleNamespace(
        job_id=None, path="/tmp/repo-new", branch="new"))
    await EngineMethods(engine).create_worktree({"branch": "new", "caller": "tok-orch"})
    assert engine.hierarchy.owners["repo:new"]["owner"] == MAIN
    assert engine.hierarchy.owners["repo:new"]["by"] == "orchestrator"


@pytest.mark.asyncio
async def test_what_an_agent_spawns_belongs_to_its_own_items_owner():
    engine = _engine()
    engine.hierarchy.create("billing", level="project", title="Billing")
    engine.hierarchy.default_owner("repo:lead", "billing", "orchestrator")
    engine._tokens["tok-lead"] = (LEAD, "a1")
    engine.spawn_agent = AsyncMock(return_value=SimpleNamespace(agent_id="a2", worktree_path=FEAT))
    await EngineMethods(engine).spawn_agent({"worktree_path": FEAT, "caller": "tok-lead"})
    assert engine.hierarchy.owner_id("repo:feat") == "billing"
    assert engine.hierarchy.owners["repo:feat"]["by"] == "agent:a1"
    # A worktree it creates too.
    engine.create_worktree = AsyncMock(return_value=SimpleNamespace(
        job_id=None, path="/tmp/repo-more", branch="more"))
    await EngineMethods(engine).create_worktree({"branch": "more", "caller": "tok-lead"})
    assert engine.hierarchy.owner_id("repo:more") == "billing"


@pytest.mark.asyncio
async def test_what_the_user_creates_is_mains():
    engine = _engine()
    engine.hierarchy.create("billing", level="project", title="Billing")
    engine.spawn_agent = AsyncMock(return_value=SimpleNamespace(agent_id="a1", worktree_path=FEAT))
    await EngineMethods(engine).spawn_agent({"worktree_path": FEAT})
    assert engine.hierarchy.owners["repo:feat"]["owner"] == MAIN
    assert engine.hierarchy.owners["repo:feat"]["by"] == "user"
    # A later spawn by someone else does not change it: the first one wins.
    engine._tokens["tok-orch"] = (ORCHESTRATOR_KEY, "")
    await EngineMethods(engine).spawn_agent({"worktree_path": FEAT, "caller": "tok-orch"})
    assert engine.hierarchy.owners["repo:feat"]["by"] == "user"


@pytest.mark.asyncio
async def test_off_nothing_is_recorded_or_written(tmp_path):
    engine = _engine(enabled=False)
    engine.hierarchy.attach(tmp_path / "h.json")
    engine.spawn_agent = AsyncMock(return_value=SimpleNamespace(agent_id="a1", worktree_path=FEAT))
    await EngineMethods(engine).spawn_agent({"worktree_path": FEAT})
    assert engine.hierarchy.owners == {}
    assert not (tmp_path / "h.json").exists()
    rows = engine.status.list()["rows"]
    assert rows and all("owner" not in r for r in rows)
    assert await EngineMethods(engine).orchestrator_list({}) == {"enabled": False, "root": None}


# --- The engine: rows and orchestrator_list ---


@pytest.mark.asyncio
async def test_orchestrator_list_counts_as_yours_only_inbox_rows(monkeypatch):
    """A parked row keeps the ball it would have, and is not the user's."""
    engine = _engine()
    rows = engine.status.fresh()
    rows["repo:feat"].update(zone="parked", ball="you")
    rows["repo:lead"].update(zone="inbox", ball="you")
    monkeypatch.setattr(engine.status, "fresh", lambda: rows)

    counts = (await EngineMethods(engine).orchestrator_list({}))["root"]["counts"]

    assert (counts["balls"]["you"], counts["worktrees"]) == (1, len(rows))


def test_status_list_rows_carry_owner():
    engine = _engine()
    store = engine.hierarchy
    store.create("billing", level="project", title="Billing rework", kind="project")
    store.create("billing.api", level="part", parent="billing", title="API")
    store.default_owner("repo:feat", "billing.api", "orchestrator")
    rows = {r["key"]: r for r in engine.status.list()["rows"]}
    assert rows["repo:feat"]["owner"] == {
        "id": "billing.api", "level": "part", "title": "API", "path": ["billing", "api"]}
    assert rows["repo:lead"]["owner"] == {"id": MAIN, "level": "main", "title": "Main", "path": []}
    assert all("owner" in r for r in rows.values())


@pytest.mark.asyncio
async def test_orchestrator_list_counts_per_node():
    engine = _engine()
    store = engine.hierarchy
    store.create("billing", level="project", title="Billing")
    store.create("billing.api", level="part", parent="billing", title="API")
    store.default_owner("repo:feat", "billing.api", "orchestrator")
    store.default_owner("repo:lead", "billing", "orchestrator")
    engine.registry.states = {FEAT: {"a1": AgentState(status=AgentStatus.RUNNING, agent_id="a1")}}
    engine.status.mark_dirty()

    result = await EngineMethods(engine).orchestrator_list({})

    assert result["enabled"] is True
    assert result["limits"] == {
        "max_projects": 6, "max_parts_per_project": 2,
        "shares": {"max_concurrent_agents": 6, "max_spawns_per_day": 15}}
    root = result["root"]
    assert (root["id"], root["ref"], root["parent"]) == (MAIN, "orch:main", None)
    [billing] = root["children"]
    [api] = billing["children"]
    assert (api["counts"]["worktrees"], api["counts"]["running_agents"], api["counts"]["ball"]) == (
        1, 1, "agent")
    assert billing["counts"]["worktrees"] == 1
    assert billing["total"]["worktrees"] == 2 and billing["total"]["running_agents"] == 1
    assert root["total"]["worktrees"] == root["counts"]["worktrees"] + 2
    assert api["path"] == ["billing", "api"]
    assert root["total"]["red"] == 0


def test_ownership_survives_an_engine_restart(tmp_path):
    path = tmp_path / "h.json"
    engine = _engine()
    engine.hierarchy.attach(path)
    engine.hierarchy.create("bugs", level="project", title="Bugs")
    engine.hierarchy.default_owner("repo:feat", "bugs", "orchestrator")

    again = _engine()
    again.hierarchy.attach(path)
    rows = {r["key"]: r for r in again.status.list()["rows"]}
    assert rows["repo:feat"]["owner"]["id"] == "bugs"
