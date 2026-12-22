"""Notices the engine types into an agent's terminal, never over a person.

The engine wakes the orchestrator and answers workers by typing a line and
pressing Enter (:class:`~lazyagent.engine.claims.Claims`,
:class:`~lazyagent.engine.orchestrator.Mailbox`). The terminal is shared with
a person: text at the prompt would be submitted with the line. So every such
notice comes through here:

- :meth:`Notices.deliver` types it only when the prompt is free
  (:meth:`~lazyagent.engine.session.TerminalSession.input_block`: no key in
  the last seconds, nothing unsent at the prompt). Check and paste happen in
  one event-loop step; a key that arrives while the line is being submitted
  waits until the Enter has gone (``TerminalSession.send_input``).
- A notice that cannot go stays with its sender, who keeps it until it does:
  nothing is lost, and nothing is sent twice. While one waits, a timer retries
  every :data:`RETRY` seconds, so it does not wait for a status change (a
  cleared draft makes none).
- One blocked for :data:`VISIBLE_AFTER` seconds shows as a ``notice_waiting``
  item on its work item, which goes once it is delivered. Holds lapse on their
  own clock either way (``Claims.check``).

What a person sends on purpose (``send_agent_input``, Send anyway) is not
held back: that is also the way out of a false "there is a draft".
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from lazyagent.engine.actionables import Item, Kind, Snapshot, register_kind
from lazyagent.engine.registry import ORCHESTRATOR_KEY

if TYPE_CHECKING:
    from lazyagent.engine.engine import Engine

Slot = tuple[str, str]

RETRY = 2.0
VISIBLE_AFTER = 60.0
# Retries with no sender asking for the slot before its block is forgotten:
# its notice was dropped, or its agent went back to work and the sender waits
# for its turn to end. More than the longest a send takes.
_FORGET_AFTER = 3

NOTICE_WAITING = register_kind(
    Kind("notice_waiting", "round", "Notice waiting", 5, passable=False)
)
_WHY = {"draft": "unsent text at its prompt", "keys": "someone is typing at its prompt"}


@dataclass
class _Block:
    reason: str
    since: float
    keys: tuple[str, ...]
    last_round: int
    shown: bool = False


class Notices:
    """See the module docstring."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._blocks: dict[Slot, _Block] = {}
        self._round = 0
        self._timer: asyncio.TimerHandle | None = None
        engine.actionables.add_detector(self.items)

    def why(self, slot: Slot) -> str:
        """Why a notice to ``slot`` would wait now, in words; "" when it
        would not."""
        reason = self._reason(slot)
        return _WHY[reason] if reason else ""

    def _reason(self, slot: Slot) -> str | None:
        session = self._engine.get_session(*slot)
        if session is None or not session.running:
            return None  # the send says so, or the sender sees it gone
        reason = session.input_block()
        return reason if isinstance(reason, str) else None

    def blocked(self, slot: Slot, keys: Iterable[str] = ()) -> bool:
        """Whether a notice to ``slot`` has to wait; if so, remember it
        (``keys``: the work items it is about) and arm the retry."""
        reason = self._reason(slot)
        if reason is None:
            return False
        block = self._blocks.get(slot)
        if block is None:
            now = self._engine.status.clock()
            block = self._blocks[slot] = _Block(reason, now, tuple(keys), self._round)
        else:
            block.reason, block.keys, block.last_round = reason, tuple(keys), self._round
        self._arm()
        return True

    async def deliver(self, slot: Slot, text: str, keys: Iterable[str] = ()) -> bool:
        """Type ``text`` and submit it if the prompt is free; False if it has
        to wait. No await before the paste: nothing can come between the
        check and it."""
        if self.blocked(slot, keys):
            return False
        await self._engine.send_agent_input(slot[0], slot[1], text)
        self.delivered(slot)
        return True

    def delivered(self, slot: Slot) -> None:
        block = self._blocks.pop(slot, None)
        if block is not None and block.shown:
            self._engine.status.mark_dirty()

    def stop(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _arm(self) -> None:
        if self._timer is not None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # a sync test: the next status pass retries
            return
        self._timer = loop.call_later(RETRY, self.retry)

    def retry(self) -> None:
        """Try again what waits, and say what has been waiting for long."""
        self._timer = None
        self._round += 1
        engine = self._engine
        engine.claims.retry()
        engine.first_responder.mailbox.flush()
        now = engine.status.clock()
        for slot, block in list(self._blocks.items()):
            if self._round - block.last_round > _FORGET_AFTER:
                self.delivered(slot)
            elif not block.shown and now - block.since >= VISIBLE_AFTER:
                block.shown = True
                engine.status.mark_dirty()
        if self._blocks:
            self._arm()

    def items(self, snap: Snapshot) -> Iterable[Item]:
        engine = self._engine
        now = engine.status.clock()
        for slot, block in self._blocks.items():
            if now - block.since < VISIBLE_AFTER:
                continue
            path, agent_id = slot
            orchestrator = path == ORCHESTRATOR_KEY
            keys: tuple[str | None, ...] = block.keys
            if not keys:
                own = None if orchestrator else engine.status.key_of(path)
                keys = (own,)
            who = "the orchestrator" if orchestrator else f"agent {agent_id}"
            since = time.strftime("%H:%M", time.localtime(block.since))
            for key in keys:
                yield Item(
                    f"{NOTICE_WAITING.name}:{path}/{agent_id}/{key or ''}",
                    NOTICE_WAITING.name,
                    "notice waits on the prompt",
                    label="Orchestrator" if orchestrator else agent_id,
                    detail=(
                        f"A notice for {who} waits since {since}: {_WHY[block.reason]}. "
                        "It goes once that is sent or cleared (Ctrl-U clears a line)."
                    ),
                    work_item=key,
                    worktree_path=None if orchestrator else path,
                    agent_id=agent_id,
                    since=block.since,
                    # An answer may be what waits, on a closed row too.
                    asks=True,
                )
