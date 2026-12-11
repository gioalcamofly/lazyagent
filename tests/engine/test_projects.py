"""Project orchestrators as sessions (proposal 0015, phase H2a):
orchestrator_create, the project folder and MANDATE.md, the integration (or
worker) worktree, the long-lived project worker and its holds, who may
create, the project limit, and restore after an engine restart."""

from __future__ import annotations

import asyncio
import os
import shlex
import time
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from lazyagent.agent_providers import AgentProvider, PROVIDERS
from lazyagent.config import Config, HierarchyConfig, load_config
from lazyagent.engine import projects
from lazyagent.engine.claims import agent_slot, holder_name, slot_holder
from lazyagent.engine.engine import Engine
from lazyagent.engine.hierarchy import (
    MAIN,
    PROJECT_WORKER,
    session_key,
    session_orch,
)
from lazyagent.engine.manifest import Entry
from lazyagent.engine.methods import EngineMethods
from lazyagent.engine.registry import ORCHESTRATOR_KEY
from lazyagent.models import AgentStatus, LifecycleConfidence
from lazyagent.orchestrator_prompt import compose_orchestrator_prompt
from tests.engine.fakes import fake_agent_provider, make_engine, no_pty, worktree

REPO = "/tmp/repo"
FEAT = "/tmp/repo-feat"
BILLING = "billing-rework"
INTEGRATION = f"{REPO}-{BILLING}"
BILLING_KEY = "__orch__:billing"


def _config(**values) -> Config:
    return Config(hierarchy=HierarchyConfig(enabled=True, **values))


def _engine(config: Config | None = None) -> Engine:
    engine = make_engine([worktree(REPO, "main"), worktree(FEAT, "feat", is_main=False)],
                         config=config or _config())
    engine.hierarchy.max_projects = engine.config.hierarchy.max_projects
    return engine


def _real(**more) -> dict:
    return {"title": "Billing rework", "id": "billing", "kind": "project", "epic": "BILL-1",
            "base_branch": BILLING, **more}


@pytest.fixture
def pty(monkeypatch):
    no_pty(monkeypatch)


# --- Keys and holders ---


def test_session_keys_and_holders():
    assert session_key(MAIN) == ORCHESTRATOR_KEY
    assert session_key("billing") == BILLING_KEY
    assert session_orch(ORCHESTRATOR_KEY) == MAIN
    assert session_orch(BILLING_KEY) == "billing"
    assert session_orch(FEAT) is None and session_orch(None) is None
    # A project orchestrator holds as orch:<id>, addressed by its session.
    assert slot_holder((BILLING_KEY, "")) == ("orch:billing", BILLING_KEY)
    assert slot_holder((FEAT, "a2")) == ("agent:a2", FEAT)
    assert agent_slot("orch:billing", BILLING_KEY) == (BILLING_KEY, "")
    assert agent_slot("orchestrator", "") is None
    assert holder_name("orch:billing") == "orchestrator billing"


def test_manifest_entries_keep_their_old_shape_without_the_hierarchy():
    entry = Entry(id="e1", worktree_path=FEAT, agent_id="a1", kind="agent", provider="claude")
    assert "orch_id" not in entry.to_dict() and "role" not in entry.to_dict()
    worker = Entry(id="e2", worktree_path=FEAT, agent_id="a1", kind="agent", provider="claude",
                   orch_id="billing", role=PROJECT_WORKER)
    again = Entry.from_dict(worker.to_dict())
    assert (again.orch_id, again.role) == ("billing", PROJECT_WORKER)


def test_claude_gets_the_repo_as_an_extra_directory_after_the_instruction(tmp_path):
    command = PROVIDERS["claude"].build_command(
        str(tmp_path), instruction="hello", add_dirs=("/srv/repo",))
    words = shlex.split(shlex.split(command)[2].rpartition(" && exec ")[2])
    # Last: a variadic --add-dir before it would swallow the instruction.
    assert words[-2:] == ["--add-dir", "/srv/repo"]
    assert words.index("hello") < words.index("--add-dir")
    assert "--add-dir" not in PROVIDERS["claude"].build_command(str(tmp_path))


def test_config_reads_the_new_keys(tmp_path):
    (tmp_path / ".lazyagent.toml").write_text(
        '[hierarchy]\nenabled = true\nprojects_dir = "~/notes/projects"\nproject_worker = false\n')
    config = load_config(tmp_path).hierarchy
    assert (config.projects_dir, config.project_worker) == ("~/notes/projects", False)
    assert HierarchyConfig().projects_dir == "" and HierarchyConfig().project_worker is True


def test_mains_prompt_mentions_projects_only_while_on():
    off = compose_orchestrator_prompt(Config(), REPO)
    assert "orchestrator_create" not in off
    assert "## Project orchestrators" in compose_orchestrator_prompt(_config(), REPO)
    assert compose_orchestrator_prompt(_config(), REPO).startswith(off.split("## Agent")[0])


# --- orchestrator_create ---


@pytest.mark.asyncio
async def test_off_by_default():
    engine = make_engine([worktree(REPO, "main")])
    with pytest.raises(ValueError, match="enabled"):
        await EngineMethods(engine).orchestrator_create({"title": "Bugs"})
    assert engine.world.created == []


@pytest.mark.asyncio
async def test_a_real_project(pty):
    engine = _engine()
    result = await EngineMethods(engine).orchestrator_create(
        _real(small_changes="pr", to_default="database migrations",
              brief="## Goal\n\nBill by usage."))

    # The integration worktree, on the base branch from the default branch.
    assert engine.world.created == [(BILLING, "main")]
    assert result["worktree"] == {"path": INTEGRATION, "branch": BILLING, "role": "integration",
                                  "created": True, "key": f"repo:{BILLING}"}
    assert engine.hierarchy.owner_id(f"repo:{BILLING}") == "billing"
    record = engine.hierarchy.get("billing")
    assert (record.kind, record.small_changes, record.worker_path) == (
        "project", "pr", INTEGRATION)

    # The folder, in the state dir: the engine's files.
    folder = Path(result["folder"])
    assert folder == projects.projects_root(engine) / "billing" and record.folder == str(folder)
    assert str(folder).endswith("/state/lazyagent/projects/repo/billing")
    mandate = (folder / "MANDATE.md").read_text()
    assert "**You never edit the repository**" in mandate
    assert "small_changes: pr" in mandate and "to_default: database migrations" in mandate
    assert "Bill by usage." in (folder / "BRIEF.md").read_text()
    assert {p.name for p in folder.iterdir()} == {
        "MANDATE.md", "BRIEF.md", "PLAN.md", "NOTES.md", "AGENTS.md", "CLAUDE.md"}
    assert os.readlink(folder / "CLAUDE.md") == "AGENTS.md"

    # Its session: in the folder, the repo as an extra directory.
    assert result["session"]["key"] == BILLING_KEY
    assert engine.has_agent(BILLING_KEY)
    assert engine.orchestrator_sessions() == [BILLING_KEY]
    command = engine.get_session(BILLING_KEY, "").command
    assert f"cd {folder}" in command and "--add-dir" in command and REPO in command
    assert "project orchestrator" in command and "never edit" in command

    # The long-lived worker, in the integration worktree; its finished
    # turns are held for the project orchestrator.
    worker = result["worker"]
    assert worker["worktree_path"] == INTEGRATION
    assert engine.agent_ids(INTEGRATION) == [worker["agent_id"]]
    assert engine.get_agent(INTEGRATION, worker["agent_id"]).label == "Project worker"
    assert engine.overlay.spawners(f"repo:{BILLING}") == {
        worker["agent_id"]: ("orch:billing", BILLING_KEY)}
    assert f"{BILLING}--<slug>" in engine.get_session(INTEGRATION, worker["agent_id"]).command


@pytest.mark.asyncio
async def test_the_base_branch_worktree_that_is_there_is_reused(pty):
    engine = _engine()
    engine.world.worktrees.append(worktree(INTEGRATION, BILLING, is_main=False))
    engine.refresh_worktrees()
    result = await EngineMethods(engine).orchestrator_create(_real())
    assert engine.world.created == []
    assert result["worktree"]["created"] is False
    assert engine.hierarchy.owner_id(f"repo:{BILLING}") == "billing"


@pytest.mark.asyncio
async def test_a_pseudo_project(pty):
    engine = _engine()
    result = await EngineMethods(engine).orchestrator_create({"title": "Bugs"})
    assert result["orchestrator"]["kind"] == "pseudo" and result["orchestrator"]["id"] == "bugs"
    assert engine.world.created == [("bugs-worker", "main")]
    assert result["worktree"]["role"] == "worker"
    folder = Path(result["folder"])
    assert not (folder / "BRIEF.md").exists()
    assert "pseudo project" in (folder / "MANDATE.md").read_text()
    assert result["worker"]["worktree_path"] == f"{REPO}-bugs-worker"
    with pytest.raises(ValueError, match="pseudo project has no"):
        await EngineMethods(engine).orchestrator_create({"title": "Misc", "kind": "pseudo",
                                                         "small_changes": "pr"})


@pytest.mark.asyncio
async def test_without_a_project_worker(pty):
    engine = _engine(_config(project_worker=False))
    result = await EngineMethods(engine).orchestrator_create(_real())
    assert result["worker"] is None and result["worktree"]["role"] == "integration"
    assert engine.agent_ids(INTEGRATION) == []
    assert engine.hierarchy.get("billing").worker_path is None
    pseudo = await EngineMethods(engine).orchestrator_create({"title": "Bugs"})
    assert pseudo["worktree"] is None and engine.world.created == [(BILLING, "main")]


@pytest.mark.asyncio
async def test_the_owners_section_survives_a_render(pty):
    engine = _engine()
    result = await EngineMethods(engine).orchestrator_create(_real())
    path = Path(result["folder"]) / "MANDATE.md"
    path.write_text(path.read_text().replace("small_changes: commit", "small_changes: pr")
                    + "Ask before touching the invoices.\n")
    (Path(result["folder"]) / "PLAN.md").write_text("mine")
    record = engine.hierarchy.get("billing")
    projects.write_folder(engine, record)
    text = path.read_text()
    assert "small_changes: pr" in text and "Ask before touching the invoices." in text
    assert text.count(projects.OWNER_SECTION) == 1
    assert (Path(result["folder"]) / "PLAN.md").read_text() == "mine"


@pytest.mark.asyncio
async def test_only_the_user_or_main_creates(pty):
    engine = _engine()
    methods = EngineMethods(engine)
    await engine.spawn_agent(FEAT, "work")
    engine._tokens["tok-worker"] = (FEAT, "a1")
    with pytest.raises(ValueError, match="Only the user or the main orchestrator"):
        await methods.orchestrator_create({"title": "Bugs", "caller": "tok-worker"})

    # Main may; the worker's start takes one spawn from the caps.
    engine._tokens["tok-main"] = (ORCHESTRATOR_KEY, "")
    result = await methods.orchestrator_create({**_real(), "caller": "tok-main"})
    assert result["orchestrator"]["created_by"] == "orchestrator"
    assert len(engine.spawn_caps._spawns) == 1

    # A project orchestrator may not (no orchestrator one level sideways).
    engine._tokens["tok-billing"] = (BILLING_KEY, "")
    with pytest.raises(ValueError, match="orch:billing creates no orchestrators but its own parts"):
        await methods.orchestrator_create({"title": "Bugs", "caller": "tok-billing"})
    assert set(engine.hierarchy.records) == {MAIN, "billing"}


@pytest.mark.asyncio
async def test_refused_past_the_limit(pty):
    engine = _engine(_config(max_projects=1))
    methods = EngineMethods(engine)
    await methods.orchestrator_create({"title": "Bugs"})
    with pytest.raises(ValueError, match=r"at most 1 projects \(\[hierarchy\] max_projects\)"):
        await methods.orchestrator_create(_real())
    assert engine.hierarchy.get("billing") is None
    assert engine.world.created == [("bugs-worker", "main")]  # no integration worktree
    assert not (projects.projects_root(engine) / "billing").exists()


@pytest.mark.asyncio
async def test_bad_params_create_nothing(pty):
    engine = _engine()
    methods = EngineMethods(engine)
    for params, match in [
        ({}, "title is required"),
        (_real(small_changes="sometimes"), "small_changes"),
        ({"title": "API", "level": "part"}, "needs its project"),
        ({"title": "API", "level": "part", "parent": "nope"}, "is none"),
        ({"title": "API", "level": "team"}, "level must be"),
        ({"title": "Billing", "id": "billing.api"}, "no '.'"),
        ({"title": "X", "model": "gigantic"}, "gigantic"),
    ]:
        with pytest.raises(ValueError, match=match):
            await methods.orchestrator_create(params)
    await methods.orchestrator_create(_real())
    with pytest.raises(ValueError, match="exists"):
        await methods.orchestrator_create(_real())
    assert engine.world.created == [(BILLING, "main")]


@pytest.mark.asyncio
async def test_a_failed_session_leaves_no_record(pty, monkeypatch):
    engine = _engine()

    def refuse(*args, **kwargs):
        raise ValueError("no CLI")

    monkeypatch.setattr(engine, "_spawn_project_orchestrator", refuse)
    with pytest.raises(ValueError, match="no CLI"):
        await EngineMethods(engine).orchestrator_create(_real())
    assert engine.hierarchy.get("billing") is None
    assert engine.agent_ids(INTEGRATION) == []


# --- The project worker and the orchestrator's holds ---


@pytest.mark.asyncio
async def test_a_small_change_lands_on_the_worker_without_a_new_spawn(pty):
    engine = _engine()
    methods = EngineMethods(engine)
    result = await methods.orchestrator_create(_real())
    worker = result["worker"]["agent_id"]
    engine._tokens["tok-billing"] = (BILLING_KEY, "")
    session = engine.get_session(INTEGRATION, worker)
    session.send_input = AsyncMock()
    spawned = AsyncMock(side_effect=AssertionError("no new spawn"))
    engine.spawn_agent = spawned

    await methods.send_agent_input({"worktree_path": INTEGRATION, "caller": "tok-billing",
                                    "text": "Fix the typo in docs/billing.md, as a commit."})
    session.send_input.assert_awaited_once()
    assert "typo" in session.send_input.await_args.args[0]
    assert engine.agent_ids(INTEGRATION) == [worker]
    spawned.assert_not_called()

    # Its turn is over: the change is held for the project orchestrator.
    key = f"repo:{BILLING}"
    engine.registry.update_status(INTEGRATION, worker, AgentStatus.WAITING,
                                  LifecycleConfidence.HIGH, "", turned=True)
    engine.claims.auto_hold([{
        "work_item": key, "kind": "done", "occurrence": "done:1", "agent_id": worker,
        "worktree_path": INTEGRATION, "id": "Done:x", "state": "agent finished"}],
        time.time())
    hold = engine.claims.holds[key]
    assert (hold.holder, hold.holder_path) == ("orch:billing", BILLING_KEY)
    # Its orchestrator releases it; the worker cannot.
    engine._tokens["tok-worker"] = (INTEGRATION, worker)
    with pytest.raises(ValueError, match="orchestrator billing"):
        await methods.orchestrator_release({"key": key, "outcome": "done",
                                            "caller": "tok-worker"})
    out = await methods.orchestrator_release({"key": key, "outcome": "done", "note": "ok",
                                              "caller": "tok-billing"})
    assert out["outcome"] == "done"


@pytest.mark.asyncio
async def test_a_project_orchestrators_spawns_are_its_own(pty):
    engine = _engine()
    methods = EngineMethods(engine)
    await methods.orchestrator_create(_real())
    engine._tokens["tok-billing"] = (BILLING_KEY, "")
    created = await methods.create_worktree({"branch": "billing-api", "base_branch": BILLING,
                                             "caller": "tok-billing"})
    out = await methods.spawn_agent({"worktree_path": created["path"], "caller": "tok-billing",
                                     "instruction": "build the API"})
    key = "repo:billing-api"
    assert engine.hierarchy.owner_id(key) == "billing"
    assert engine.hierarchy.owners[key]["by"] == "orch:billing"
    assert engine.overlay.spawners(key) == {out["agent_id"]: ("orch:billing", BILLING_KEY)}
    # It answers only briefs it holds (phase H2b).
    with pytest.raises(ValueError, match="No decision 'd1'"):
        await methods.decision_answer({"id": "d1", "choice": "A", "reason": "r",
                                       "caller": "tok-billing"})


@pytest.mark.asyncio
async def test_its_approvals_reach_home(pty):
    engine = _engine()
    await EngineMethods(engine).orchestrator_create(_real())
    engine.registry.update_status(BILLING_KEY, "", AgentStatus.WAITING_FOR_APPROVAL,
                                  LifecycleConfidence.HIGH, "Bash: rm -rf build")
    items = [i for i in engine.actionables.flush() if i["worktree_path"] == BILLING_KEY]
    assert [i["kind"] for i in items] == ["approval"]
    assert items[0]["label"] == "Orchestrator billing"
    # At its prompt after a turn: no "your turn" item (as main).
    engine.registry.update_status(BILLING_KEY, "", AgentStatus.WAITING,
                                  LifecycleConfidence.HIGH, "", turned=True)
    assert [i for i in engine.actionables.flush() if i["worktree_path"] == BILLING_KEY] == []


# --- Restore after an engine restart (real PTYs, the fake agent) ---


def _claude_like(tmp_path: Path) -> AgentProvider:
    fake = fake_agent_provider(tmp_path)
    return AgentProvider(name="claude", executable=fake.executable, dangerous_flag="--paste",
                         resume_pick_args=("--resume",), resume_last_args=("--continue",),
                         session_name_flag="--name")


async def _until(predicate, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.02)


@pytest.mark.asyncio
async def test_a_restart_restores_the_project_orchestrator_and_its_worker(tmp_path):
    repo = tmp_path / "repo"
    feat = tmp_path / "repo-feat"
    integration = tmp_path / f"repo-{BILLING}"
    for d in (repo, feat, integration):
        d.mkdir()
    provider = _claude_like(tmp_path)
    manifest = tmp_path / "state" / "m.manifest.json"
    engines: list[Engine] = []

    def start(worktrees):
        engine = make_engine(list(worktrees), repo_root=str(repo), provider=provider,
                             config=_config())
        engine.open_manifest(manifest)
        engines.append(engine)
        return engine

    try:
        first = start([worktree(str(repo)), worktree(str(feat), "feat", is_main=False)])
        await first.spawn_agent("", kind="orchestrator", skip_permissions=True)  # main
        created = await EngineMethods(first).orchestrator_create(_real())
        worker = created["worker"]["agent_id"]
        assert worker and first.has_agent(BILLING_KEY)
        worktrees = list(first.world.worktrees)
        await first.stop()  # the agents die with it; the manifest keeps them

        second = start(worktrees)
        offered = {(e.worktree_path, e.agent_id): e for e in second.list_restorable()}
        assert set(offered) == {(ORCHESTRATOR_KEY, ""), (BILLING_KEY, ""),
                                (str(integration), worker)}
        assert offered[(BILLING_KEY, "")].orch_id == "billing"
        assert offered[(BILLING_KEY, "")].kind == "orchestrator"
        assert offered[(ORCHESTRATOR_KEY, "")].orch_id is None
        entry = offered[(str(integration), worker)]
        assert (entry.role, entry.orch_id) == (PROJECT_WORKER, "billing")

        result = await second.restore_agents()
        assert result["failed"] == []
        assert {(r["worktree_path"], r["agent_id"]) for r in result["restored"]} == set(offered)
        assert second.has_agent(BILLING_KEY) and second.has_agent(ORCHESTRATOR_KEY)
        assert second.agent_ids(str(integration)) == [worker]
        # In its folder, again; its worker's turns are held for it again.
        session = second.get_session(BILLING_KEY, "")
        assert f"cd {created['folder']}" in session.command
        assert second.overlay.spawners(f"repo:{BILLING}") == {
            worker: ("orch:billing", BILLING_KEY)}
        # The ownership survived the restart too.
        assert second.hierarchy.owner_id(f"repo:{BILLING}") == "billing"
        await _until(lambda: "your turn>" in session.screen_text())
        assert second.list_restorable() == []
    finally:
        for engine in engines:
            await engine.stop()


@pytest.mark.asyncio
async def test_a_retired_projects_session_is_not_restorable(tmp_path, pty):
    engine = _engine()
    await EngineMethods(engine).orchestrator_create(_real())
    entry = Entry(id="e1", worktree_path=BILLING_KEY, agent_id="", kind="orchestrator",
                  provider="claude", orch_id="billing")
    assert engine._restorable_exists(entry)
    engine.hierarchy.update("billing", state="retired")
    assert not engine._restorable_exists(entry)


@pytest.mark.asyncio
async def test_the_create_dialogs_names(pty):
    """The desktop dialog's names: from, default_branch_changes,
    integration_worktree and limits (applied from H2b: only what lowers the
    config's is kept)."""
    engine = _engine()
    result = await EngineMethods(engine).orchestrator_create({
        **_real(), "from": "develop", "default_branch_changes": "database migrations",
        "limits": {"parts": 2, "agents": 4, "spawns_per_day": 15}})
    assert engine.world.created == [(BILLING, "develop")]
    mandate = (Path(result["folder"]) / "MANDATE.md").read_text()
    assert "to_default: database migrations" in mandate
    assert "at most 4 agents at once" in mandate and "15 spawns a day" in mandate
    assert "ignored" not in result
    assert result["orchestrator"]["limits"] == {"max_concurrent_agents": 4}
    assert engine.hierarchy.get("billing").limits == {"max_concurrent_agents": 4}
    none = await EngineMethods(engine).orchestrator_create(
        {"title": "Docs", "kind": "project", "integration_worktree": False})
    assert none["worktree"] is None and none["worker"] is None
    assert engine.world.created == [(BILLING, "develop")]


def test_hello_offers_create_only_while_on():
    from lazyagent.engine.server import V1Server

    for enabled in (False, True):
        engine = _engine(Config(hierarchy=HierarchyConfig(enabled=enabled)))
        server = V1Server(engine, "/tmp/test.sock")
        caps = server.hello_result()["capabilities"]
        assert ("orchestrator_create" in caps) is enabled
        assert "orchestrator_list" in caps


# --- A session that is not running: the user starts it (spawn_agent orch_id) ---


@pytest.mark.asyncio
async def test_an_engine_start_leaves_project_sessions_to_the_user(tmp_path):
    """A cold engine start brings back no project orchestrator by itself:
    it stays restorable, as any agent. The user starts it (resume_mode
    last) from its card: its conversation comes back in its folder, and
    the entry is no longer offered."""
    repo = tmp_path / "repo"
    integration = tmp_path / f"repo-{BILLING}"
    for d in (repo, integration):
        d.mkdir()
    provider = _claude_like(tmp_path)
    manifest = tmp_path / "state" / "m.manifest.json"
    engines: list[Engine] = []

    def start(worktrees):
        engine = make_engine(list(worktrees), repo_root=str(repo), provider=provider,
                             config=_config())
        engine.open_manifest(manifest)
        engines.append(engine)
        return engine

    try:
        first = start([worktree(str(repo))])
        created = await EngineMethods(first).orchestrator_create(_real(project_worker=False))
        session = first.get_session(BILLING_KEY, "")
        await _until(lambda: "your turn>" in session.screen_text())
        worktrees = list(first.world.worktrees)
        await first.stop()

        second = start(worktrees)
        await second.start(ipc=False)
        assert not second.has_agent(BILLING_KEY), "not brought back by the engine"
        offered = [e for e in second.list_restorable() if e.worktree_path == BILLING_KEY]
        assert len(offered) == 1 and offered[0].orch_id == "billing"

        out = await EngineMethods(second).spawn_agent(
            {"kind": "orchestrator", "orch_id": "billing", "resume_mode": "last"})
        assert out["worktree_path"] == BILLING_KEY
        session = second.get_session(BILLING_KEY, "")
        assert f"cd {created['folder']}" in session.command
        # Its recorded conversation (else the provider's last, in its folder).
        assert (offered[0].conversation_id or "--continue") in session.command
        assert [e for e in second.list_restorable() if e.worktree_path == BILLING_KEY] == []
        assert not second.has_agent(ORCHESTRATOR_KEY), "main untouched"
    finally:
        for engine in engines:
            await engine.stop()


@pytest.mark.asyncio
async def test_a_new_session_for_a_project_gets_a_first_prompt(pty):
    engine = _engine()
    methods = EngineMethods(engine)
    await methods.orchestrator_create(_real(project_worker=False))
    engine.stop_agent(BILLING_KEY, "")
    out = await methods.spawn_agent({"kind": "orchestrator", "orch_id": "billing"})
    assert out["worktree_path"] == BILLING_KEY
    command = engine.get_session(BILLING_KEY, "").command
    assert "in a new session" in command and "MANDATE.md, PLAN.md and NOTES.md" in command
    assert engine.get_agent(BILLING_KEY, "").label == "Orchestrator billing"
    # Running: a second start is refused.
    with pytest.raises(ValueError, match="already running"):
        await methods.spawn_agent({"kind": "orchestrator", "orch_id": "billing"})
    # orch_id main (or none): main's session, as before.
    out = await methods.spawn_agent({"kind": "orchestrator", "orch_id": "main"})
    assert out["worktree_path"] == ORCHESTRATOR_KEY


@pytest.mark.asyncio
async def test_who_may_start_a_projects_session(pty):
    engine = _engine()
    methods = EngineMethods(engine)
    await methods.orchestrator_create(_real())
    engine.stop_agent(BILLING_KEY, "")
    worker = engine.agent_ids(INTEGRATION)[0]
    engine._tokens["tok-worker"] = (INTEGRATION, worker)
    with pytest.raises(ValueError, match="Only the user or the main orchestrator"):
        await methods.spawn_agent({"kind": "orchestrator", "orch_id": "billing",
                                   "caller": "tok-worker"})
    with pytest.raises(ValueError, match="goes with kind 'orchestrator'"):
        await methods.spawn_agent({"worktree_path": FEAT, "orch_id": "billing"})
    with pytest.raises(ValueError, match="No active project orchestrator 'nope'"):
        await methods.spawn_agent({"kind": "orchestrator", "orch_id": "nope"})
    engine.hierarchy.update("billing", state="retired")
    with pytest.raises(ValueError, match="No active project orchestrator 'billing'"):
        await methods.spawn_agent({"kind": "orchestrator", "orch_id": "billing"})
    assert not engine.has_agent(BILLING_KEY)
    # Main may, and the caps take nothing for an orchestrator's session.
    engine.hierarchy.update("billing", state="active")
    engine._tokens["tok-main"] = (ORCHESTRATOR_KEY, "")
    spawns = list(engine.spawn_caps._spawns)
    await methods.spawn_agent({"kind": "orchestrator", "orch_id": "billing", "caller": "tok-main"})
    assert engine.has_agent(BILLING_KEY)
    assert engine.spawn_caps._spawns == spawns


@pytest.mark.asyncio
async def test_off_no_orch_id():
    engine = make_engine([worktree(REPO, "main")])
    with pytest.raises(ValueError, match="enabled"):
        await EngineMethods(engine).spawn_agent({"kind": "orchestrator", "orch_id": "billing"})


# --- The spawn caps: orchestrator sessions never count ---


def _seven_workers() -> Engine:
    paths = [f"{REPO}-w{i}" for i in range(7)]
    return make_engine([worktree(REPO, "main"), *(worktree(p, f"w{i}", is_main=False)
                                                   for i, p in enumerate(paths))],
                       config=_config(max_projects=6))


@pytest.mark.asyncio
async def test_a_project_created_while_seven_workers_run_still_starts_its_worker(pty):
    """[orchestrator] max_concurrent_agents = 8 (the default): main and the
    projects' sessions are not among the agents it counts, so with 7
    workers running a new project's worker is the 8th, and starts."""
    from lazyagent.engine.methods import running_agents

    engine = _seven_workers()
    engine.hierarchy.max_projects = 6
    methods = EngineMethods(engine)
    await methods.spawn_agent({"kind": "orchestrator"})  # main
    for i in range(7):
        await engine.spawn_agent(f"{REPO}-w{i}", "work")
    # Three project sessions already run, without workers.
    for pid in ("clio", "changelog", "mcp"):
        await methods.orchestrator_create({"title": pid, "id": pid, "project_worker": False})
    assert len(engine.orchestrator_sessions()) == 3 and engine.has_agent(ORCHESTRATOR_KEY)
    assert running_agents(engine) == 7
    engine._tokens["tok-main"] = (ORCHESTRATOR_KEY, "")
    result = await methods.orchestrator_create({"title": "Misc", "id": "misc",
                                                "caller": "tok-main"})
    assert "worker_error" not in result
    assert result["worker"]["worktree_path"] == f"{REPO}-misc-worker"
    assert running_agents(engine) == 8
    # The workers do count: the next one is refused, naming the 8.
    result = await methods.orchestrator_create({"title": "More", "id": "more",
                                                "caller": "tok-main"})
    assert result["worker"] is None
    assert "spawn refused: 8 agents are running" in result["worker_error"]
    # A project's session itself is never refused by the cap.
    assert engine.has_agent("__orch__:more")
