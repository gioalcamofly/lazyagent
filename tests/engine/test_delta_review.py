"""Delta reviews (engine/owner_review.py): a ready PR with commits after the
user's approval, and a draft whose earlier head has a verdict, are reviewed
from there on. Real temporary git repo, agents with no process."""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path

import pytest

from lazyagent.engine import owner_review
from lazyagent.engine.owner_review import delta_text
from lazyagent.engine.rules.export import format_explain
from tests.engine.test_base_merges import Repo
from tests.engine.test_owner_review import FEAT, KEY, Rig, config

pytestmark = pytest.mark.asyncio

FOCUSED = {"verdict": "FOCUSED", "ceiling": "FOCUSED", "reason": "touches invoices",
           "critical_paths": [{"path": "f.txt", "check": "rounding"}],
           "questions": [{"id": "Q1", "text": "Why 2 decimals?"}]}
NOT_READY = {"verdict": "NOT_READY", "ceiling": None, "missing": ["a test"]}


class DeltaRig(Rig):
    """:class:`Rig` whose PR's git is ``repo``'s."""

    def __init__(self, monkeypatch, repo: Repo) -> None:
        super().__init__(monkeypatch, config(
            instruction="Review {pr.number} [{review.since}] [{review.previous}]"))
        self.repo, root = repo, str(repo.root)
        for merges, name in ((self.review._merges, "is_ancestor"),
                             (self.engine.worktree_service.base_merges, "commits_since")):
            real = getattr(merges, name)
            monkeypatch.setattr(merges, name, lambda _, *a, real=real: real(root, *a))

    async def at(self, sha: str, **kw) -> None:
        """The PR and its worktree are at ``sha``, and a pass went by."""
        self.head(sha)
        self.pr(sha, **kw)
        await self.engine.owner_approvals.refresh()
        await self.settle()

    async def settle(self) -> None:
        """A pass, and time for the git of a launch it started."""
        await self.step()
        for _ in range(100):
            if not self.review._launching:
                return
            await self.step(0)

    def push(self, text: str = "more\n") -> str:
        self.repo.write("mine.txt", text)
        return self.repo.commit("more")

    async def report(self, sha: str, **kw) -> dict:
        out = (await self.verdict(head_sha=sha, **kw))["verdict"]
        await self.step(1)
        return out

    @property
    def run(self) -> owner_review.Run:
        [run] = self.review.runs.values()
        return run

    @property
    def command(self) -> list[str]:
        """What the reviewer is started with, unquoted."""
        command = self.engine.get_session(FEAT, self.run.agent_id).command
        return shlex.split(shlex.split(command)[2].split("exec ", 1)[1])

    async def approved_ready(self) -> str:
        """A FOCUSED verdict on the first head, approved, then ready."""
        await self.worker()
        first = self.repo.feature()
        await self.at(first)
        await self.report(first, **FOCUSED)
        await self.call("owner_approve", key=KEY)
        await self.at(first, is_draft=False)
        assert self.reviewers == []
        return first


@pytest.fixture
def rig(monkeypatch, tmp_path):
    return DeltaRig(monkeypatch, Repo(tmp_path))


def left(rig: Rig) -> list[Path]:
    root = owner_review.previous_dir(rig.engine.repo_root)
    return list(root.iterdir()) if root.exists() else []


# --- a ready PR, after the approval ---


async def test_new_commits_on_a_ready_pr_are_reviewed_since_the_approval(rig):
    first = await rig.approved_ready()
    new = rig.push()
    await rig.at(new, is_draft=False)
    run = rig.run
    assert (run.head, run.since, run.since_kind) == (new, first, "approval")
    assert rig.lines()[-1].endswith(f"delta since {first[:12]} (approval)")
    assert rig.row()["risk_review"]["state"] == "running"
    # Not a draft: it runs on.
    await rig.settle()
    assert rig.run is run
    out = await rig.report(new)
    assert (out["since"], out["since_kind"]) == (first, "approval")
    risk = rig.row()["risk_review"]
    assert (risk["verdict"]["since"], risk["verdict"]["since_kind"]) == (first, "approval")
    says = f"AUTO_OK: docs only · delta since {first[:12]} (approval)"
    assert risk["text"] == says and says in format_explain(rig.engine.status.explain(KEY))


async def test_clean_merges_of_the_base_alone_start_nothing(rig):
    await rig.approved_ready()
    merge = rig.repo.merge()
    await rig.at(merge, is_draft=False)
    assert rig.engine.owner_approvals.fact(KEY, rig.engine.get_pr_info(FEAT)).merges == 1
    assert rig.reviewers == []
    # A commit on top of it does.
    await rig.at(rig.push(), is_draft=False)
    assert rig.run.since_kind == "approval"


async def test_a_ready_pr_is_left_alone_without_an_approval_that_counts(rig):
    first = await rig.approved_ready()
    new = rig.push()
    await rig.call("owner_approval_revoke", key=KEY)
    await rig.at(new, is_draft=False)
    assert rig.reviewers == []
    # Nor when a force push dropped the approved head.
    rig.head(first)
    rig.pr(first, is_draft=False)
    await rig.call("owner_approve", key=KEY)
    rig.repo.git("reset", "-q", "--hard", "main")
    await rig.at(rig.push(), is_draft=False)
    assert rig.reviewers == []


@pytest.mark.parametrize("change, why", [
    ({"state": "MERGED"}, "no longer waits"), ({"state": "CLOSED"}, "no longer waits"),
    ({"sha": "c" * 40}, "new head ccccccc")])
async def test_what_stops_a_delta_on_a_ready_pr(rig, change, why):
    await rig.approved_ready()
    new = rig.push()
    await rig.at(new, is_draft=False)
    assert len(rig.reviewers) == 1 and len(left(rig)) == 1
    rig.pr(**{"sha": new, "is_draft": False, **change})
    await rig.step()
    assert rig.reviewers == [] and left(rig) == []
    assert why in rig.lines("reviewer")[-1]


async def test_taking_the_approval_back_stops_it(rig):
    first = await rig.approved_ready()
    new = rig.push()
    await rig.at(new, is_draft=False)
    await rig.call("owner_approval_revoke", key=KEY)
    await rig.step()
    assert rig.reviewers == []
    assert rig.lines()[-1] == f"reviewer stopped: you took back your approval of {first[:7]}"


async def test_seen_on_a_ready_pr_is_the_re_approval_of_the_new_head(rig):
    first = await rig.approved_ready()
    new = rig.push()
    await rig.at(new, is_draft=False)
    record = await rig.report(new)
    assert rig.row()["risk_review"]["seen_ok"] is True
    rig.sent.clear()
    out = await rig.call("owner_seen", key=KEY, sha=new)
    assert (out["sha"], out["seen_auto_ok"], out["verdict_id"]) == (new, True, record["id"])
    standing = rig.engine.overlay.owner_approvals[KEY]
    assert (standing["sha"], standing["previous"]["sha"]) == (new, first)
    await rig.settle()
    [(_, text)] = rig.sent
    assert text.startswith("Owner approval: PR #7") and new[:7] in text
    assert rig.row()["risk_review"]["seen_ok"] is False and rig.reviewers == []
    # Again: nothing new.
    assert (await rig.call("owner_seen", key=KEY, sha=new))["already"] is True


async def test_a_delta_is_not_seen_once_its_approval_was_taken_back(rig):
    await rig.approved_ready()
    new = rig.push()
    await rig.at(new, is_draft=False)
    await rig.report(new)
    await rig.call("owner_approval_revoke", key=KEY)
    assert rig.row()["risk_review"]["seen_ok"] is False
    with pytest.raises(ValueError, match="no longer stands"):
        await rig.call("owner_seen", key=KEY, sha=new)


# --- a draft, after a verdict ---


@pytest.mark.parametrize("before", [FOCUSED, NOT_READY])
async def test_a_new_head_of_a_draft_is_reviewed_since_its_last_verdict(rig, before):
    await rig.worker()
    first = rig.repo.feature()
    await rig.at(first)
    assert (rig.run.since, rig.run.previous, left(rig)) == ("", "", [])
    assert "Review 7 [] []" in rig.command
    assert "Delta review" not in " ".join(rig.command)
    out = await rig.report(first, **before)
    assert "since" not in out
    second, third = rig.push("2\n"), rig.push("3\n")
    await rig.at(second)
    await rig.report(second, **before)
    await rig.at(third)
    # The newest one.
    assert (rig.run.since, rig.run.since_kind) == (second, "verdict")
    assert (await rig.report(third))["since"] == second


async def test_a_force_push_is_reviewed_whole(rig):
    await rig.worker()
    first = rig.repo.feature()
    await rig.at(first)
    await rig.report(first, **FOCUSED)
    rig.repo.git("reset", "-q", "--hard", "main")
    await rig.at(rig.push())
    assert (rig.run.since, rig.run.since_kind, rig.run.previous) == ("", "", "")


# --- what the reviewer gets ---


async def test_the_reviewer_gets_the_delta_and_the_previous_verdict(rig):
    await rig.worker()
    first = rig.repo.feature()
    await rig.at(first)
    record = await rig.report(first, **FOCUSED)
    await rig.at(rig.push())
    path = Path(rig.run.previous)
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700
    assert not str(path).startswith(FEAT)
    kept = json.loads(path.read_text())
    assert (kept["id"], kept["questions"]) == (record["id"], record["questions"])
    assert f"Review 7 [{first}] [{path}]" in rig.command
    prompt = next(a for a in rig.command if a.startswith("You were started by lazyagent"))
    assert prompt.endswith(delta_text(first, "verdict", str(path)))
    assert rig.command[-2:] == ["--add-dir", str(path.parent)]
    # Gone with the run, however it ends.
    rig.engine._forget_agent(FEAT, rig.run.agent_id, 0, stopped=False)
    assert left(rig) == []


async def test_the_words_of_the_paragraph():
    since = "0123456789abcdef" + "0" * 24
    assert delta_text(since, "approval", "") == (
        f"Delta review: review only the commits after 0123456789ab (the owner's approval); "
        f"pass --since {since} to owner-review-gate.\n")
    text = delta_text(since, "verdict", "/s/p.json")
    assert re.search(r"\(the previous verdict\).* The previous verdict is in /s/p\.json \(JSON\): "
                     r"keep its open questions and critical paths that the delta does not settle, "
                     r"and say which ones it settles\.$", text.strip())


async def test_files_an_earlier_engine_left_are_removed(rig):
    path = Path(rig.review._write_previous({"id": "v1"}))
    assert path.exists()
    rig.review.clean()
    assert left(rig) == []


async def test_a_start_that_fails_leaves_no_file(rig):
    await rig.worker()
    first = rig.repo.feature()
    await rig.at(first)
    await rig.report(first, **FOCUSED)

    async def spawn_agent(*args, **kw):
        raise ValueError("no such CLI")

    rig.engine.spawn_agent = spawn_agent
    await rig.at(rig.push())
    assert "no such CLI" in rig.lines()[-1] and left(rig) == []
