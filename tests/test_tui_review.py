"""Risk-based owner review in the TUI: the selected worktree's summary and
verdict above its PR, and ``S`` taking an AUTO_OK as seen."""

from __future__ import annotations

import pytest

from lazyagent.widgets.confirm_modal import ConfirmModal
from lazyagent.widgets.pr_status_bar import PrStatusBar, review_lines, seen_sha

SHA = "a" * 40


def row(verdict="AUTO_OK", *, state="verdict", summary=True, stale=False, seen_ok=None, **kw):
    ok = verdict == "AUTO_OK" and state == "verdict" and summary and not stale
    return {
        "key": "repo:feat", "worktree_path": "/tmp/repo-feat",
        **({"summary": {"text": "Adds **retries**\n\n[x](y)", "artifact_url": None,
                        "agent": "a1", "at": 1.0}} if summary else {}),
        "risk_review": {
            "state": state, "text": kw.pop("text", ""),
            "seen_ok": ok if seen_ok is None else seen_ok,
            "verdict": verdict and {
                "id": "v1", "verdict": verdict, "reason": "docs [only]", "sha": SHA, "at": 1.0,
                "stale": stale, "critical_paths": 3, "questions": 2, "overrides": []}},
    }


def test_the_summary_comes_first_then_the_verdict():
    lines = review_lines(row())
    assert lines[0] == r"[bold]Summary[/bold] Adds **retries** \[x](y)"
    assert lines[1] == r"[green]AUTO_OK[/green] docs \[only]"
    assert "3 critical paths · 2 questions" in lines[2]
    assert "seen · approve this head" in lines[3]
    assert review_lines(None) == [] == review_lines({"key": "k"})


@pytest.mark.parametrize("given, shown", [
    (row("FOCUSED"), "FOCUSED"),
    (row("AUTO_OK", stale=True, state="running", text="reviewer a2 reads bbbbbbb"),
     "new commit, re-reviewing: reviewer a2 reads bbbbbbb"),
    (row(None, state="waiting", summary=False), "no summary yet, so no review"),
    (row("AUTO_OK", seen_ok=False), "AUTO_OK"),
])
def test_seen_shows_only_for_an_auto_ok_of_this_head_with_a_summary(given, shown):
    text = "\n".join(review_lines(given))
    assert shown in text and "approve this head" not in text
    assert seen_sha(given) is None


@pytest.mark.asyncio
async def test_s_takes_it_as_seen_once_confirmed(monkeypatch, backend_kind):
    from tests.test_app_integration import (
        _drain_workers, _patch_app_dependencies, _select_worktree, tui_app,
    )

    _patch_app_dependencies(monkeypatch)
    app = tui_app(backend_kind)
    calls: list[tuple[str, str]] = []
    now = {"row": row("FOCUSED")}

    async def review_row(path):
        return now["row"]

    async def owner_seen(key, sha):
        calls.append((key, sha))
        return {"delivery": {"text": "agent a1 gets it"}}

    app.backend.review_row, app.backend.owner_seen = review_row, owner_seen
    toasts: list[str] = []
    async with app.run_test() as pilot:
        await _drain_workers(app)
        await _select_worktree(app, 1)
        await _drain_workers(app)
        notify = app.notify
        app.notify = lambda text, **kw: (toasts.append(text), notify(text, **kw))
        assert any("FOCUSED" in line for line in app.query_one(PrStatusBar)._review)
        app.action_take_seen()
        assert toasts and toasts[-1].startswith("Nothing to take as seen")
        app._apply_review(row())
        app.action_take_seen()
        await pilot.pause()
        assert isinstance(app.screen, ConfirmModal) and calls == []
        await pilot.press("y")
        await _drain_workers(app)
        await pilot.pause()
        assert calls == [("repo:feat", SHA)]
        assert toasts[-1] == "Seen: approved aaaaaaa · agent a1 gets it"
