"""The user's approval of a PR head reaches the work item's agent
(engine/approval_delivery.py): idle, busy, gone then back, the head moved,
taken back, who gets it, the off switch; and one press recorded once. The
agents are fakes: what would be typed is recorded, nothing runs."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest

from lazyagent.config import Config, InboxConfig, load_config
from lazyagent.engine.methods import EngineMethods
from lazyagent.engine.overlay import Overlay
from lazyagent.models import AgentState, AgentStatus, PrInfo
from tests.engine.fakes import add_session, make_engine, worktree

pytestmark = pytest.mark.asyncio

NOW = 1_800_000_000.0
FEAT = "/tmp/repo-feat"
KEY = "repo:feat"
HEAD, NEXT = "a" * 40, "b" * 40


class Rig:
    """An engine with the feat worktree, its PR at HEAD, and what each agent
    was typed."""

    def __init__(self, config: Config | None = None, *agents: str) -> None:
        self.engine = make_engine(
            [worktree("/tmp/repo"), worktree(FEAT, "feat", is_main=False)], config=config)
        self.now = NOW
        self.engine.status.clock = lambda: self.now
        self.engine.worktree_service.github.set_installed(False)
        self.methods = EngineMethods(self.engine)
        self.sent: list[tuple[str, str]] = []
        self.counts: dict[tuple[str, str], tuple[int, int, int] | None] = {}
        self.engine.worktree_service.base_merges = SimpleNamespace(
            commits_since=lambda root, since, head, base: self.counts.get((since, head)))

        async def send(path, agent_id, text, *args, **kw):
            assert path == FEAT
            self.sent.append((agent_id, text))

        self.engine.send_agent_input = send
        self.head(HEAD)
        for agent_id in agents:
            self.start(agent_id)

    def head(self, sha: str, **kw) -> None:
        self.engine.worktree_service._pr_infos[FEAT] = replace(
            PrInfo(7, "Feat", "OPEN", [], head_sha=sha, base_ref="main"), **kw)

    def start(self, agent_id: str, status: str = "waiting") -> None:
        add_session(self.engine, SimpleNamespace(
            worktree_path=FEAT, agent_id=agent_id, running=True, input_block=lambda: None))
        self.status(agent_id, status)
        self.engine._tokens[f"tok-{agent_id}"] = (FEAT, agent_id)

    def status(self, agent_id: str, status: str) -> None:
        self.engine.registry.states.setdefault(FEAT, {})[agent_id] = AgentState(
            status=AgentStatus(status), agent_id=agent_id)

    def stop(self, agent_id: str) -> None:
        self.engine._agents[FEAT].pop(agent_id)
        self.engine.registry.states[FEAT].pop(agent_id)

    def restorable(self, *agent_ids: str) -> None:
        self.engine.manifest = SimpleNamespace(
            agents={}, restorable={a: SimpleNamespace(
                id=a, worktree_path=FEAT, agent_id=a, notes_id=None) for a in agent_ids})

    async def approve(self, **kw):
        out = await self.methods.owner_approve({"key": KEY, "source": "home", **kw})
        await self.settle()
        return out

    async def revoke(self, **kw):
        out = await self.methods.owner_approval_revoke({"key": KEY, **kw})
        await self.settle()
        return out

    async def settle(self) -> None:
        for _ in range(5):
            await asyncio.sleep(0.005)

    async def step(self) -> None:
        """A status pass."""
        self.now += 60
        self.engine.first_responder.check(self.now)
        self.engine.owner_approvals.delivery.check(self.now)
        await self.settle()

    def delivery(self):
        return self.engine.owner_approvals.of_key(KEY)["delivery"]

    def texts(self) -> list[str]:
        return [e["text"] for e in self.engine.overlay.entries(KEY)
                if e["kind"] == "owner_approval"]


# --- one approval, one entry ---


async def test_two_presses_during_the_pr_read_are_one_approval():
    """Approve reads the PR again first; a second press meanwhile waited for
    the same read, and both were recorded at the same second."""
    rig = Rig()
    read = asyncio.Event()

    async def slow(path, *, refresh=False):
        await read.wait()
        return rig.engine.worktree_service.pr_info(path)

    rig.engine.worktree_service.ensure_pr_info = slow
    presses = [asyncio.ensure_future(rig.methods.owner_approve(
        {"key": KEY, "sha": HEAD, "source": "home"})) for _ in range(2)]
    await asyncio.sleep(0)
    read.set()
    first, second = await asyncio.gather(*presses)
    assert len(rig.texts()) == 1
    assert "already" not in first and second["already"] is True
    # Undo takes it back: the repeat did not become "the one it replaced".
    assert (await rig.revoke(undo=True))["standing"] is None


async def test_the_same_head_again_with_a_new_note_is_recorded_and_told():
    rig = Rig(None, "a1")
    await rig.approve()
    out = await rig.approve(note="ship it today", source="cli")
    assert "already" not in out and out["has_previous"] is False
    assert len(rig.sent) == 2 and "ship it today" in rig.sent[-1][1]


# --- idle, busy ---


async def test_an_idle_agent_is_told_at_once_what_it_can_act_on():
    rig = Rig(None, "a1")
    out = await rig.approve(note="nice work")
    assert out["delivery"]["agent_id"] == "a1"
    [(agent, text)] = rig.sent
    assert agent == "a1"
    for part in ("PR #7", "feat", HEAD, "in Home", "the user's own approval", "nice work",
                 "do not call owner_approve"):
        assert part in text
    assert "\n" not in text
    assert (rig.delivery()["state"], rig.delivery()["at"]) == ("sent", NOW)
    assert rig.texts() == ["you approved aaaaaaa", "agent a1 was told you approved aaaaaaa"]
    await rig.step()
    assert len(rig.sent) == 1


async def test_from_the_cli_the_message_says_so():
    rig = Rig(None, "a1")
    await rig.approve(source="cli")
    assert "from the command line" in rig.sent[0][1]


async def test_a_busy_agent_is_told_when_its_turn_is_over():
    rig = Rig()
    rig.start("a1", "running")
    out = await rig.approve()
    assert out["delivery"]["state"] == "waiting"
    assert out["delivery"]["text"] == "agent a1 gets it when its turn is over"
    await rig.step()
    assert rig.sent == []
    rig.status("a1", "waiting")
    await rig.step()
    assert [a for a, _ in rig.sent] == ["a1"] and rig.delivery()["state"] == "sent"


async def test_an_agent_that_starts_a_turn_during_the_last_look_is_not_interrupted():
    rig = Rig()
    rig.start("a1", "running")
    await rig.approve()
    rig.status("a1", "waiting")

    async def slow(path, *, refresh=False):
        rig.status("a1", "running")
        return rig.engine.worktree_service.pr_info(path)

    ensure = rig.engine.worktree_service.ensure_pr_info
    rig.engine.worktree_service.ensure_pr_info = slow
    await rig.step()
    assert rig.sent == [] and rig.delivery()["state"] == "waiting"
    rig.engine.worktree_service.ensure_pr_info = ensure
    rig.status("a1", "waiting")
    await rig.step()
    assert len(rig.sent) == 1


# --- gone, restored, none ---


async def test_a_gone_agent_is_told_once_it_is_back():
    rig = Rig()
    rig.restorable("a1")
    out = await rig.approve()
    assert out["delivery"]["state"] == "gone"
    assert rig.texts() == ["you approved aaaaaaa: agent a1 gets it when it runs again"]
    await rig.step()
    assert rig.sent == []
    rig.engine.manifest.restorable.clear()
    rig.start("a1", "running")
    await rig.step()
    assert rig.sent == []
    rig.status("a1", "waiting")
    await rig.step()
    assert [a for a, _ in rig.sent] == ["a1"]


async def test_an_agent_that_exits_before_its_turn_ends_is_told_when_back():
    rig = Rig()
    rig.start("a1", "running")
    await rig.approve()
    rig.stop("a1")
    await rig.step()
    assert rig.delivery()["state"] == "gone" and rig.sent == []
    rig.start("a1")
    await rig.step()
    assert [a for a, _ in rig.sent] == ["a1"]


async def test_a_waiting_approval_survives_an_engine_restart(tmp_path):
    rig = Rig()
    rig.start("a1", "running")
    rig.engine.overlay._path = tmp_path / "status.json"
    await rig.approve()
    rig.engine.overlay.save()
    again = Rig()
    again.engine.overlay = Overlay(again.engine)
    again.engine.overlay.open(tmp_path / "status.json")
    await again.step()
    assert again.delivery()["state"] == "gone"
    again.start("a1")
    await again.step()
    assert [a for a, _ in again.sent] == ["a1"]


async def test_no_agent_at_all_sends_nothing_and_the_row_says_so():
    rig = Rig()
    out = await rig.approve()
    assert out["delivery"] == {"state": "none", "agent_id": None, "at": None,
                               "text": "no agent here to tell"}
    rig.engine.status.flush()
    assert rig.engine.status.row(KEY)["last_step"]["text"] == \
        "you approved aaaaaaa: no agent here to tell"
    # One started later has its own instruction; approving again tells it.
    rig.start("a1")
    await rig.step()
    assert rig.sent == []
    assert (await rig.approve(source="cli"))["already"] is True
    assert len(rig.sent) == 1 and len(rig.texts()) == 2


# --- who ---


async def test_with_several_the_one_that_last_reported_else_the_oldest():
    rig = Rig(None, "a1", "a2")
    await rig.approve()
    assert rig.sent[-1][0] == "a1"
    rig.head(NEXT)
    await rig.methods.status_report({"caller": "tok-a2", "note": "ready for you",
                                     "needs_user": True})
    await rig.approve()
    assert rig.sent[-1][0] == "a2" and len(rig.sent) == 2


# --- the head moved ---


async def test_a_head_that_moved_before_delivery_is_not_told_as_current():
    rig = Rig()
    rig.start("a1", "running")
    await rig.approve()
    rig.counts[(HEAD, NEXT)] = (2, 0, 0)
    rig.head(NEXT)
    rig.status("a1", "waiting")
    await rig.step()
    await rig.step()
    assert rig.sent == [] and rig.delivery()["state"] == "moved"
    assert rig.texts()[-1] == ("agent a1 was not told you approved aaaaaaa: the PR's head "
                               "is bbbbbbb now, approve that one")
    # The new head approved: told.
    await rig.approve()
    assert len(rig.sent) == 1 and NEXT in rig.sent[0][1] and HEAD not in rig.sent[0][1]


async def test_a_clean_merge_of_the_base_keeps_the_approval_and_says_so():
    rig = Rig()
    rig.start("a1", "running")
    await rig.approve()
    rig.counts[(HEAD, NEXT)] = (0, 1, 0)
    rig.head(NEXT)
    rig.status("a1", "waiting")
    await rig.step()
    [(_, text)] = rig.sent
    assert HEAD in text and NEXT in text and "clean merges of the base" in text


async def test_a_pr_merged_before_delivery_is_not_told():
    rig = Rig()
    rig.start("a1", "running")
    await rig.approve()
    rig.head(HEAD, state="MERGED")
    rig.status("a1", "waiting")
    await rig.step()
    assert rig.sent == [] and rig.delivery()["state"] == "closed"


# --- the agent's own, and taken back ---


async def test_what_the_agent_recorded_is_not_echoed():
    rig = Rig(None, "a1")
    await rig.methods.owner_approve({"caller": "tok-a1"})
    await rig.settle()
    await rig.step()
    assert rig.sent == []
    # Home after it, the same head: it knows.
    assert (await rig.approve())["already"] is True
    assert rig.sent == [] and len(rig.texts()) == 1


async def test_the_agent_recording_a_waiting_approval_settles_it():
    rig = Rig()
    rig.start("a1", "running")
    await rig.approve()
    assert (await rig.methods.owner_approve({"caller": "tok-a1"}))["already"] is True
    rig.status("a1", "waiting")
    await rig.step()
    assert rig.sent == [] and rig.delivery()["state"] == "sent"


async def test_a_revoke_is_told_to_the_agent_that_was_told():
    rig = Rig(None, "a1", "a2")
    await rig.approve()
    rig.status("a1", "running")
    await rig.revoke()
    assert len(rig.sent) == 1
    rig.status("a1", "waiting")
    await rig.step()
    agent, text = rig.sent[-1]
    assert agent == "a1" and "took back" in text and HEAD in text and "PR #7" in text
    assert rig.texts()[-2:] == ["you took back your approval of aaaaaaa",
                                "agent a1 was told you took back your approval of aaaaaaa"]
    await rig.step()
    assert len(rig.sent) == 2 and rig.engine.overlay.owner_revokes == {}


async def test_a_revoke_of_what_the_agent_recorded_is_told_too():
    rig = Rig(None, "a1")
    await rig.methods.owner_approve({"caller": "tok-a1"})
    await rig.revoke()
    assert len(rig.sent) == 1 and "took back" in rig.sent[0][1]


async def test_a_revoke_before_delivery_tells_nothing():
    rig = Rig()
    rig.start("a1", "running")
    await rig.approve()
    await rig.revoke()
    rig.status("a1", "waiting")
    await rig.step()
    assert rig.sent == []


async def test_a_revoke_while_the_approval_is_typed_follows_it():
    rig = Rig(None, "a1")
    typing, go = asyncio.Event(), asyncio.Event()
    record = rig.engine.send_agent_input

    async def slow(*args, **kw):
        typing.set()
        await go.wait()
        await record(*args, **kw)

    rig.engine.send_agent_input = slow
    approved = asyncio.ensure_future(rig.approve())
    await typing.wait()
    await rig.methods.owner_approval_revoke({"key": KEY, "undo": True})
    go.set()
    await approved
    await rig.step()
    assert [("took back" in t) for _, t in rig.sent] == [False, True]


async def test_an_undo_says_which_approval_stands():
    rig = Rig(None, "a1")
    await rig.approve()
    rig.head(NEXT)
    await rig.approve()
    await rig.revoke(undo=True)
    assert len(rig.sent) == 3
    assert f"approval of {HEAD} stands" in rig.sent[-1][1]


async def test_approving_again_drops_a_revoke_not_told_yet():
    rig = Rig(None, "a1")
    await rig.approve()
    rig.status("a1", "running")
    await rig.revoke()
    await rig.approve()
    rig.status("a1", "waiting")
    await rig.step()
    assert len(rig.sent) == 2 and "took back" not in rig.sent[-1][1]


# --- the off switch ---


async def test_the_config_turns_it_off(tmp_path):
    assert Config().inbox.approvals_to_agent is True
    (tmp_path / ".lazyagent.toml").write_text("[inbox]\napprovals_to_agent = false\n")
    assert load_config(tmp_path).inbox.approvals_to_agent is False
    rig = Rig(Config(inbox=InboxConfig(approvals_to_agent=False)), "a1")
    out = await rig.approve()
    await rig.step()
    await rig.revoke()
    assert rig.sent == [] and out["delivery"]["state"] == "off"
    assert rig.texts() == ["you approved aaaaaaa", "you took back your approval of aaaaaaa"]


async def test_the_message_is_explained_to_agents_and_names_no_steps_of_a_flow():
    from importlib.resources import files

    from lazyagent.worker_prompt import DEFAULT_WORKER_PREAMBLE

    skill = (files("lazyagent.prompts") / "templates" / "skill.md").read_text()
    for text in (DEFAULT_WORKER_PREAMBLE, skill):
        flat = " ".join(text.split())
        assert '"Owner approval: PR #' in flat and "your instructions" in flat


# --- other letters in the same batch ---


async def _slow_last_look(rig: Rig):
    """The approval waits with another letter, and its last look is on."""
    rig.start("a1", "running")
    await rig.approve()
    mailbox = rig.engine.first_responder.mailbox
    told: list[str] = []
    mailbox.post((FEAT, "a1"), "other work", tag="other", on_sent=lambda: told.append("other"))
    reading, read = asyncio.Event(), asyncio.Event()

    async def slow(path, *, refresh=False):
        reading.set()
        await read.wait()
        return rig.engine.worktree_service.pr_info(path)

    rig.engine.worktree_service.ensure_pr_info = slow
    rig.status("a1", "waiting")
    await rig.step()
    assert reading.is_set() and rig.sent == [] and mailbox.pending("other")
    return mailbox, read, told


async def test_the_last_look_keeps_the_other_letters_and_their_order():
    rig = Rig()
    _, read, told = await _slow_last_look(rig)
    read.set()
    await rig.settle()
    [(_, text)] = rig.sent
    first, second = text.split("\n")
    assert first.startswith("Owner approval: ") and second == "other work"
    assert told == ["other"] and rig.delivery()["state"] == "sent"


async def test_an_approval_that_fell_does_not_take_the_other_letters_with_it():
    rig = Rig()
    _, read, told = await _slow_last_look(rig)
    rig.head(NEXT)
    rig.counts[(HEAD, NEXT)] = (1, 0, 0)
    read.set()
    await rig.settle()
    assert rig.sent == [("a1", "other work")] and told == ["other"]
    assert rig.delivery()["state"] == "moved"


@pytest.mark.parametrize("status", ["waiting", "running"])
async def test_a_letter_dropped_during_the_last_look_is_not_typed(status):
    rig = Rig()
    mailbox, read, told = await _slow_last_look(rig)
    mailbox.drop("other")
    # "running": a turn started meanwhile, so the batch goes back to wait.
    rig.status("a1", status)
    read.set()
    await rig.settle()
    rig.status("a1", "waiting")
    await rig.step()
    [(_, text)] = rig.sent
    assert text.startswith("Owner approval: ") and "other work" not in text
    assert told == []
