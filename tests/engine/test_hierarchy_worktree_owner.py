"""An owner follows its worktree when the branch changes (proposal 0015,
engine/worktree_owners.py)."""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from lazyagent.config import Config, HierarchyConfig
from lazyagent.engine import hierarchy as hierarchy_mod
from lazyagent.engine.engine import Engine
from lazyagent.engine.hierarchy import FORGET_AFTER, MAIN
from lazyagent.engine.methods import EngineMethods
from lazyagent.engine.registry import ORCHESTRATOR_KEY
from lazyagent.models import AgentState, AgentStatus
from tests.engine.fakes import World, make_engine, no_pty, worktree

REPO = "/tmp/repo"
WORK = "/tmp/repo-billing-rework"  # billing's worker worktree
FEAT = "/tmp/repo-feat"            # bugs'
MINE = "/tmp/repo-mine"            # nobody's: main's


def _engine(store=None, *, enabled=True, world=None, tree=True) -> Engine:
    world = world or World([
        worktree(REPO, "main"), worktree(WORK, "billing-rework", is_main=False),
        worktree(FEAT, "feat", is_main=False), worktree(MINE, "mine", is_main=False)])
    engine = make_engine(world=world, config=Config(hierarchy=HierarchyConfig(enabled=enabled)))
    engine.worktree_service.worktrees = []
    engine.sweep_git_status = lambda: None  # no event loop in most tests
    engine.status.clock = engine.hierarchy.clock = lambda: 1000.0
    if store is not None:
        engine.hierarchy.attach(store)
    if tree:
        h = engine.hierarchy
        h.create("billing", level="project", title="Billing", kind="project",
                 base_branch="billing-rework")
        h.create("bugs", level="project", title="Bugs")
        h.own("repo:billing-rework", "billing", "user")
        h.update("billing", worker_path=WORK)
        h.default_owner("repo:feat", "bugs", "orch:bugs")
    engine.refresh_worktrees()
    return engine


def _put(engine: Engine, path: str, branch: str | None, head: str = "abc123") -> None:
    engine.world.worktrees = [replace(w, branch=branch, head=head) if w.path == path else w
                              for w in engine.world.worktrees]


def _switch(engine: Engine, path: str, branch: str | None, head: str = "abc123") -> None:
    _put(engine, path, branch, head)
    engine.refresh_worktrees()


def _owner(engine: Engine, key: str) -> str:
    """The key's owner, the same for the rows and the scope checks."""
    row = {r["key"]: r for r in engine.status.list()["rows"]}.get(key)
    owner = hierarchy_mod.owner_of(engine, key)
    if row is not None:
        assert row["owner"]["id"] == owner
    return owner


def _spawns(engine: Engine, path: str) -> None:
    engine.spawn_agent = AsyncMock(
        return_value=SimpleNamespace(agent_id="a9", worktree_path=path, model=None))


# --- The worker worktree ---


@pytest.mark.asyncio
async def test_a_projects_worker_keeps_its_owner_on_a_new_branch(monkeypatch):
    """The bug: the item went to main and the project had 0 worktrees."""
    no_pty(monkeypatch)
    engine = make_engine([worktree(REPO, "main")],
                         config=Config(hierarchy=HierarchyConfig(enabled=True)))
    methods = EngineMethods(engine)
    await methods.orchestrator_create({
        "title": "Billing", "id": "billing", "kind": "project", "base_branch": "billing-rework"})
    _switch(engine, WORK, "billing-rework--typo")
    assert _owner(engine, "repo:billing-rework--typo") == "billing"
    [billing] = (await methods.orchestrator_list({}))["root"]["children"]
    assert billing["counts"]["worktrees"] == 1
    assert hierarchy_mod.sidebar_cards(engine)["owners"][WORK] == "billing"


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", [None, "tok-orch"])
async def test_a_spawn_after_the_switch_does_not_take_it(caller):
    engine = _engine()
    engine._tokens["tok-orch"] = (ORCHESTRATOR_KEY, "")
    for path, branch, owner in ((WORK, "next", "billing"), (FEAT, "feat-2", "bugs")):
        _switch(engine, path, branch)
        _spawns(engine, path)
        await EngineMethods(engine).spawn_agent(
            {"worktree_path": path, **({"caller": caller} if caller else {})})
        assert _owner(engine, f"repo:{branch}") == owner


def test_a_part_with_a_worker_worktree_keeps_it_too():
    engine = _engine()
    engine.hierarchy.create("billing.api", level="part", parent="billing", title="API")
    engine.hierarchy.update("billing.api", worker_path=MINE)
    _switch(engine, MINE, "api-2")
    assert _owner(engine, "repo:api-2") == "billing.api"


def test_scope_and_shares_see_the_rows_owner():
    engine = _engine()
    engine.registry.states = {WORK: {"a1": AgentState(status=AgentStatus.RUNNING, agent_id="a1")}}
    engine.agent_ids = lambda path: ["a1"] if path == WORK else []
    for branch, key in (("next", "repo:next"), (None, "repo:@abc123")):
        _switch(engine, WORK, branch)
        assert _owner(engine, key) == "billing"
        assert hierarchy_mod.in_scope(engine, "billing", key)
        assert not hierarchy_mod.in_scope(engine, "bugs", key)
        assert hierarchy_mod.project_agents(engine, "billing") == 1
        assert hierarchy_mod.prospective_owner(engine, key, "user", None) == "billing"


# --- Any other worktree ---


def test_a_new_branch_inherits_the_previous_ones_owner():
    engine = _engine()
    _switch(engine, FEAT, "feat-2")
    assert _owner(engine, "repo:feat-2") == "bugs"
    _switch(engine, FEAT, "feat-3")
    assert _owner(engine, "repo:feat-3") == "bugs"
    # Main's worktree stays main's, and a creator may still take the branch.
    _switch(engine, MINE, "mine-2")
    assert _owner(engine, "repo:mine-2") == MAIN
    assert engine.hierarchy.default_owner("repo:mine-2", "bugs", "orch:bugs") == "bugs"


def test_an_old_branch_keeps_its_own_owner():
    engine = _engine()
    h = engine.hierarchy
    # feat was forgotten 30 days after its creation, not after it was left.
    h.clock = lambda: 1000.0 + FORGET_AFTER + 1
    _switch(engine, FEAT, "feat-2")
    h.move("user", "repo:feat-2", "billing")
    engine.status.list()
    _switch(engine, FEAT, "feat")
    assert _owner(engine, "repo:feat") == "bugs"
    # Also main's, which had no record: mine → (billing's) mine-2 → mine.
    _switch(engine, MINE, "mine-2")
    h.move("user", "repo:mine-2", "billing")
    _switch(engine, MINE, "mine")
    assert _owner(engine, "repo:mine") == MAIN


def test_two_worktrees_that_swap_branches():
    engine = _engine()
    _put(engine, FEAT, "mine")
    _switch(engine, MINE, "feat")
    assert (_owner(engine, "repo:mine"), _owner(engine, "repo:feat")) == (MAIN, "bugs")


# --- What beats it ---


@pytest.mark.parametrize("path", [WORK, FEAT])
def test_a_move_wins_before_and_after_the_switch(path):
    engine = _engine()
    h = engine.hierarchy
    h.move("user", "repo:later", MAIN)  # before the switch
    _switch(engine, path, "later")
    assert _owner(engine, "repo:later") == MAIN
    _switch(engine, path, "other")
    h.move("user", "repo:other", MAIN)  # after it
    engine.refresh_worktrees()
    assert _owner(engine, "repo:other") == MAIN


@pytest.mark.parametrize("path", [WORK, FEAT])
def test_a_real_creator_wins(path):
    engine = _engine()
    engine.hierarchy.create("docs", level="project", title="Docs")
    engine.hierarchy.default_owner("repo:guide", "docs", "orch:docs")
    engine.hierarchy.default_owner("repo:users", MAIN, "user")
    for branch, owner in (("guide", "docs"), ("users", MAIN)):
        _switch(engine, path, branch)
        assert _owner(engine, f"repo:{branch}") == owner


def test_a_feeders_project_wins_and_is_not_inherited():
    engine = _engine()
    engine.hierarchy.create("docs", level="project", title="Docs")
    for path, owner in ((WORK, "billing"), (FEAT, "bugs"), (MINE, MAIN)):
        name = path.rsplit("-", 1)[-1]
        engine.work_items.upsert(
            {"source": "tasks", "url": f"https://example.com/{name}", "title": "Guide",
             "branch": f"guide-{name}", "project": {"id": "docs", "title": "Docs"}}, 1000.0)
        _switch(engine, path, f"guide-{name}")
        assert _owner(engine, f"repo:guide-{name}") == "docs"
        # The project is the task's: the next branch goes by its worktree.
        _switch(engine, path, f"next-{name}")
        assert _owner(engine, f"repo:next-{name}") == owner


def test_a_retired_owner_is_not_inherited():
    engine = _engine()
    h = engine.hierarchy
    h.create("bugs.ui", level="part", parent="bugs", title="UI")
    h.move("user", "repo:feat", "bugs.ui")
    h.update("bugs.ui", state="retired")
    _switch(engine, FEAT, "feat-2")
    assert _owner(engine, "repo:feat-2") == "bugs"
    h.update("billing", state="retired")
    _switch(engine, WORK, "next")
    assert _owner(engine, "repo:next") == MAIN
    assert "repo:next" not in h.owners


@pytest.mark.asyncio
@pytest.mark.parametrize("dest", [MAIN, "bugs"])
@pytest.mark.parametrize("detached", [False, True])
async def test_a_retired_projects_worktree_never_goes_back_to_it(tmp_path, dest, detached):
    """orchestrator_retire, then switches in its worker worktree, with the
    engine up and down: every branch is the new owner's."""
    store = tmp_path / "h.json"
    engine = _engine(store)
    _switch(engine, WORK, "next")  # billing-rework is left behind, billing's
    if detached:
        _switch(engine, WORK, None)
    assert _owner(engine, engine.status.key_of(WORK)) == "billing"
    out = await EngineMethods(engine).orchestrator_retire({"id": "billing", "items_to": dest})
    assert out["outcome"] == "retired"
    assert _owner(engine, engine.status.key_of(WORK)) == dest

    def switches(engine, new):
        for branch in ("next", new, None, "billing-rework", f"{new}-2"):
            _switch(engine, WORK, branch)
            assert _owner(engine, engine.status.key_of(WORK)) == dest, branch

    switches(engine, "later")
    _put(engine, WORK, "while-down")
    again = _engine(store, world=engine.world, tree=False)
    assert not again.hierarchy.get("billing").active
    assert _owner(again, "repo:while-down") == dest
    switches(again, "after")
    assert "billing" not in {o["owner"] for o in again.hierarchy.owners.values()}


# --- Detached, the default branch, the main checkout, a reused path ---


@pytest.mark.asyncio
async def test_a_rebase_keeps_the_owner_and_records_nothing():
    engine = _engine()
    for path, branch, owner in ((WORK, "billing-rework", "billing"), (FEAT, "feat", "bugs")):
        owners = json.dumps(engine.hierarchy.owners)
        _switch(engine, path, None, head="def4567890")
        key = engine.status.key_of(path)
        assert key.startswith("repo:@") and _owner(engine, key) == owner
        _spawns(engine, path)
        await EngineMethods(engine).spawn_agent({"worktree_path": path})
        assert _owner(engine, key) == owner
        _switch(engine, path, branch)
        assert _owner(engine, f"repo:{branch}") == owner
        assert json.dumps(engine.hierarchy.owners) == owners
    # A branch cut from a detached HEAD follows the one before it.
    _switch(engine, FEAT, None)
    _switch(engine, FEAT, "feat-2")
    assert _owner(engine, "repo:feat-2") == "bugs"


def test_two_worktrees_detached_at_one_commit_have_no_ones_owner():
    engine = _engine()
    _put(engine, WORK, None)
    _switch(engine, FEAT, None)
    assert hierarchy_mod.owner_of(engine, "repo:@abc123") == MAIN


def test_the_default_branch_and_the_main_checkout_inherit_nothing():
    engine = _engine()
    h = engine.hierarchy
    # The main checkout, even from a branch a project owns.
    h.move("user", "repo:hotfix", "bugs")
    _switch(engine, REPO, "hotfix")
    _switch(engine, REPO, "hotfix-2")
    assert _owner(engine, "repo:hotfix-2") == MAIN
    # The default branch, in any worktree; the next branch starts afresh.
    for path in (WORK, FEAT):
        _switch(engine, path, "main")
        assert _owner(engine, "repo:main") == MAIN
    _switch(engine, FEAT, "unrelated")
    assert _owner(engine, "repo:unrelated") == MAIN
    _switch(engine, WORK, "next")
    assert _owner(engine, "repo:next") == "billing"


def test_a_removed_worktrees_path_starts_afresh():
    engine = _engine()
    gone = [w for w in engine.world.worktrees if w.path in (WORK, FEAT)]
    engine.world.worktrees = [w for w in engine.world.worktrees if w not in gone]
    engine.refresh_worktrees()
    engine.world.worktrees += [replace(w, branch=f"new-{i}") for i, w in enumerate(gone)]
    engine.refresh_worktrees()
    engine.refresh_worktrees()
    assert [_owner(engine, k) for k in ("repo:new-0", "repo:new-1")] == [MAIN, MAIN]
    assert engine.hierarchy.get("billing").worker_path is None
    # The branches keep theirs.
    assert _owner(engine, "repo:billing-rework") == "billing"


# --- The store ---


def test_a_switch_while_the_engine_was_down(tmp_path):
    store = tmp_path / "h.json"
    engine = _engine(store)
    _put(engine, WORK, "next")
    _put(engine, FEAT, "feat-2")
    again = _engine(store, world=engine.world, tree=False)
    assert (_owner(again, "repo:next"), _owner(again, "repo:feat-2")) == ("billing", "bugs")


def _old(store) -> None:
    """The file as an engine from before wrote it."""
    data = json.loads(store.read_text())
    del data["worktrees"]
    store.write_text(json.dumps(data))


@pytest.mark.parametrize("spawned", [False, True])
def test_an_old_stores_misplaced_worker_item_corrects_itself(tmp_path, spawned):
    store = tmp_path / "h.json"
    engine = _engine(store)
    if spawned:  # the user's spawn after the switch recorded main
        engine.hierarchy.default_owner("repo:next", MAIN, "user")
    engine.hierarchy.default_owner("repo:feat-2", MAIN, "user")
    _old(store)
    _put(engine, WORK, "next")
    _put(engine, FEAT, "feat-2")
    again = _engine(store, world=engine.world, tree=False)
    assert _owner(again, "repo:next") == "billing"
    # Which branch another worktree was on is not known: it stays.
    assert _owner(again, "repo:feat-2") == MAIN


def test_an_old_stores_move_to_main_stays(tmp_path):
    store = tmp_path / "h.json"
    engine = _engine(store)
    engine.hierarchy.move("user", "repo:next", MAIN)
    _old(store)
    _put(engine, WORK, "next")
    assert _owner(_engine(store, world=engine.world, tree=False), "repo:next") == MAIN


def test_the_store_is_written_only_on_a_change(tmp_path, monkeypatch):
    engine = _engine(tmp_path / "h.json")
    writes = []
    real = hierarchy_mod._atomic_write
    monkeypatch.setattr(hierarchy_mod, "_atomic_write",
                        lambda path, data: (writes.append(path), real(path, data)))
    for _ in range(3):
        engine.refresh_worktrees()
        engine.status.flush()
    assert writes == []
    _switch(engine, FEAT, "feat-2")
    engine.refresh_worktrees()
    engine.status.flush()
    assert len(writes) == 1


def test_off_nothing_changes(tmp_path):
    engine = _engine(tmp_path / "h.json", enabled=False, tree=False)
    _switch(engine, WORK, "next")
    _switch(engine, WORK, None)
    assert (engine.hierarchy.owners, engine.hierarchy.worktrees) == ({}, {})
    assert not (tmp_path / "h.json").exists()


# --- Real git ---


@pytest.mark.asyncio
async def test_real_worktrees(tmp_path):
    root = tmp_path / "repo"
    env = {**os.environ, "GIT_CONFIG_GLOBAL": str(tmp_path / "gitconfig"),
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "a", "GIT_AUTHOR_EMAIL": "a@x",
           "GIT_COMMITTER_NAME": "a", "GIT_COMMITTER_EMAIL": "a@x"}

    def git(cwd, *args, check=True):
        return subprocess.run(["git", *args], cwd=cwd, env=env, check=check, capture_output=True)

    def commit(cwd, text):
        (cwd / "f.txt").write_text(text)
        git(cwd, "add", "f.txt")
        git(cwd, "commit", "-q", "-m", text)

    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    commit(root, "base")
    work, feat = tmp_path / "work", tmp_path / "feat"
    git(root, "worktree", "add", "-q", "-b", "billing-rework", str(work))
    git(root, "worktree", "add", "-q", "-b", "feat", str(feat))

    engine = Engine(str(root), persist_ids=False,
                    config_loader=lambda _: Config(hierarchy=HierarchyConfig(enabled=True)))
    engine.config = Config(hierarchy=HierarchyConfig(enabled=True))
    h = engine.hierarchy
    h.create("billing", level="project", title="Billing")
    h.create("bugs", level="project", title="Bugs")
    h.own("repo:billing-rework", "billing", "user")
    h.update("billing", worker_path=str(work))
    h.default_owner("repo:feat", "bugs", "orch:bugs")
    assert engine.refresh_worktrees()

    git(work, "switch", "-q", "-c", "typo")
    git(feat, "switch", "-q", "-c", "feat-2")
    engine.refresh_worktrees()
    assert (_owner(engine, "repo:typo"), _owner(engine, "repo:feat-2")) == ("billing", "bugs")

    # A rebase that stops on a conflict: detached, still the project's.
    commit(root, "theirs")
    commit(work, "ours")
    assert git(work, "rebase", "main", check=False).returncode != 0
    engine.refresh_worktrees()
    assert engine.worktree(str(work)).branch is None
    key = engine.status.key_of(str(work))
    assert _owner(engine, key) == "billing" and key not in h.owners
    git(work, "rebase", "--abort")
    engine.refresh_worktrees()
    assert _owner(engine, "repo:typo") == "billing"

    # Removed and made again at the same path between two listings.
    for path, branch in ((feat, "other"), (work, "another")):
        git(root, "worktree", "remove", "--force", str(path))
        git(root, "worktree", "add", "-q", "-b", branch, str(path))
    engine.refresh_worktrees()
    assert (_owner(engine, "repo:other"), _owner(engine, "repo:another")) == (MAIN, MAIN)
    await engine.stop()
