"""Engine notices never mix with what a person has typed at an agent's prompt
(engine/notices.py). The screens are real Claude Code 2.1.318 output; the
agents are fakes: nothing here reaches a real agent."""

from __future__ import annotations

import asyncio
import time

import pytest

import lazyagent.engine.notices as notices_mod
import lazyagent.engine.session as session_mod
from lazyagent.agent_prompt import DRAFT, EMPTY, read_claude_prompt
from lazyagent.engine.methods import EngineMethods
from lazyagent.engine.registry import ORCHESTRATOR_KEY
from lazyagent.engine.session import AgentSession, typed_after
from lazyagent.models import AgentState, AgentStatus
from tests.engine.fakes import _fake_start, add_session, make_engine, worktree

pytestmark = pytest.mark.asyncio

NOW = 1_700_000_000.0
FEAT = "/tmp/repo-feat"
KEY = "repo:feat"

RULE = "\x1b[38;5;244m" + "─" * 80
NAMED_RULE = "\x1b[38;5;244m" + "─" * 70 + " iso-a1 ─"
ERASE = "\x1b[2J\x1b[H"


def box(line: str, *more: str, top: str = RULE) -> str:
    """The input box as Claude Code draws it."""
    rows = [f"{top}\r\n\x1b[39m❯ {line}\x1b[K"]
    rows += [f"\r\n  {m}\x1b[K" for m in more]
    rows.append(f"\r\n{RULE}\r\n\x1b[39m  ⏵⏵ auto mode on (shift+tab to cycle)")
    return ERASE + "\x1b[1B" + "".join(rows)


EMPTY_BOX = box("\x1b[7m \x1b[27m")
# After a turn, and the opening hint: the cursor on the first letter, the rest faint.
SUGGESTION = box("\x1b[7mr\x1b[27m\x1b[2mun the tests\x1b[22m")
HINT = box('\x1b[7mT\x1b[27m\x1b[2mry\x1b[7G"create\x1b[15Ga\x1b[17Gutil\x1b[22m')
DRAFT_BOX = box("half draft\x1b[7m \x1b[27m")


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> float:
        return self.now


class Tui:
    """A real AgentSession with no process: what it would have typed, and a
    screen to draw on."""

    def __init__(self, engine, path: str, agent_id: str, reader=read_claude_prompt) -> None:
        self.session = AgentSession(
            "true", worktree_path=path, agent_id=agent_id, prompt_reader=reader, rows=24, cols=100,
        )
        _fake_start(self.session)
        self.session.status = AgentStatus.WAITING
        add_session(engine, self.session)

    def draw(self, screen: str) -> None:
        self.session._on_chunk(screen.encode())

    def key(self, data: str, *, typed_ago: float = 60.0) -> None:
        """A key from a client, ``typed_ago`` seconds ago."""
        self.session.write(data)
        self.session.last_key_at = time.monotonic() - typed_ago

    def typed(self) -> list:
        queue = self.session._emulator.recv_queue
        out = []
        while not queue.empty():
            out.append(queue.get_nowait()[1])
        return out


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(session_mod, "SUBMIT_ACK_TIMEOUT", 0.01)
    monkeypatch.setattr(session_mod, "SUBMIT_SETTLE_DELAY", 0.0)
    monkeypatch.setattr(notices_mod, "RETRY", 0.01)


def _engine():
    engine = make_engine([worktree("/tmp/repo"), worktree(FEAT, "feat", is_main=False)])
    engine.status.clock = Clock()
    return engine


def _state(engine, path, agent_id, status):
    engine.registry.states.setdefault(path, {})[agent_id] = AgentState(
        status=AgentStatus(status), agent_id=agent_id
    )


def _orchestrator(engine) -> Tui:
    tui = Tui(engine, ORCHESTRATOR_KEY, "")
    _state(engine, ORCHESTRATOR_KEY, "", "waiting")
    return tui


def _worker(engine) -> Tui:
    tui = Tui(engine, FEAT, "a1")
    _state(engine, FEAT, "a1", "waiting")
    return tui


async def _settle(rounds: int = 8) -> None:
    for _ in range(rounds):
        await asyncio.sleep(0.015)


def _pass(engine) -> None:
    """A status pass: what makes the claims and the mailbox try."""
    engine.status.flush()


def _notice_items(engine) -> list:
    engine.status.flush()
    return [i for i in engine.actionables.list()["items"] if i["kind"] == "notice_waiting"]


# --- Reading the real prompt ---


@pytest.mark.parametrize(
    "screen, want",
    [
        (EMPTY_BOX, EMPTY),
        (SUGGESTION, EMPTY),
        (HINT, EMPTY),
        (DRAFT_BOX, DRAFT),
        # The reported case: one stray letter.
        (box("n\x1b[7m \x1b[27m"), DRAFT),
        # The cursor moved back onto the only letter, or into the text.
        (box("\x1b[7mn\x1b[27m"), DRAFT),
        (box("\x1b[7mh\x1b[27malf"), DRAFT),
        # A second line, the first one empty.
        (box("", "line two"), DRAFT),
        # Pasted text and a slash command.
        (box("[Pasted text #1 +30 lines]"), DRAFT),
        (box("\x1b[38;2;175;215;255m/mo\x1b[39m"), DRAFT),
        # The session's name on the rule.
        (box("\x1b[7m \x1b[27m", top=NAMED_RULE), EMPTY),
        (box("half", top=NAMED_RULE), DRAFT),
    ],
)
async def test_reading_the_claude_prompt(screen, want):
    engine = _engine()
    tui = Tui(engine, FEAT, "a1")
    tui.draw(screen)
    tui.session.flush()
    assert read_claude_prompt(tui.session.screen) == want


@pytest.mark.parametrize(
    "screen",
    [
        # A permission dialog also has the marker: not the input box.
        ERASE + "Do you want to proceed?\r\n❯ 1. Yes\r\n  2. No\r\n",
        ERASE + "just some output\r\n",
        # Marker and top rule, no bottom rule: mid-redraw.
        ERASE + f"\x1b[1B{RULE}\r\n\x1b[39m❯ half",
    ],
)
async def test_no_input_box_on_the_screen_is_unknown(screen):
    engine = _engine()
    tui = Tui(engine, FEAT, "a1")
    tui.draw(screen)
    tui.session.flush()
    assert read_claude_prompt(tui.session.screen) is None


# --- The orchestrator's wake (the reported path) ---


async def test_empty_prompt_the_wake_is_typed_and_submitted():
    engine = _engine()
    tui = _orchestrator(engine)
    tui.draw(EMPTY_BOX)
    engine.claims.claim(KEY, by="user")
    _pass(engine)
    await _settle()
    assert tui.typed()[-1] == session_mod.SUBMIT_KEY
    assert not engine.claims._wakes


async def test_a_suggestion_does_not_hold_the_wake():
    engine = _engine()
    tui = _orchestrator(engine)
    tui.draw(SUGGESTION)
    engine.claims.claim(KEY, by="user")
    _pass(engine)
    await _settle()
    assert session_mod.SUBMIT_KEY in tui.typed()


async def test_a_draft_holds_the_wake_then_it_goes_once():
    engine = _engine()
    tui = _orchestrator(engine)
    tui.draw(DRAFT_BOX)
    engine.claims.claim(KEY, by="user")
    _pass(engine)
    await _settle()
    assert tui.typed() == []  # not one byte over the draft
    assert engine.claims._wakes

    tui.draw(EMPTY_BOX)  # the person cleared it: no status change, the timer retries
    await _settle()
    typed = tui.typed()
    assert typed.count(session_mod.SUBMIT_KEY) == 1
    assert "passed to you" in typed[0]
    assert not engine.claims._wakes

    _pass(engine)
    await _settle()
    assert tui.typed() == []


async def test_recent_keystrokes_hold_the_wake_even_with_an_empty_screen():
    engine = _engine()
    tui = _orchestrator(engine)
    tui.draw(EMPTY_BOX)
    tui.session.write("n")  # the echo is not on the screen yet
    tui.typed()
    engine.claims.claim(KEY, by="user")
    _pass(engine)
    await _settle()
    assert tui.typed() == []
    assert engine.claims._wakes

    tui.session.last_key_at = time.monotonic() - session_mod.KEY_QUIET_SECONDS - 1
    await _settle()
    assert session_mod.SUBMIT_KEY in tui.typed()


async def test_mouse_and_focus_reports_are_not_keystrokes():
    engine = _engine()
    tui = _orchestrator(engine)
    tui.draw(EMPTY_BOX)
    for report in ("\x1b[<65;10;10M", "\x1b[I", "\x1b[O", b"\x1b[12;3R", "\x1b[?62;c",
                   "\x1b]11;rgb:0000/0000/0000\x1b\\", "\x1b]10;?\x07", "\x1bP1$r0m\x1b\\"):
        tui.session.write(report)
    assert tui.session.last_key_at is None
    assert tui.session.input_block() is None


async def test_blocked_for_long_shows_and_the_hold_still_times_out():
    engine = _engine()
    tui = _orchestrator(engine)
    worker = _worker(engine)
    worker.draw(EMPTY_BOX)
    tui.draw(DRAFT_BOX)
    clock = engine.status.clock
    _pass(engine)
    engine.claims.hold(KEY, ttl_s=600, note="verify", by="engine", wake="agent finished")
    _pass(engine)
    await _settle()
    assert engine.claims._wakes  # it does wait
    assert tui.typed() == []
    assert _notice_items(engine) == []  # not at once: it only waits

    clock.now += notices_mod.VISIBLE_AFTER + 1
    await _settle()
    _pass(engine)
    [item] = _notice_items(engine)
    assert item["work_item"] == KEY
    assert "unsent text" in item["detail"]
    row = next(r for r in engine.status.list(include_done=True)["rows"] if r["key"] == KEY)
    assert any(i["kind"] == "notice_waiting" for i in row["needs_you"]["items"])

    # The hold's own timeout: to the user, the draft untouched.
    clock.now += 700
    _pass(engine)
    assert engine.claims.holds == {}
    assert KEY in engine.claims.returned
    await _settle()
    assert tui.typed() == []
    assert not engine.claims._wakes
    for _ in range(notices_mod._FORGET_AFTER + 2):
        await _settle(1)
        engine.notices.retry()
    _pass(engine)
    assert _notice_items(engine) == []


async def test_the_item_goes_once_the_notice_is_delivered():
    engine = _engine()
    tui = _orchestrator(engine)
    tui.draw(DRAFT_BOX)
    engine.claims.claim(KEY, by="user")
    _pass(engine)
    engine.status.clock.now += notices_mod.VISIBLE_AFTER + 1
    await _settle()
    _pass(engine)
    assert _notice_items(engine)

    tui.draw(EMPTY_BOX)
    await _settle()
    _pass(engine)
    assert _notice_items(engine) == []
    assert session_mod.SUBMIT_KEY in tui.typed()


async def test_a_draft_typed_between_the_pass_and_the_send_holds_it():
    """The pass checks, then a task sends: the send checks again."""
    engine = _engine()
    tui = _orchestrator(engine)
    tui.draw(EMPTY_BOX)
    engine.claims.claim(KEY, by="user")
    _pass(engine)  # spawned, not run yet
    tui.draw(DRAFT_BOX)
    await _settle(2)
    assert tui.typed() == []
    assert engine.claims._wakes


async def test_a_key_during_the_submit_lands_after_the_enter(monkeypatch):
    """What is left of the race: it cannot join the line being submitted."""
    monkeypatch.setattr(session_mod, "SUBMIT_ACK_TIMEOUT", 0.05)
    engine = _engine()
    tui = _worker(engine)
    tui.draw(EMPTY_BOX)
    send = asyncio.ensure_future(tui.session.send_input("notice", submit=True))
    await asyncio.sleep(0.01)  # pasted, waiting for the ack
    tui.session.write("n")
    await send
    typed = tui.typed()
    assert typed[-2:] == [session_mod.SUBMIT_KEY, "n"]
    assert "notice" in typed[0]
    assert tui.session.last_key_at is not None
    assert tui.session.typed_unsent == 1


# --- The mailbox: every other path ---


async def test_a_letter_waits_for_the_draft_and_goes_once():
    engine = _engine()
    tui = _worker(engine)
    tui.draw(DRAFT_BOX)
    mailbox = engine.first_responder.mailbox
    sent = []
    mailbox.post((FEAT, "a1"), "Decision d1: A", tag="answer:d1", on_sent=lambda: sent.append(1))
    mailbox.flush()
    await _settle()
    assert tui.typed() == []
    assert mailbox.pending("answer:d1")
    assert not mailbox.ready((FEAT, "a1"))
    assert sent == []

    tui.draw(EMPTY_BOX)
    await _settle()
    typed = tui.typed()
    assert "Decision d1: A" in typed[0]
    assert typed.count(session_mod.SUBMIT_KEY) == 1
    assert sent == [1]
    assert not mailbox.pending("answer:d1")


async def test_a_draft_typed_after_the_flush_puts_the_letter_back():
    engine = _engine()
    tui = _worker(engine)
    tui.draw(EMPTY_BOX)
    mailbox = engine.first_responder.mailbox
    sent = []
    mailbox.post((FEAT, "a1"), "line", tag="t", on_sent=lambda: sent.append(1))
    mailbox.flush()
    tui.draw(DRAFT_BOX)
    await _settle(2)
    assert tui.typed() == []
    assert mailbox.has("t") and sent == []


async def test_a_letter_to_the_orchestrator_about_a_brief_names_its_row():
    engine = _engine()
    tui = _orchestrator(engine)
    tui.draw(DRAFT_BOX)
    mailbox = engine.first_responder.mailbox
    mailbox.post((ORCHESTRATOR_KEY, ""), "Item x: decision d1.", tag="wake:d1", key=KEY)
    mailbox.flush()
    engine.status.clock.now += notices_mod.VISIBLE_AFTER + 1
    _pass(engine)
    [item] = _notice_items(engine)
    assert (item["work_item"], item["label"]) == (KEY, "Orchestrator")


async def test_a_letter_with_no_row_shows_on_the_workers_row():
    engine = _engine()
    tui = _worker(engine)
    tui.draw(DRAFT_BOX)
    _pass(engine)
    mailbox = engine.first_responder.mailbox
    mailbox.post((FEAT, "a1"), "line")
    mailbox.flush()
    engine.status.clock.now += notices_mod.VISIBLE_AFTER + 1
    _pass(engine)
    [item] = _notice_items(engine)
    assert (item["work_item"], item["worktree_path"], item["agent_id"]) == (KEY, FEAT, "a1")


async def test_send_anyway_is_the_way_out():
    engine = _engine()
    tui = _worker(engine)
    tui.draw(DRAFT_BOX)
    mailbox = engine.first_responder.mailbox
    mailbox.post((FEAT, "a1"), "line", tag="t")
    mailbox.flush()
    assert tui.typed() == []
    assert mailbox.send_now((FEAT, "a1"))
    await _settle()
    assert "line" in tui.typed()[0]


async def test_delegation_says_what_holds_its_letter():
    engine = _engine()
    tui = _worker(engine)
    tui.draw(DRAFT_BOX)
    assert engine.notices.why((FEAT, "a1")) == "unsent text at its prompt"
    tui.draw(EMPTY_BOX)
    assert engine.notices.why((FEAT, "a1")) == ""


# --- Autodelegate: its brief is not doubled while it waits ---


async def test_a_brief_still_waiting_is_not_a_failed_attempt():
    """The item goes away and comes back while the brief waits on a draft: it
    has not been read, so no second brief."""
    from lazyagent.engine.autodelegate import _letter_tag

    engine = _engine()
    tui = _worker(engine)
    tui.draw(DRAFT_BOX)
    auto = engine.autodelegate
    slot = (KEY, "conflict")
    attempt = {"count": 0, "in_flight": False, "agent": None, "tries": [], "briefed": False}
    assert await auto._to_owner(FEAT, "brief 1", attempt, _letter_tag(slot)) == "sent to agent a1"
    mailbox = engine.first_responder.mailbox
    assert mailbox.pending(_letter_tag(slot))

    attempt.update(count=1, in_flight=True, left=True)
    auto.attempts[slot] = attempt
    rows = {KEY: {"key": KEY, "worktree_path": FEAT, "branch": "feat", "agents": []}}
    item = {"id": "c", "kind": "conflict", "work_item": KEY, "state": "conflict"}
    engine.config.inbox.auto_delegate = ["conflict"]
    auto.check(rows, [item], NOW)
    await _settle(2)
    assert attempt["in_flight"] is True and attempt["count"] == 1
    assert len([x for x in mailbox._letters if x.tag == _letter_tag(slot)]) == 1

    # And a later brief for the item replaces it, never joins it.
    await auto._to_owner(FEAT, "brief 2", attempt, _letter_tag(slot))
    assert [x.text for x in mailbox._letters if x.tag == _letter_tag(slot)] == ["brief 2"]


# --- Explicit sends stay as they are, and say so ---


async def test_an_explicit_send_goes_and_warns_of_the_draft():
    engine = _engine()
    tui = _worker(engine)
    tui.draw(DRAFT_BOX)
    result = await EngineMethods(engine).send_agent_input(
        {"worktree_path": FEAT, "text": "do this", "agent_id": "a1", "confirm": False}
    )
    assert "do this" in tui.typed()[0]
    assert any("unsent text" in w for w in result["warnings"])


async def test_an_explicit_send_to_an_empty_prompt_has_no_such_warning():
    engine = _engine()
    tui = _worker(engine)
    tui.draw(SUGGESTION)
    result = await EngineMethods(engine).send_agent_input(
        {"worktree_path": FEAT, "text": "do this", "agent_id": "a1", "confirm": False}
    )
    assert not any("unsent text" in w for w in result.get("warnings", ()))


# --- Providers with no reader: Codex, Gemini ---


async def test_with_no_reader_the_keys_say_whether_a_draft_is_there():
    engine = _engine()
    tui = Tui(engine, ORCHESTRATOR_KEY, "", reader=None)
    _state(engine, ORCHESTRATOR_KEY, "", "waiting")
    tui.draw("› Ask Codex to do anything\r\n")
    assert tui.session.input_block() is None  # keeps working with nothing typed

    tui.key("half")
    tui.typed()
    assert tui.session.input_block() == "draft"
    engine.claims.claim(KEY, by="user")
    _pass(engine)
    await _settle()
    assert tui.typed() == []

    tui.key("\r")  # sent: a turn would start, and later end
    tui.typed()
    await _settle()
    assert session_mod.SUBMIT_KEY in tui.typed()


async def test_a_key_answering_an_approval_is_not_a_draft():
    engine = _engine()
    tui = Tui(engine, FEAT, "a1", reader=None)
    tui.session.status = AgentStatus.WAITING_FOR_APPROVAL
    tui.key("y")
    assert tui.session.has_draft()
    tui.session._set_status(AgentStatus.RUNNING)
    assert not tui.session.has_draft()


async def test_an_unknown_claude_screen_falls_back_on_the_keys():
    engine = _engine()
    tui = _worker(engine)
    tui.draw(ERASE + "\x1b[1B! ls\r\n")  # bash mode: no ❯
    tui.key("!ls")
    assert tui.session.input_block() == "draft"


@pytest.mark.parametrize(
    "typed, keys, want",
    [
        (0, b"abc", 3),
        (3, b"\x7f", 2),
        (0, b"\x7f", 0),
        (3, b"\r", 0),
        (3, b"\x03", 0),
        (3, b"\x15", 0),
        (0, "ñandú".encode(), 5),
        (1, b"\x1b[A\x1b[D\x1bOP", 1),  # arrows and F1 add nothing
        (0, b"\x1b[200~many\rlines\x1b[201~", 1),  # a CR in a paste does not send it
        (0, b"\x1b[200~p\x1b[201~\r", 0),
    ],
)
async def test_what_the_keys_add_up_to(typed, keys, want):
    assert typed_after(typed, keys) == want


async def test_every_provider_with_a_prompt_reader_is_claude():
    from lazyagent.agent_providers import PROVIDERS

    assert PROVIDERS["claude"].prompt_reader is read_claude_prompt
    assert PROVIDERS["codex"].prompt_reader is None
    assert PROVIDERS["gemini"].prompt_reader is None
