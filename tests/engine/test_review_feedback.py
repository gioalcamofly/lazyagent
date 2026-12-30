"""What the user made of a reviewer's verdict (engine/owner_review.py):
``review_feedback`` (who may call it, what it refuses, what it keeps),
``owner_outcome``, ``changed_files`` and ``consistent`` with a real temporary
git repo, and ``lazyagent status --why``. No agent CLI is started."""

from __future__ import annotations

import asyncio
import json

import pytest

from lazyagent.engine import owner_review
from lazyagent.engine.base_merges import BaseMerges
from lazyagent.engine.owner_review import VerdictStore, _consistent, verdicts_path
from lazyagent.engine.rules.export import format_explain
from tests.engine.test_base_merges import Repo
from tests.engine.test_owner_review import FEAT, HEAD, KEY, NEXT, NOW, Rig, reviewed

pytestmark = pytest.mark.asyncio

FOCUSED = {
    "verdict": "FOCUSED", "ceiling": "FOCUSED", "reason": "touches invoices",
    "critical_paths": [{"path": "f.txt", "lines": "1-9", "gate": "billing", "check": "rounding"},
                       {"path": "other.txt", "gate": "api", "check": "the default"}],
    "questions": [{"id": "Q1", "text": "Why 2 decimals?"}, {"id": "Q2", "text": "Tested?"}],
}
ASK = {"text": "Round up", "paths": ["f.txt"]}


@pytest.fixture
def rig(monkeypatch):
    return Rig(monkeypatch)


def record(rig: Rig, sha: str = HEAD) -> dict:
    return rig.review.store.records[KEY][sha]


async def ask(rig: Rig, agent: str = "a1", **kw) -> dict:
    return await rig.call("review_feedback", agent, **{**ASK, **kw})


# --- the tool ---


async def test_it_is_refused_without_a_verdict(rig):
    await rig.worker()
    with pytest.raises(ValueError, match="no reviewer verdict"):
        await ask(rig)
    rig.engine.worktree_service._pr_infos.clear()
    with pytest.raises(ValueError, match="no reviewer verdict"):
        await ask(rig)


async def test_it_is_for_the_agent_of_the_item_only(rig):
    await rig.worker()
    await rig.step()
    [reviewer] = rig.reviewers
    await rig.verdict(**FOCUSED)
    with pytest.raises(ValueError, match="not for a reviewer"):
        await ask(rig, reviewer)
    with pytest.raises(ValueError, match="needs the agent's token"):
        await rig.call("review_feedback", **ASK)
    # An agent of another item: the verdict is not its item's.
    other = await rig.engine.spawn_agent("/tmp/repo", "work")
    token = next(t for t, s in rig.engine._tokens.items() if s == ("/tmp/repo", other.agent_id))
    with pytest.raises(ValueError, match="no reviewer verdict"):
        await rig.call("review_feedback", caller=token, **ASK)
    assert "feedback" not in record(rig)


async def test_unknown_paths_and_questions_are_refused_and_listed(rig):
    await reviewed(rig, **FOCUSED)
    with pytest.raises(ValueError) as e:
        await ask(rig, paths=["f.txt", "nope.py"], questions=[{"id": "Q9", "changed": True}])
    for said in ("no critical path nope.py", "it has: f.txt, other.txt", "no question Q9",
                 "it has: Q1, Q2", "outside"):
        assert said in str(e.value)
    for bad, why in (({"text": " "}, "text"), ({"paths": []}, "what the request touches"),
                     ({"paths": "f.txt"}, "must be a list"),
                     ({"questions": [{"id": "Q1"}]}, "changed must be a boolean"),
                     ({"questions": ["Q1"]}, "must be an object")):
        with pytest.raises(ValueError, match=why):
            await ask(rig, **bad)
    assert "feedback" not in record(rig)


async def test_entries_are_kept_with_the_verdict(rig, tmp_path, monkeypatch):
    monkeypatch.setattr(owner_review, "state_dir", lambda: tmp_path)
    rig.review.store.open(verdicts_path("/tmp/repo"), NOW)
    await reviewed(rig, **FOCUSED)
    out = await ask(rig, questions=[{"id": "Q1", "changed": False}], outside=["new.py:3-4"])
    # The owner may go on after a new head: it goes with the verdict they read.
    rig.pr(NEXT)
    await ask(rig, text="x" * 600, paths=["other.txt"])
    again = VerdictStore()
    again.open(verdicts_path("/tmp/repo"), NOW)
    first, second = again.records[KEY][HEAD]["feedback"]
    assert first == out["feedback"] == {
        "at": rig.now, "agent_id": "a1", "text": "Round up", "paths": ["f.txt"],
        "questions": [{"id": "Q1", "changed": False}], "outside": ["new.py:3-4"], "sha_at": HEAD}
    assert (out["verdict_id"], out["sha"]) == ("v1", HEAD)
    assert len(second["text"]) == 500 and second["sha_at"] == NEXT
    assert rig.row()["risk_review"]["verdict"]["feedback"] == 2


async def test_an_older_auto_ok_is_not_one_the_user_read(rig):
    await reviewed(rig, critical_paths=FOCUSED["critical_paths"])
    await ask(rig)  # of the head: any verdict
    rig.pr(NEXT)
    with pytest.raises(ValueError, match="no reviewer verdict"):
        await ask(rig)


@pytest.mark.parametrize("entry,files,expected", [
    ({"paths": ["f.txt"]}, ["f.txt", "z"], True),
    ({"paths": ["f.txt"]}, ["f.txt.bak"], False),
    ({"outside": ["./src/y.py:10-20"]}, ["src/y.py"], True),
    ({"outside": ["src/"]}, ["src/y.py"], True),
    ({"questions": [{"id": "Q1", "changed": False}]}, [], True),
    ({"questions": [{"id": "Q1", "changed": False}, {"id": "Q2", "changed": True}]}, ["z"], False),
    ({"paths": ["f.txt"]}, [], False),
])
async def test_consistent(entry, files, expected):
    assert _consistent({"paths": [], "questions": [], "outside": [], **entry}, files) is expected


# --- the outcome, with real git ---


@pytest.fixture
def repo(tmp_path) -> Repo:
    return Repo(tmp_path)


async def on(rig: Rig, repo: Repo, sha: str, monkeypatch) -> None:
    """A FOCUSED verdict on ``sha``, of a PR whose git is ``repo``'s."""
    real = rig.review._merges.changed_since
    monkeypatch.setattr(rig.review._merges, "changed_since",
                        lambda _, *args: real(str(repo.root), *args))
    rig.head(sha)
    rig.pr(sha)
    await reviewed(rig, head_sha=sha, **FOCUSED)


async def approve(rig: Rig, sha: str) -> None:
    rig.pr(sha)
    await rig.call("owner_approve", key=KEY, sha=sha, source="cli")
    for _ in range(400):
        if not any("_compare" in repr(t) for t in rig.engine._tasks):
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the comparison did not end")


async def test_approving_the_reviewed_head_is_as_is(rig):
    await reviewed(rig, **FOCUSED)
    await ask(rig, paths=[], questions=[{"id": "Q1", "changed": False}])
    await rig.call("owner_approve", key=KEY)
    r = record(rig)
    assert (r["owner_outcome"], r["approved_sha"]) == ("approved_as_is", HEAD)
    assert r["changed_files"] == []
    assert r["feedback"][0]["consistent"] is True
    assert rig.row()["risk_review"]["verdict"]["owner_outcome"] == "approved_as_is"
    # Taken back, by a revoke, an undo or a new request: no outcome.
    await rig.call("owner_approval_revoke", key=KEY)
    assert "owner_outcome" not in r and "consistent" not in r["feedback"][0]
    await rig.call("owner_approve", key=KEY)
    await rig.call("owner_approval_revoke", key=KEY, undo=True)
    assert "owner_outcome" not in r
    await rig.call("owner_approve", key=KEY)
    assert r["owner_outcome"] == "approved_as_is"
    await ask(rig)
    assert "owner_outcome" not in r


async def test_a_clean_merge_of_the_base_is_as_is(rig, repo, monkeypatch):
    sha = repo.feature()
    await on(rig, repo, sha, monkeypatch)
    await approve(rig, repo.merge())
    r = record(rig, sha)
    assert (r["owner_outcome"], r["changed_files"]) == ("approved_as_is", [])


async def test_a_change_is_compared_with_what_was_asked(rig, repo, monkeypatch):
    sha = repo.feature()
    await on(rig, repo, sha, monkeypatch)
    await ask(rig)
    await ask(rig, paths=["other.txt"])
    repo.edit("f.txt", "line 2\n", "line 2 fixed\n")
    repo.write("añ o.txt", "x\n")
    repo.commit("fix")
    # The base's new.txt comes with the merge: not the branch's own.
    head = repo.merge()
    await approve(rig, head)
    r = record(rig, sha)
    assert (r["owner_outcome"], r["approved_sha"]) == ("approved_after_changes", head)
    assert r["changed_files"] == ["añ o.txt", "f.txt"]
    assert [f["consistent"] for f in r["feedback"]] == [True, False]
    # The first approval decides.
    repo.edit("other.txt", "other\n", "later\n")
    await approve(rig, repo.commit("later"))
    assert r["approved_sha"] == head


async def test_the_older_verdict_of_a_reviewed_change_gets_its_outcome_too(
        rig, repo, monkeypatch):
    sha = repo.feature()
    await on(rig, repo, sha, monkeypatch)
    await ask(rig)
    repo.edit("f.txt", "line 2\n", "line 2 fixed\n")
    head = repo.commit("fix")
    rig.head(head)
    rig.pr(head)
    await rig.step()
    await rig.verdict(head_sha=head)
    await rig.step(1)
    await approve(rig, head)
    assert record(rig, sha)["owner_outcome"] == "approved_after_changes"
    assert record(rig, head)["owner_outcome"] == "approved_as_is"
    why = format_explain(rig.engine.status.explain(KEY))
    assert f"before, FOCUSED on {sha[:7]}:" in why and "you asked: Round up" in why


async def test_a_head_that_is_not_here_has_no_outcome(rig, repo, monkeypatch):
    sha = repo.feature()
    await on(rig, repo, sha, monkeypatch)
    await approve(rig, NEXT)
    assert "owner_outcome" not in record(rig, sha)


async def test_a_rebase_changes_nothing_of_its_own(repo):
    merges, root = BaseMerges(fetch=False), str(repo.root)
    sha = repo.feature()
    repo.git("fetch", "-q", "origin")
    repo.git("rebase", "-q", "origin/main")
    rebased = repo.git("rev-parse", "HEAD")
    assert rebased != sha
    # New commits all the same: not as is.
    assert merges.changed_since(root, sha, rebased, "main") == (False, [])
    assert merges.changed_since(root, "f" * 40, rebased, "main") == (False, None)
    assert merges.changed_since(root, sha, rebased, "no-such-base") is None


# --- status --why ---


async def test_why_shows_the_feedback_and_the_outcome(rig):
    await reviewed(rig, **FOCUSED)
    await ask(rig, questions=[{"id": "Q1", "changed": False}, {"id": "Q2", "changed": True}],
              outside=["new.py:3-4"])
    why = format_explain(rig.engine.status.explain(KEY))
    line = "paths f.txt · questions Q1 (no change), Q2 (changed) · outside new.py:3-4"
    assert "you asked: Round up" in why and line in why
    assert "consistent" not in why and "outcome:" not in why
    await rig.call("owner_approve", key=KEY)
    why = format_explain(rig.engine.status.explain(KEY))
    assert f"{line} · not consistent with the commits" in why
    assert "outcome: approved as is (aaaaaaa)" in why
    json.dumps(rig.engine.status.explain(KEY))
