"""The engine notices on its own what git did in the worktrees: no client is
connected and nothing asks for a refresh (engine/worktree_watch.py), and what
is keyed by path or branch follows (engine/worktree_items.py)."""

from __future__ import annotations

import asyncio
import os
import subprocess
import time
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock

import pytest

from lazyagent import worktree_manager
from lazyagent.config import Config, HierarchyConfig, OrchestratorConfig
from lazyagent.engine.engine import Engine
from lazyagent.engine.methods import EngineMethods
from lazyagent.engine.orchestrator import unpushed
from lazyagent.engine.registry import ORCHESTRATOR_KEY
from lazyagent.engine.session import StatusChanged
from lazyagent.models import AgentState, AgentStatus, LifecycleConfidence, PrInfo
from lazyagent.worktree_manager import GithubRepo, WorktreeManager, WorktreeManagerError
from tests.engine.fakes import add_session

pytestmark = pytest.mark.asyncio

TICK = 0.05


class Repo:
    """A real repository with a linked worktree on ``feat``."""

    def __init__(self, tmp_path) -> None:
        self.tmp = tmp_path
        self.root = tmp_path / "repo"
        self.feat = tmp_path / "repo-feat"
        self.root.mkdir()
        self.git(self.root, "init", "-q", "-b", "main")
        self.commit(self.root, "base")
        self.git(self.root, "worktree", "add", "-q", "-b", "feat", str(self.feat))

    def git(self, cwd, *args, check=True) -> str:
        env = {**os.environ, "GIT_CONFIG_GLOBAL": str(self.tmp / "gitconfig"),
               "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "a", "GIT_AUTHOR_EMAIL": "a@x",
               "GIT_COMMITTER_NAME": "a", "GIT_COMMITTER_EMAIL": "a@x", "GIT_EDITOR": "true"}
        done = subprocess.run(["git", *args], cwd=cwd, env=env, check=check,
                              capture_output=True, text=True)
        return done.stdout.strip()

    def commit(self, cwd, text, name="f.txt") -> str:
        (cwd / name).write_text(text)
        self.git(cwd, "add", name)
        self.git(cwd, "commit", "-q", "-m", text)
        return self.git(cwd, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path) -> Repo:
    return Repo(tmp_path)


class Manager(WorktreeManager):
    """Real git; GitHub answers from ``prs`` (by branch)."""

    prs: dict[str, PrInfo] = {}
    lists = 0
    fail = False

    def list(self):
        type(self).lists += 1
        if type(self).fail:
            raise WorktreeManagerError("index.lock")
        return super().list()

    @staticmethod
    def is_gh_installed() -> bool:
        return True

    def get_github_repo(self, strict=False):
        return GithubRepo("acme", "repo")

    def get_pr_infos(self, worktrees, repo, review=False):
        return {wt.path: self.prs.get(wt.branch or "") for wt in worktrees}


@asynccontextmanager
async def running(repo: Repo, *, watch: float = TICK, **config):
    manager = type("M", (Manager,), {"prs": {}, "lists": 0, "fail": False})
    engine = Engine(str(repo.root), manager_factory=manager, persist_ids=False,
                    config_loader=lambda _: Config(**config))
    engine.git = manager  # type: ignore[attr-defined]
    engine.worktree_service.watch_interval = watch
    engine.seen = []  # type: ignore[attr-defined]
    await engine.start(ipc=False)
    await engine.wait_idle()
    engine.events.subscribe(engine.seen.append)
    try:
        yield engine
    finally:
        await engine.stop()


async def until(check, timeout=5.0):
    end = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < end, "it never happened"
        await asyncio.sleep(0.01)


def _branch(engine, path) -> str | None:
    wt = engine.worktree(str(path))
    return wt.branch if wt is not None else None


def _changes(engine) -> int:
    return sum(e.event == "worktrees.changed" for e in engine.seen)


def _agent(engine, path, agent_id="a1", status="running"):
    path = str(path)
    engine.registry.states.setdefault(path, {})[agent_id] = AgentState(
        status=AgentStatus(status), agent_id=agent_id)
    session = MagicMock()
    session.worktree_path, session.agent_id, session.running = path, agent_id, True
    session.send_input = AsyncMock()
    add_session(engine, session)
    return session


def _turn_ends(engine, path, status=AgentStatus.COMPLETED, agent_id="a1") -> None:
    """What the agent's hooks report when it stops."""
    info = engine.get_agent(str(path), agent_id)
    engine._on_agent_event(info, StatusChanged(
        str(path), agent_id, status, LifecycleConfidence.HIGH, "", 0.0))


async def test_a_switch_is_noticed_with_no_client(repo):
    async with running(repo) as engine:
        repo.git(repo.feat, "switch", "-q", "-c", "next")
        head = repo.commit(repo.feat, "work")
        await until(lambda: _branch(engine, repo.feat) == "next")
        await until(lambda: engine.worktree(str(repo.feat)).head == head)
        rows = {r["key"]: r for r in engine.status.list()["rows"]}
        assert rows["repo:next"]["worktree_path"] == str(repo.feat)
        assert "repo:feat" not in rows


async def test_a_workers_finished_turn_after_a_switch_is_still_held(repo):
    async with running(repo, orchestrator=OrchestratorConfig()) as engine:
        orch = _agent(engine, ORCHESTRATOR_KEY, "", "waiting")
        _agent(engine, repo.feat)
        engine.overlay.set_spawned("repo:feat", "a1", "orchestrator", 0.0,
                                   worktree=str(repo.feat))
        repo.git(repo.feat, "switch", "-q", "-c", "next")
        await until(lambda: _branch(engine, repo.feat) == "next")
        _turn_ends(engine, repo.feat)
        await engine.wait_idle()
        engine.status.flush()
        hold = engine.status.row("repo:next")["hold"]
        assert hold is not None and hold["holder"] == "orchestrator"
        await until(lambda: orch.send_input.await_count == 1)


# --- What is noticed ---


async def test_worktrees_added_and_removed_from_outside(repo):
    async with running(repo) as engine:
        other = repo.tmp / "elsewhere"
        repo.git(repo.root, "worktree", "add", "-q", "-b", "other", str(other))
        await until(lambda: _branch(engine, other) == "other")
        repo.git(repo.root, "worktree", "remove", str(other))
        await until(lambda: engine.worktree(str(other)) is None)
        assert _branch(engine, repo.feat) == "feat"


async def test_a_detached_head_and_back(repo):
    async with running(repo) as engine:
        head = repo.git(repo.feat, "rev-parse", "HEAD")
        repo.git(repo.feat, "switch", "-q", "--detach")
        await until(lambda: _branch(engine, repo.feat) is None)
        assert engine.status.key_of(str(repo.feat)) == f"repo:@{head[:12]}"
        repo.git(repo.feat, "switch", "-q", "feat")
        await until(lambda: _branch(engine, repo.feat) == "feat")
        # The commit it was at for a while leaves no closed item behind.
        rows = engine.status.list(include_done=True)["rows"]
        assert [r["key"] for r in rows] == ["repo:feat"]


async def test_a_head_detached_for_a_moment_is_not_an_item(repo):
    async with running(repo, watch=600) as engine:
        watch = engine.worktree_service.watch
        await watch()
        repo.git(repo.feat, "switch", "-q", "--detach")
        await watch()
        assert _branch(engine, repo.feat) == "feat"
        repo.git(repo.feat, "switch", "-q", "feat")
        await watch()
        assert _branch(engine, repo.feat) == "feat" and _changes(engine) == 0
        repo.git(repo.feat, "switch", "-q", "--detach")
        await watch()
        await watch()
        assert _branch(engine, repo.feat) is None


@pytest.mark.parametrize("backend", ["--merge", "--apply"])
async def test_a_rebase_keeps_the_branch_to_its_end(repo, backend):
    repo.commit(repo.feat, "ours")
    repo.commit(repo.root, "theirs")
    async with running(repo) as engine:
        keys = set()
        engine.events.subscribe(lambda e: keys.add(engine.status.key_of(str(repo.feat))),
                                ["worktrees.changed"])
        repo.git(repo.feat, "rebase", backend, "main", check=False)
        assert repo.git(repo.feat, "branch", "--show-current") == ""  # stopped, detached
        await asyncio.sleep(TICK * 6)
        assert _branch(engine, repo.feat) == "feat"
        engine.refresh_worktrees()  # a client's refresh says the same
        assert _branch(engine, repo.feat) == "feat"
        (repo.feat / "f.txt").write_text("both")
        repo.git(repo.feat, "add", "f.txt")
        repo.git(repo.feat, "rebase", "--continue")
        head = repo.git(repo.feat, "rev-parse", "HEAD")
        _agent(engine, repo.feat)
        _turn_ends(engine, repo.feat)
        await until(lambda: engine.worktree(str(repo.feat)).head == head)
        assert keys == {"repo:feat"}


async def test_a_bisect_keeps_the_branch(repo):
    for n in range(4):
        repo.commit(repo.feat, f"c{n}")
    async with running(repo) as engine:
        repo.git(repo.feat, "bisect", "start", "HEAD", "HEAD~4")
        assert repo.git(repo.feat, "branch", "--show-current") == ""
        await asyncio.sleep(TICK * 6)
        assert _branch(engine, repo.feat) == "feat"
        repo.git(repo.feat, "switch", "-q", "-c", "found")
        await until(lambda: _branch(engine, repo.feat) == "found")


async def test_an_agent_leaving_the_main_checkout_is_not_a_switch(repo):
    async with running(repo, watch=600) as engine:
        _agent(engine, repo.root)
        engine.status.flush()
        assert engine.status.row("repo:main")["ball"] == "agent"
        engine._agents.pop(str(repo.root))
        engine.registry.states.pop(str(repo.root))
        engine.status.flush()
        assert engine.status.row("repo:main")["state"] == "worktree removed"


# --- What it costs ---


async def test_nothing_runs_and_nothing_is_emitted_while_nothing_changes(repo):
    async with running(repo) as engine:
        await until(lambda: engine.worktree_service._settled is not None)
        lists = engine.git.lists
        (repo.feat / "f.txt").write_text("an edit is not a switch")
        repo.git(repo.feat, "status")
        await asyncio.sleep(TICK * 8)
        assert engine.git.lists == lists and _changes(engine) == 0


async def test_commits_are_one_event_until_the_agents_turn_ends(repo):
    async with running(repo, watch=600) as engine:
        service = engine.worktree_service
        await service.watch()
        _agent(engine, repo.feat)
        first = repo.commit(repo.feat, "1")
        await service.watch()
        assert (engine.worktree(str(repo.feat)).head, _changes(engine)) == (first, 1)
        for n in range(2, 6):
            last = repo.commit(repo.feat, str(n))
            await service.watch()
        assert (engine.worktree(str(repo.feat)).head, _changes(engine)) == (first, 1)
        _turn_ends(engine, repo.feat)
        await engine.wait_idle()
        assert (engine.worktree(str(repo.feat)).head, _changes(engine)) == (last, 2)
        # And without a turn, once HEADS_EVERY has passed.
        last = repo.commit(repo.feat, "6")
        service._heads_after = 0.0
        await service.watch()
        assert (engine.worktree(str(repo.feat)).head, _changes(engine)) == (last, 3)


async def test_a_git_failure_keeps_the_list_and_backs_off(repo):
    async with running(repo, watch=600) as engine:
        service = engine.worktree_service
        await service.watch()
        engine.git.fail = True
        repo.git(repo.feat, "switch", "-q", "-c", "next")
        lists = engine.git.lists
        for _ in range(4):
            await service.watch()
        assert engine.git.lists == lists + 1  # not once per look
        assert _branch(engine, repo.feat) == "feat" and _changes(engine) == 0
        engine.git.fail = False
        service._retry_at = 0.0
        await service.watch()
        assert _branch(engine, repo.feat) == "next"


async def test_an_unreadable_head_keeps_the_item(repo):
    async with running(repo, watch=600) as engine:
        await engine.worktree_service.watch()
        head = repo.root / ".git" / "worktrees" / "repo-feat" / "HEAD"
        text = head.read_text()
        head.write_text("")
        await engine.worktree_service.watch()
        assert _branch(engine, repo.feat) == "feat"
        head.write_text(text)
        await engine.worktree_service.watch()
        assert _branch(engine, repo.feat) == "feat" and _changes(engine) == 0


# --- A turn's end ---


@pytest.mark.parametrize("status", [
    AgentStatus.COMPLETED, AgentStatus.WAITING_FOR_USER, AgentStatus.WAITING_FOR_APPROVAL])
async def test_the_row_is_right_as_the_turn_ends(repo, status):
    """No look in between: the status event itself finds the new branch."""
    async with running(repo, watch=600) as engine:
        _agent(engine, repo.feat)
        engine.status.flush()
        repo.git(repo.feat, "switch", "-q", "-c", "next")
        head = repo.commit(repo.feat, "work")
        keys = []
        engine.events.subscribe(lambda e: keys.append(engine.status.key_of(str(repo.feat))),
                                ["agent.status"])
        _turn_ends(engine, repo.feat, status)
        assert keys == ["repo:next"]
        assert engine.worktree(str(repo.feat)).head == head
        await engine.wait_idle()  # "finished" waits for the new branch's PR
        engine.status.flush()
        items = [i for i in engine.actionables.list()["items"]
                 if i["worktree_path"] == str(repo.feat)]
        assert {i["work_item"] for i in items} == {"repo:next"}


# --- What follows ---


def _pr(number, state="OPEN"):
    return PrInfo(number, f"PR {number}", state, [])


async def test_the_old_branchs_pr_never_shows_on_the_new_one(repo):
    async with running(repo) as engine:
        service, path = engine.worktree_service, str(repo.feat)
        engine.git.prs = {"feat": _pr(1, "MERGED")}
        await service.refresh_pr_info([path])
        assert engine.status.list(include_done=True)["rows"][0]["state"] == "merged"
        engine.git.prs = {"feat": _pr(1, "MERGED"), "next": _pr(2)}
        shown = []
        engine.events.subscribe(
            lambda e: shown.append((_branch(engine, path), service.pr_info(path),
                                    service.pr_known(path))), ["worktrees.changed"])
        repo.git(repo.feat, "switch", "-q", "-c", "next")
        # Its own PR at once, not on the poller's next round.
        await until(lambda: service.pr_info(path) == _pr(2))
        assert shown[0] == ("next", None, False)  # not "no PR": not read yet
        sent = [e.data["pr_info"] for e in engine.seen
                if e.event == "pr_info.updated" and e.data["path"] == path]
        assert [p and p["number"] for p in sent] == [1, None, 2]


async def test_an_answer_in_flight_during_the_switch_is_dropped(repo):
    async with running(repo) as engine:
        service, path = engine.worktree_service, str(repo.feat)
        fetch, asked = service._fetch_pr_infos, []

        def slow(root, targets, review=False):
            asked.append(targets[0].branch)
            if len(asked) == 1:
                time.sleep(0.4)
            return fetch(root, targets, review)

        service._fetch_pr_infos = slow
        engine.git.prs = {"feat": _pr(1), "next": _pr(2)}
        first = asyncio.ensure_future(service.refresh_pr_info([path]))
        await asyncio.sleep(0.05)
        repo.git(repo.feat, "switch", "-q", "-c", "next")
        await first
        assert asked == ["feat", "next"] and service.pr_info(path) == _pr(2)
        numbers = [e.data["pr_info"]["number"] for e in engine.seen
                   if e.event == "pr_info.updated" and e.data["pr_info"]]
        assert numbers == [2]


async def test_reports_briefs_and_holds_follow_and_the_branchs_own_stay(repo):
    async with running(repo, watch=600) as engine:
        path, overlay = str(repo.feat), engine.overlay
        orch = _agent(engine, ORCHESTRATOR_KEY, "", "waiting")
        _agent(engine, repo.feat)
        engine.status.flush()
        now = engine.status.clock()
        overlay.report("repo:feat", path, "a1", note="waiting for QA", ball="others",
                       needs_user=False, label="", now=now,
                       turn=engine.status.turn(path, "a1"))
        overlay.set_gesture(engine.status.facts("repo:feat"), "label", now=now,
                            ball="others", text="QA")
        overlay.decisions["d1"] = {
            "id": "d1", "key": "repo:feat", "worktree_path": path, "agent": "a1",
            "state": "open", "blocking": False, "valid": True, "invalid": [], "created_at": now,
            "class": "deep", "brief": {"question": "A or B?", "options": [], "evidence": [],
                                       "recommendation": "A", "tried": "", "reversible": "yes",
                                       "impact_if_wrong": ""}}
        overlay.decisions["d2"] = overlay.decisions["d1"] | {"id": "d2", "state": "expired"}
        engine.claims.hold("repo:feat", "verifying", ttl_s=600)
        repo.git(repo.feat, "switch", "-q", "-c", "next")
        await engine.worktree_service.watch()
        engine.status.flush()
        row = engine.status.row("repo:next")
        assert (row["note"]["text"], row["hold"]["note"]) == ("waiting for QA", "verifying")
        assert overlay.reports["repo:next"]["ball"] == "others"
        assert overlay.decisions["d1"]["key"] == "repo:next"
        assert overlay.decisions["d1"]["state"] == "open"
        assert overlay.decisions["d2"]["key"] == "repo:feat"
        assert row["gesture"] is None and "repo:feat" in overlay.gestures
        old = engine.status.row("repo:feat")
        assert (old["ball"], old["state"]) == ("done", "worktree switched branch")
        # The orchestrator was told the old key: its release still works.
        assert orch is not None
        claim = engine.claims.release("repo:feat", "done", "verified")
        assert claim is not None and claim.key == "repo:next" and not engine.claims.holds
        # Back again: the row is the branch's, with the user's label.
        repo.git(repo.feat, "switch", "-q", "feat")
        await engine.worktree_service.watch()
        engine.status.flush()
        assert engine.status.row("repo:feat")["gesture"]["text"] == "QA"
        assert overlay.decisions["d1"]["key"] == "repo:feat"


async def test_two_worktrees_that_swap_branches_swap_their_agents(repo):
    other = repo.tmp / "repo-other"
    repo.git(repo.root, "worktree", "add", "-q", "-b", "other", str(other))
    async with running(repo, watch=600) as engine:
        for path, key, by in ((repo.feat, "repo:feat", "orchestrator"),
                              (other, "repo:other", "agent:a9")):
            _agent(engine, path)
            engine.overlay.set_spawned(key, "a1", by, 0.0, worktree=str(path))
        repo.git(other, "switch", "-q", "--detach")
        repo.git(repo.feat, "switch", "-q", "other")
        repo.git(other, "switch", "-q", "feat")
        await engine.worktree_service.watch()
        assert engine.overlay.spawned_by("repo:other") == {"a1": "orchestrator"}
        assert engine.overlay.spawned_by("repo:feat") == {"a1": "agent:a9"}


async def test_a_record_with_no_worktree_learns_it_and_a_stale_one_goes(repo):
    async with running(repo, watch=600) as engine:
        overlay = engine.overlay
        overlay.set_spawned("repo:feat", "a1", "orchestrator", 0.0)  # an older engine's
        overlay.set_spawned("repo:next", "a1", "agent:a5", 0.0, worktree="/gone")
        engine.refresh_worktrees()
        repo.git(repo.feat, "switch", "-q", "-c", "next")
        await engine.worktree_service.watch()
        assert overlay.spawned == {"repo:next": {"a1": {
            "by": "orchestrator", "at": 0.0, "worktree": str(repo.feat)}}}


async def test_owners_and_a_projects_worker_follow_a_live_switch(repo):
    config = {"hierarchy": HierarchyConfig(enabled=True), "orchestrator": OrchestratorConfig()}
    async with running(repo, **config) as engine:
        h = engine.hierarchy
        h.create("bugs", level="project", title="Bugs")
        h.default_owner("repo:feat", "bugs", "orch:bugs")
        engine.refresh_worktrees()
        lead = _agent(engine, "__orch__:bugs", "", "waiting")
        _agent(engine, repo.feat)
        engine.hold_for_project(str(repo.feat), "a1", "bugs")
        repo.git(repo.feat, "switch", "-q", "-c", "next")
        _turn_ends(engine, repo.feat)
        await engine.wait_idle()
        engine.status.flush()
        row = engine.status.row("repo:next")
        assert row["owner"]["id"] == "bugs"
        assert row["hold"]["holder"] == "orch:bugs"
        await until(lambda: lead.send_input.await_count == 1)


async def test_an_item_moved_before_the_switch_stays_the_new_owners(repo):
    config = {"hierarchy": HierarchyConfig(enabled=True), "orchestrator": OrchestratorConfig()}
    async with running(repo, watch=600, **config) as engine:
        h = engine.hierarchy
        for name in ("bugs", "docs"):
            h.create(name, level="project", title=name)
            _agent(engine, f"__orch__:{name}", "", "waiting")
        h.default_owner("repo:feat", "bugs", "orch:bugs")
        engine.refresh_worktrees()
        _agent(engine, repo.feat)
        engine.hold_for_project(str(repo.feat), "a1", "bugs")
        h.move("user", "repo:feat", "docs")
        # Moved after the spawn, whatever the clock's resolution.
        engine.overlay.spawned["repo:feat"]["a1"]["at"] -= 5
        repo.git(repo.feat, "switch", "-q", "-c", "next")
        _turn_ends(engine, repo.feat)
        await engine.wait_idle()
        engine.status.flush()
        assert engine.status.row("repo:next")["hold"]["holder"] == "orch:docs"


# --- Git's locks ---


def _switch_inside_status(repo) -> None:
    """While git status reads f.txt in ``feat``, its clean filter runs a ``git
    switch`` there and logs whether it could: the race, every time."""
    repo.git(repo.root, "branch", "other", "main")
    repo.commit(repo.feat, "work", "g.txt")
    script = repo.tmp / "clean.sh"
    script.write_text(
        '#!/bin/sh\n'
        'if [ -z "$INNER" ]; then\n'
        '  export INNER=1\n'
        f'  if git switch -q other 2>>"{repo.tmp}/errors" && git switch -q feat; then\n'
        f'    echo ok >>"{repo.tmp}/log"\n'
        f'  else echo blocked >>"{repo.tmp}/log"; fi\n'
        # The switch refreshed the index: a new timestamp again.
        '  touch f.txt\n'
        'fi\n'
        'exec cat\n')
    script.chmod(0o755)
    repo.git(repo.root, "config", "filter.race.clean", str(script))
    (repo.root / ".git" / "info" / "attributes").write_text("f.txt filter=race\n")
    (repo.feat / "f.txt").write_text("BASE")  # changed, the same size


def _switches(repo) -> set[str]:
    log = repo.tmp / "log"
    done = set(log.read_text().split()) if log.exists() else set()
    log.unlink(missing_ok=True)
    return done


async def test_the_engines_git_status_never_blocks_an_agents_switch(repo):
    _switch_inside_status(repo)
    # Plain git status holds the index lock then.
    repo.git(repo.feat, "status", "--porcelain")
    assert "blocked" in _switches(repo)
    assert "index.lock" in (repo.tmp / "errors").read_text()
    assert WorktreeManager(str(repo.root)).get_git_status(repo.feat).dirty_count == 1
    assert _switches(repo) == {"ok"}
    assert await unpushed(str(repo.feat)) is not None
    assert _switches(repo) == {"ok"}


def _index(repo) -> bytes:
    return (repo.root / ".git" / "worktrees" / "repo-feat" / "index").read_bytes()


def _touched(repo) -> bytes:
    """f.txt with a new timestamp and the same content; the index then."""
    index = _index(repo)
    os.utime(repo.feat / "f.txt", (1, 1))
    return index


async def test_the_engines_diff_never_blocks_an_agents_switch(repo):
    _switch_inside_status(repo)
    (repo.feat / "f.txt").write_text("base")
    _touched(repo)
    # Plain git diff refreshes the index at its end, and locks it, even with
    # git's optional locks off.
    subprocess.run(["git", "diff"], cwd=repo.feat, check=True, capture_output=True,
                   env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
    assert "blocked" in _switches(repo)
    for read in (lambda: WorktreeManager.get_diff(repo.feat),
                 lambda: WorktreeManager.get_diff(repo.feat, base="main"),
                 lambda: WorktreeManager.get_pr_diff(repo.feat, "main")):
        _touched(repo)
        read()
        assert _switches(repo) == {"ok"}


async def test_a_diff_leaves_the_index_alone_and_shows_no_untouched_file(repo):
    (repo.feat / "b.bin").write_bytes(b"\0one")
    repo.git(repo.feat, "add", "b.bin")
    repo.commit(repo.feat, "one\n", "g.txt")
    index = _touched(repo)
    os.utime(repo.feat / "b.bin", (1, 1))
    assert WorktreeManager.get_diff(repo.feat) == ""
    assert WorktreeManager.get_pr_diff(repo.feat, "main").uncommitted == ""
    (repo.feat / "g.txt").write_text("two\n")
    for diff in (WorktreeManager.get_diff(repo.feat),
                 WorktreeManager.get_pr_diff(repo.feat, "main").uncommitted):
        assert diff.count("diff --git") == 1 and "+two" in diff
    since = WorktreeManager.get_diff(repo.feat, base="main")
    assert "f.txt" not in since and since.count("diff --git") == 2
    assert _index(repo) == index


async def test_an_env_of_the_callers_keeps_the_locks_off(monkeypatch):
    seen = []
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: seen.append(kw["env"]))
    worktree_manager._run(["git", "fetch"], env={"LC_ALL": "C"})
    worktree_manager._run(["git", "status"])
    assert seen[0] == {"LC_ALL": "C", "GIT_OPTIONAL_LOCKS": "0"}
    # The engine's own env (its values kept out of a failure's output).
    assert seen[1]["GIT_OPTIONAL_LOCKS"] == "0" and set(os.environ) <= set(seen[1])


# --- What orchestrators and closed rows ask, across a switch ---


BRIEF = {
    "question": "Ship before the freeze?",
    "options": [{"key": "A", "label": "Yes"}, {"key": "B", "label": "No"}],
    "recommendation": "A", "tried": "both", "reversible": "yes",
    "impact_if_wrong": "a late release",
    "evidence": [{"kind": "url", "url": "https://example.com/plan"}],
}
ORCHESTRATED = {"hierarchy": HierarchyConfig(enabled=True), "orchestrator": OrchestratorConfig()}


def _asker(engine, path, agent_id, token):
    _agent(engine, path, agent_id, "waiting")
    engine._tokens[token] = (str(path), agent_id)


async def _ask(engine, token, **changes) -> str:
    out = await EngineMethods(engine).request_decision({**BRIEF, **changes, "caller": token})
    return out["decision"]["id"]


async def _switch(engine, repo, *args) -> None:
    repo.git(repo.feat, "switch", "-q", *args)
    await engine.worktree_service.watch()
    engine.status.flush()
    engine.status.flush()


def _on_home(engine) -> dict[str, tuple]:
    return {i["decision_id"]: (i["work_item"], i["worktree_path"], (i.get("owner") or {}).get("id"))
            for i in engine.actionables.list()["items"] if i["kind"] == "decision"}


async def test_an_orchestrators_briefs_never_follow_a_worktree(repo):
    async with running(repo, watch=600, **ORCHESTRATED) as engine:
        engine.hierarchy.create("bugs", level="project", title="Bugs")
        engine.hierarchy.default_owner("repo:feat", "bugs", "orch:bugs")
        _asker(engine, "__orch__:bugs", "", "tok-bugs")
        _asker(engine, ORCHESTRATOR_KEY, "", "tok-main")
        _asker(engine, repo.feat, "a1", "tok-a1")
        alone = await _ask(engine, "tok-bugs")
        anchored = await _ask(engine, "tok-bugs", key="feat")
        mains = await _ask(engine, "tok-main")
        workers = await _ask(engine, "tok-a1")
        assert engine.decisions.get(anchored)["key"] == "repo:feat"
        await _switch(engine, repo, "-c", "next")
        keys = {d: engine.decisions.get(d)["key"] for d in (alone, anchored, mains, workers)}
        assert keys == {alone: "orch:bugs", anchored: "orch:bugs", mains: "orch:main",
                        workers: "repo:next"}
        assert all(engine.decisions.get(d)["state"] == "open" for d in keys)
        # The one on the item stands alone now, under its project.
        home = _on_home(engine)
        assert home[alone] == home[anchored] == (None, "__orch__:bugs", "bugs")
        assert home[mains] == (None, ORCHESTRATOR_KEY, "main")
        # And the answer still goes to who asked.
        await EngineMethods(engine).decision_answer({"id": anchored, "choice": "A"})
        assert engine.decisions.get(anchored)["state"] == "answered"
        assert engine.decisions.get(anchored)["worktree_path"] == "__orch__:bugs"


async def test_a_closed_rows_asks_follow_and_the_branch_left_stays_closed(repo):
    async with running(repo, watch=600) as engine:
        path = str(repo.feat)
        _asker(engine, repo.feat, "a1", "tok-a1")
        engine.worktree_service._pr_infos[path] = PrInfo(
            7, "Feat", "MERGED", [], closed_at="2023-11-14T22:13:20Z")
        engine.status.flush()
        assert engine.status.row("repo:feat")["ball"] == "done"
        did = await _ask(engine, "tok-a1")
        engine.status.flush()
        assert engine.status.row("repo:feat")["zone"] == "inbox"
        await _switch(engine, repo, "-c", "next")
        assert engine.status.row("repo:next")["zone"] == "inbox"
        assert engine.status.row("repo:feat")["ball"] == "done"
        assert _on_home(engine)[did][0] == "repo:next"
        # Back on the merged branch: closed, and what is asked there shows.
        await EngineMethods(engine).decision_answer({"id": did, "choice": "A"})
        await _switch(engine, repo, "feat")
        engine.worktree_service._pr_infos[path] = PrInfo(
            7, "Feat", "MERGED", [], closed_at="2023-11-14T22:13:20Z")
        engine.status.mark_dirty()
        engine.status.flush()
        assert engine.status.row("repo:feat")["ball"] == "done"
        engine.registry.states[path]["a1"].question = "Shall I send it?"
        engine.status.mark_dirty()
        engine.status.flush()
        row = engine.status.row("repo:feat")
        assert (row["zone"], row["ball"]) == ("inbox", "you")


async def test_a_parked_orchestrators_brief_on_a_merged_item_survives_the_switch(repo):
    async with running(repo, watch=600, **ORCHESTRATED) as engine:
        engine.hierarchy.create("bugs", level="project", title="Bugs")
        engine.hierarchy.default_owner("repo:feat", "bugs", "orch:bugs")
        _asker(engine, "__orch__:bugs", "", "tok-bugs")
        did = await _ask(engine, "tok-bugs", key="feat")
        engine.actionables.mark(f"Decision:{did}", "park", until=engine.status.clock() + 3600)
        engine.worktree_service._pr_infos[str(repo.feat)] = PrInfo(
            7, "Feat", "MERGED", [], closed_at="2023-11-14T22:13:20Z")
        engine.status.mark_dirty()
        engine.status.flush()
        assert engine.overlay.closed["repo:feat"]["how"] == "merged"
        await _switch(engine, repo, "-c", "next")
        record = engine.decisions.get(did)
        assert (record["state"], record["key"]) == ("open", "orch:bugs")
