"""The user's approval of a PR head, told to the work item's agent.

An approval given in Home or with ``lazyagent pr approve`` was only recorded
(owner_approvals.py): the agent whose next steps wait for it never heard. Now
it gets one line it can act on (:func:`approval_text`), and one more when the
user takes the approval back (:func:`revoke_text`).

- **How.** Through the first responder's mailbox, like a brief's answer: once
  the agent's turn is over, never mid-turn, never over a person's text at the
  prompt. ``delivery {state, agent_id, path, at}`` is kept with the record (the
  overlay), so a line not sent yet survives an engine restart. The timeline
  says when the agent was told.
- **Who.** One agent (:meth:`ApprovalDelivery._pick`): of those running in the
  item's worktree, the one whose ``status_report`` stands on the item (it handed
  the work over), else the oldest, as Delegate picks. None running: the
  restorable one, by the same rule (else the newest), once it runs again; if
  another agent runs there by then and that one does not, that other. A revoke
  goes to the agent that was told, by preference. No agent at all: a new one
  (below).
- **Waking it.** None running but the picked one restorable, when the approval
  is recorded or after an engine restart that ended the agent before it was
  told: the engine restores it (its last session, as ``restore_agents``) and
  the line follows once it is at its prompt. One try
  per approval, kept over an engine restart (``delivery.wake``); while the
  engine is restoring agents, right after that. It takes one spawn from the
  caps, the project's share included, as an auto-delegation spawn does; a
  full cap, or a restore that failed, leaves the approval ``gone`` with the
  reason (``delivery.not_restored``). The PR is read again first: a head that
  moved or a PR that ended restores nobody. An agent brought back otherwise
  is only told; one the user stopped is not restorable, so not woken. A
  revoke wakes only the agent that knew of the approval (it may have acted
  on it).
  ``[inbox] approvals_wake_agent = false``: it waits until someone restores it.
- **Starting one.** Neither running nor restorable when the approval is
  recorded (it was stopped, or its session ended): the engine starts a new
  agent in the worktree and tells it, by the same try, caps and last look.
  It is the CLI of the item's last agent and resumes that one's conversation
  when known (``overlay.last_agents``), with the notes that ended there; a
  full cap or a failed start leaves ``gone`` with the reason. An agent the
  user stops after the approval is not replaced. No worktree on disk, or
  waking off: ``none``.
- **Nobody will hear it** (:meth:`ApprovalDelivery.unheard`): ``none``, or
  ``gone`` with no try left. The row says so (``approval_unheard``) and Home
  offers "Start agent" (:meth:`ApprovalDelivery.start`): another try, the
  user's own, so outside the caps.
- **A head that moved.** The PR is read again right before the line is typed.
  When only clean merges of the base came after the approved commit (what
  ``pr.commits_after_owner_approval`` does not count either) the approval still
  holds, and the line names both commits. Otherwise it is not sent
  (``moved``), the timeline says so, and the new head waits for its own
  approval. A PR merged or closed by then: not sent (``closed``).
- **Not echoed.** What the agent recorded itself (``source: agent``) it knows;
  if it records a head whose line still waits, the line is dropped.
- **Off.** ``[inbox] approvals_to_agent = false``.
"""

from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING, Any

from lazyagent.agent_providers import ResumeMode

if TYPE_CHECKING:
    from lazyagent.engine.engine import Engine

log = logging.getLogger(__name__)

# Not told yet: waits for a turn to end, or for the agent to run again.
UNTOLD = ("waiting", "gone")
# An approval was recorded on a PR read this recently (s): not read again.
FRESH = 5.0

_WHERE = {"home": "in Home", "cli": "from the command line"}


def _cap_reason(refused: str) -> str:
    """Which cap is full, from a refusal worded for the agent that asked."""
    text = refused.removeprefix("spawn refused: ")
    head, sep, _ = text.partition("). ")
    return head + ")" if sep else text


def _name(d: dict[str, Any]) -> str:
    return f"agent {d['agent_id']}" if d["agent_id"] else "its agent"


def _pr(record: dict[str, Any]) -> str:
    return f"PR #{record['pr']} ({record['branch']})"


def approval_text(record: dict[str, Any], head: str | None = None) -> str:
    """The line for an approval; ``head``: the PR's, when clean merges of the
    base came after the approved commit."""
    text = (f"Owner approval: {_pr(record)} at {record['sha']}. The user approved this head "
            f"{_WHERE.get(record['source'], 'in lazyagent')}.")
    if head and head != record["sha"]:
        text += (f" The head is {head} now: only clean merges of the base since, so the "
                 "approval holds.")
    if record.get("note"):
        text += f" Their note: {record['note']}"
        if text[-1] not in ".!?…":
            text += "."
    return text + (
        " It is the user's own approval, as if said to you here, and is recorded already (do not "
        "call owner_approve): go on with what your instructions say to do once the user "
        "approves. It covers that head only, not later commits.")


def revoke_text(record: dict[str, Any], standing: dict[str, Any] | None = None) -> str:
    text = (f"Owner approval taken back: {_pr(record)} at {record['sha']}. The user took back "
            "their approval: do not go on with what waited for it. If you already acted on it, "
            "tell them what you did and ask before undoing it.")
    if standing is not None:
        text += f" Their earlier approval of {standing['sha']} stands."
    return text


class ApprovalDelivery:
    """See the module docstring."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        # The letters (mailbox tags) whose agent is being restored right now.
        self._waking: set[str] = set()

    @property
    def _approvals(self) -> dict[str, dict[str, Any]]:
        return self._engine.overlay.owner_approvals

    @property
    def _revokes(self) -> dict[str, dict[str, Any]]:
        """key → the revoke its agent was not told yet."""
        return self._engine.overlay.owner_revokes

    @property
    def enabled(self) -> bool:
        return self._engine.config.inbox.approvals_to_agent

    # --- Who gets it ---

    def _pick(self, key: str, path: str, prefer: str | None = None) -> tuple[str, bool] | None:
        """``(agent id, running)``, or None: no agent there, nor one to
        restore."""
        engine = self._engine
        report = engine.overlay.reports.get(key) or {}
        wanted = [a for a in (prefer, report.get("agent")) if a]
        live = [a for a in engine.worker_ids(path)
                if (s := engine.get_session(path, a)) is not None and s.running]
        manifest = engine.manifest
        back = [e.agent_id for e in (manifest.restorable.values() if manifest is not None
                                     else ()) if e.worktree_path == path]
        for ids, running, default in ((live, True, 0), (back, False, -1)):
            if ids:
                return next((a for a in wanted if a in ids), ids[default]), running
        return None

    # --- What owner_approvals.py calls ---

    def approved(self, record: dict[str, Any], path: str) -> str:
        """A home / cli approval was recorded: tell the agent. What its
        timeline entry adds, when the agent does not get it by itself."""
        self.forget(record["key"])
        if not self.enabled:
            record["delivery"] = {"state": "off", "agent_id": None, "at": None}
            return ""
        wakes = self._engine.config.inbox.approvals_wake_agent
        picked = self._pick(record["key"], path)
        if picked is None and not (wakes and os.path.isdir(path)):
            record["delivery"] = {"state": "none", "agent_id": None, "at": None}
            return f": {self.describe(record)}"
        agent_id, running = picked or (None, False)  # None: a new one
        record["delivery"] = {"state": "waiting" if running else "gone", "agent_id": agent_id,
                              "path": path, "at": None}
        if wakes:
            full = None if running else self._engine.spawn_caps.full(
                self._engine, self._engine.autodelegate.share(record["key"]))
            if full is None:
                # check() does it, and says so; running: if it ends untold.
                record["delivery"]["wake"] = True
                return ""
            record["delivery"]["not_restored"] = _cap_reason(full)
        return "" if running else f": {self.describe(record)}"

    def start(self, key: str, sha: Any) -> dict[str, Any]:
        """The user's "Start agent": one more try to have an agent hear the
        standing approval of ``sha``, whatever the caps say."""
        record = self._approvals.get(key)
        if record is None or record["sha"] != sha:
            raise ValueError(f"{key} has no approval of yours at that head")
        path = self._engine.status.path_of(key)
        if path is None or not os.path.isdir(path):
            raise ValueError(f"{key} has no worktree to start an agent in")
        if not self.enabled:
            raise ValueError("[inbox] approvals_to_agent is off: no agent is told")
        d = record.get("delivery")
        if d is not None and self.unheard(record) is not None:
            # One started for this that ended untold: its conversation may be
            # what cannot be resumed.
            record["delivery"] = {"state": "gone", "agent_id": None, "path": path, "at": None,
                                  "wake": "user", "fresh": "started" in d}
            self._engine.overlay.changed()
            self._engine.status.mark_dirty()
        self.flush()
        return record

    def known(self, record: dict[str, Any], agent_id: str | None) -> None:
        """The agent says the user approved this head: it needs no line."""
        d = record.get("delivery")
        if d is not None and d["state"] in UNTOLD:
            d.update(state="sent", agent_id=agent_id, at=self._engine.status.clock())
            self._engine.first_responder.mailbox.drop(f"approval:{record['key']}")

    def forget(self, key: str) -> None:
        """A newer word on ``key``: what still waits to be typed is stale."""
        for tag in (f"approval:{key}", f"approval-revoke:{key}"):
            self._engine.first_responder.mailbox.drop(tag)
        self._revokes.pop(key, None)

    def revoked(self, record: dict[str, Any], standing: dict[str, Any] | None) -> None:
        """``record`` was taken back: tell the agent, if it knew of it."""
        # Read by _told: a line being typed right now arrives all the same.
        record["revoked"] = {"standing": standing}
        self.forget(record["key"])
        told = (record.get("delivery") or {}).get("state") == "sent"
        if told or record["source"] == "agent":
            self._revoke(record)
        self.flush()

    def _revoke(self, record: dict[str, Any]) -> None:
        key = record["key"]
        path = self._engine.status.path_of(key)
        knew = (record.get("delivery") or {}).get("agent_id") or record.get("agent_id")
        picked = self._pick(key, path, knew) if self.enabled and path is not None else None
        if picked is None:
            return
        entry = {k: record.get(k) for k in ("key", "branch", "pr", "sha", "at", "source")}
        entry["standing"] = record["revoked"]["standing"]
        entry["delivery"] = {"state": "waiting" if picked[1] else "gone", "agent_id": picked[0],
                             "path": path, "at": None}
        if picked[0] == knew and self._engine.config.inbox.approvals_wake_agent:
            entry["delivery"]["wake"] = True
        self._revokes[key] = entry
        self._engine.overlay.changed()

    # --- Delivery ---

    def flush(self) -> None:
        self.check(self._engine.status.clock())

    def check(self, now: float) -> None:
        """On each status pass (and after a gesture): post what waits, to an
        agent that runs."""
        engine = self._engine
        mailbox = engine.first_responder.mailbox
        posted = False
        for store, tag in ((self._approvals, "approval"), (self._revokes, "approval-revoke")):
            for key, record in list(store.items()):
                d = record.get("delivery")
                if d is None or d["state"] not in UNTOLD:
                    continue
                name = f"{tag}:{key}"
                if not self.enabled:
                    mailbox.drop(name)
                    self._end(store, record, "off")
                    continue
                path = engine.status.path_of(key)
                if path is None or self._stale(store, record, path):
                    continue
                if mailbox.pending(name) or name in self._waking:
                    continue
                # An engine bringing agents back: wait for the right one.
                picked = None if engine._restoring else self._pick(key, path, d["agent_id"])
                if picked is None or not picked[1]:
                    if d["state"] != "gone":
                        d["state"] = "gone"
                        engine.overlay.changed()
                    # Kept until it can be tried: an engine that is stopping
                    # sees its agents gone before they are restorable.
                    if not engine._restoring and self._wakes(d, picked):
                        by_user = d.pop("wake") == "user"
                        engine.overlay.changed()  # the one try is taken
                        self._waking.add(name)
                        engine._spawn(self._wake(store, record, name, by_user))
                    continue
                self._post(store, record, name, (path, picked[0]))
                posted = True
        if posted:
            mailbox.flush()

    @staticmethod
    def _wakes(d: dict[str, Any], picked: tuple[str, bool] | None) -> bool:
        """Whether the try ``d`` has left is for ``picked`` (None: nobody is
        there): its own agent, or whoever there is when it names none."""
        return bool(d.get("wake")) and (
            d["agent_id"] is None or picked is not None and picked[0] == d["agent_id"])

    def _post(self, store: dict[str, dict[str, Any]], record: dict[str, Any], tag: str,
              slot: tuple[str, str]) -> None:
        engine = self._engine
        d = record["delivery"]
        if (d["state"], d.get("path"), d["agent_id"]) != ("waiting", *slot):
            d.update(state="waiting", path=slot[0], agent_id=slot[1])
            d.pop("not_restored", None)
            engine.overlay.changed()

        async def before() -> str | None:
            return await self._last_look(store, record)

        def gone() -> None:
            d["state"] = "gone"
            engine.overlay.changed()

        engine.first_responder.mailbox.post(
            slot, "", tag=tag, key=record["key"], before=before,
            on_sent=lambda: self._told(store, record), on_gone=gone)

    async def _wake(self, store: dict[str, dict[str, Any]], record: dict[str, Any],
                    name: str, by_user: bool = False) -> None:
        """Restore the agent ``record`` waits for, or start one; its line
        then goes the usual way."""
        try:
            why = await self._restore(store, record, by_user)
        except (ValueError, OSError) as e:
            why = _cap_reason(str(e)) or type(e).__name__
        finally:
            self._waking.discard(name)
        engine = self._engine
        if why:
            d = record["delivery"]
            what = f"agent {d['agent_id']} not restored" if d["agent_id"] else "no agent started"
            log.info("%s for %s: %s", what, name, why)
            d["not_restored"] = why
            engine.overlay.add(record["key"], "owner_approval", "engine",
                               f"{what}: {why}", ref=record["sha"])
        engine.overlay.changed()
        engine.status.mark_dirty()
        self.flush()

    async def _restore(self, store: dict[str, dict[str, Any]],
                       record: dict[str, Any], by_user: bool) -> str:
        """Why the agent could not be restored, or a new one started; ""
        when it was, or need not be any more."""
        engine = self._engine
        key, d = record["key"], record["delivery"]
        if await self._last_look(store, record) is None:
            return ""
        path = engine.status.path_of(key)
        if engine._restoring:
            d["wake"] = "user" if by_user else True  # another restore began meanwhile: after it
            return ""
        picked = self._pick(key, path, d["agent_id"]) if path is not None else None
        manifest = engine.manifest
        if path is None or picked is None and d["agent_id"] is not None \
                or picked is not None and (picked[1] or manifest is None):
            return ""
        caps = engine.spawn_caps
        # The user's own start takes nothing from the caps, as any of theirs.
        reserved = None if by_user else caps.reserve(engine, engine.autodelegate.share(key))
        done = False
        try:
            if picked is None:
                did, d["agent_id"] = "started", await self._start(key, path, d.pop("fresh", False))
                d["started"] = True
            else:
                entry = [e for e in manifest.restorable.values()
                         if e.worktree_path == path and e.agent_id == picked[0]][-1]
                result = await engine.restore_agents([entry.id])
                if not result["restored"]:
                    return "; ".join(f["reason"] for f in result["failed"]) or "unknown"
                did, d["agent_id"] = "restored", result["restored"][0]["agent_id"]
            done = True
        finally:
            if reserved is not None:
                if done:
                    caps.done(reserved)
                else:
                    caps.release(reserved)
        what = "the approval" if store is self._approvals else "that it was taken back"
        engine.overlay.add(key, "owner_approval", "engine",
                           f"agent {d['agent_id']} {did} to hear {what}", ref=record["sha"])
        return ""

    async def _start(self, key: str, path: str, fresh: bool) -> str:
        """A new agent in ``path``, on what the item's last one left: its
        CLI, its conversation (not with ``fresh``) and its notes."""
        engine = self._engine
        if not os.path.isdir(path):
            raise ValueError("its worktree is gone")
        last = engine.overlay.last_agents.get(key) or {}
        if last.get("path") != path:
            last = {}
        provider = last.get("provider") or engine.config.agent.provider
        notes = engine.ended_notes(path)
        conversation = last.get("conversation")
        if conversation is None and notes is not None and provider == "claude":
            conversation = notes.conversation_id
        # Only Claude says which conversation it is on; the others' last one
        # in the directory is resumed when an agent is known to have run.
        resume = not fresh and bool(conversation or last and provider != "claude")

        async def spawn(mode: ResumeMode) -> str:
            info = await engine.spawn_agent(
                path, permission_mode=engine.autodelegate.permissions(path), resume_mode=mode,
                provider_name=provider, notes_id=notes.notes_id if notes is not None else None,
                resume_conversation=conversation if mode != ResumeMode.NEW else None)
            return info.agent_id

        try:
            agent_id = await spawn(ResumeMode.RESUME_LAST if resume else ResumeMode.NEW)
        except ValueError:
            if not resume:
                raise
            # The last one there may be a reviewer's, or the orchestrator's.
            agent_id = await spawn(ResumeMode.NEW)
        owner = engine.autodelegate.owner(key)
        if owner is not None:
            engine.hold_for_project(path, agent_id, owner)
        return agent_id

    async def _last_look(self, store: dict[str, dict[str, Any]],
                         record: dict[str, Any]) -> str | None:
        """The line, right before it is typed; None: not any more."""
        engine = self._engine
        key = record["key"]
        path = engine.status.path_of(key)
        if path is None:
            return None  # its branch is in no worktree now: on a later pass
        approval = store is self._approvals
        if approval and engine.status.clock() - record["at"] >= FRESH:
            await engine.worktree_service.ensure_pr_info(path, refresh=True)
            await engine.owner_approvals.refresh()
        if store.get(key) is not record or record["delivery"]["state"] not in UNTOLD \
                or self._stale(store, record, path):
            return None
        if not approval:
            return revoke_text(record, record.get("standing"))
        pr = engine.get_pr_info(path)
        return approval_text(record, pr.head_sha if pr is not None else None)

    def _stale(self, store: dict[str, dict[str, Any]], record: dict[str, Any],
               path: str) -> bool:
        """Whether ``record`` is no longer true of the PR; its line is then
        dropped, and the timeline says why."""
        engine = self._engine
        pr = engine.get_pr_info(path)
        if pr is None or pr.number != record["pr"]:
            return False
        if pr.state != "OPEN":
            self._end(store, record, "closed", f"PR #{pr.number} is {pr.state.lower()}")
            return True
        if store is not self._approvals:
            return False
        fact = engine.owner_approvals.fact(record["key"], pr)
        if fact is not None and (fact.state == "lost" or fact.after):
            self._end(store, record, "moved", f"the PR's head is {pr.head_sha[:7]} now, "
                                              "approve that one")
            return True
        return False

    def _end(self, store: dict[str, dict[str, Any]], record: dict[str, Any], state: str,
             why: str = "") -> None:
        engine = self._engine
        key, d = record["key"], record["delivery"]
        d["state"] = state
        revoke = store is self._revokes
        if revoke:
            store.pop(key, None)
        engine.first_responder.mailbox.drop(f"approval-revoke:{key}" if revoke
                                            else f"approval:{key}")
        if why:
            engine.overlay.add(key, "owner_approval", "engine",
                               f"{_name(d)} was not told {self._what(store, record)}: "
                               f"{why}", ref=record["sha"])
        engine.overlay.changed()
        engine.status.mark_dirty()

    def _what(self, store: dict[str, dict[str, Any]], record: dict[str, Any]) -> str:
        verb = "took back your approval of" if store is self._revokes else "approved"
        return f"you {verb} {record['sha'][:7]}"

    def _told(self, store: dict[str, dict[str, Any]], record: dict[str, Any]) -> None:
        engine = self._engine
        d = record["delivery"]
        d.update(state="sent", at=engine.status.clock())
        engine.overlay.add(record["key"], "owner_approval", "engine",
                           f"agent {d['agent_id']} was told {self._what(store, record)}",
                           ref=record["sha"])
        if store is self._revokes:
            if store.get(record["key"]) is record:
                del store[record["key"]]
        elif "revoked" in record:
            # Taken back while it was being typed.
            self._revoke(record)
        engine.overlay.changed()
        engine.status.mark_dirty()

    # --- What clients see ---

    def unheard(self, record: dict[str, Any]) -> dict[str, Any] | None:
        """``{sha, text}`` while no agent will hear the standing approval
        ``record`` unless the user acts; else None."""
        engine, d, key = self._engine, record.get("delivery"), record["key"]
        if d is None or d["state"] not in ("none", "gone") or engine._restoring \
                or f"approval:{key}" in self._waking:
            return None
        path = engine.status.path_of(key)
        pr = engine.get_pr_info(path) if path is not None else None
        fact = engine.owner_approvals.fact(key, pr)
        if pr is None or pr.state != "OPEN" or fact is None or fact.state == "lost" or fact.after:
            return None
        picked = self._pick(key, path, d["agent_id"])
        if picked is not None and picked[1] or self._wakes(d, picked):
            return None
        return {"sha": record["sha"],
                "text": f"your approval of {record['sha'][:7]} reached no agent: "
                        f"{self.describe(record)}"}

    def describe(self, record: dict[str, Any]) -> str:
        """One line on where an approval's delivery stands."""
        d = record["delivery"]
        agent = _name(d)
        state = d["state"]
        if state == "waiting":
            mailbox = self._engine.first_responder.mailbox
            slot = (d["path"], d["agent_id"])
            typing = mailbox.pending(f"approval:{record['key']}") \
                and not mailbox.has(f"approval:{record['key']}")
            if typing or mailbox.ready(slot):
                return f"{agent} is being told"
            if self._engine.owner_review.holds(slot):
                return f"{agent} gets it once the reviewer is done"
            return f"{agent} gets it when its turn is over"
        if state == "gone":
            why = d.get("not_restored")
            waking = f"approval:{record['key']}" in self._waking or self._wakes(
                d, self._pick(record["key"], d["path"], d["agent_id"]))
            if d["agent_id"] is None:
                return "an agent is being started to hear it" if waking else \
                    "no agent here to tell" + (f" (not started: {why})" if why else "")
            if waking:
                return f"{agent} is being restored to hear it"
            return f"{agent} gets it when it runs again" + (f" (not restored: {why})" if why
                                                            else "")
        return {
            "sent": f"{agent} knows",
            "none": "no agent here to tell",
            "moved": f"{agent} was not told: the PR's head moved first",
            "closed": f"{agent} was not told: the PR ended first",
            "off": "its agent is not told ([inbox] approvals_to_agent = false)",
        }.get(state, state)

    def public(self, record: dict[str, Any]) -> dict[str, Any] | None:
        """``{state, agent_id, at, text}``; None: nothing to tell (the
        agent's own approval, or one from before there was delivery)."""
        d = record.get("delivery")
        if not isinstance(d, dict):
            return None
        return {"state": d["state"], "agent_id": d["agent_id"], "at": d["at"],
                "text": self.describe(record)}
