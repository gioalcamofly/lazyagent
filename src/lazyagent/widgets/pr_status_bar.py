from __future__ import annotations

from typing import Any

from rich.markup import escape
from textual.widgets import Static

from lazyagent.models import PrInfo


_VERDICT_COLORS = {"AUTO_OK": "green", "FOCUSED": "yellow", "FULL": "red", "NOT_READY": "dim"}
#: A summary's characters shown here: the desktop's Home has it whole.
SUMMARY_CHARS = 200


def seen_sha(row: dict[str, Any] | None) -> str | None:
    """The head the user may take as seen: an ``AUTO_OK`` of the current
    head, with a summary (the engine's ``seen_ok``)."""
    risk = (row or {}).get("risk_review") or {}
    verdict = risk.get("verdict") or {}
    ok = risk.get("seen_ok") and (row or {}).get("summary") \
        and verdict.get("verdict") == "AUTO_OK" and not verdict.get("stale")
    return verdict["sha"] if ok else None


def review_lines(row: dict[str, Any] | None) -> list[str]:
    """The agent's summary, then the reviewer's verdict or where it is."""
    summary, risk = (row or {}).get("summary"), (row or {}).get("risk_review")
    out: list[str] = []
    if summary:
        text = " ".join(summary["text"].split())
        if len(text) > SUMMARY_CHARS:
            text = text[: SUMMARY_CHARS - 1] + "…"
        out.append(f"[bold]Summary[/bold] {escape(text)}")
    if not risk:
        return out
    verdict = risk.get("verdict")
    if risk["state"] == "verdict" and verdict:
        color = _VERDICT_COLORS.get(verdict["verdict"], "dim")
        out.append(f"[{color}]{escape(verdict['verdict'])}[/{color}] {escape(verdict['reason'])}")
        looks = [f"{verdict[k]} {name}" for k, name in
                 (("critical_paths", "critical paths"), ("questions", "questions")) if verdict[k]]
        if looks:
            out.append(f"[dim]{' · '.join(looks)}[/dim]")
        if seen_sha(row):
            out.append("[bold cyan]S[/bold cyan] seen · approve this head")
    elif not summary:
        out.append("[dim]no summary yet, so no review[/dim]")
    else:
        again = "new commit, re-reviewing: " if verdict and risk["state"] in (
            "running", "waiting") else ""
        out.append(f"[dim]{again}{escape(risk['text'])}[/dim]")
    return out


class PrStatusBar(Static):
    """Shows PR status, review state, and CI summary below the sidebar."""

    DEFAULT_CSS = """
    PrStatusBar {
        height: auto;
        min-height: 5;
        max-height: 18;
        width: 1fr;
        border: solid $secondary;
        border-title-color: $text-muted;
        padding: 0 1;
    }
    """

    def __init__(self, **kwargs) -> None:
        super().__init__("", markup=True, **kwargs)
        self._pr = ""
        self._review: list[str] = []

    def on_mount(self) -> None:
        self.border_title = "PR"

    def update_pr_info(self, pr_info: PrInfo | None) -> None:
        """Render PR info or show 'No PR'."""
        if pr_info is None:
            self._pr = "[dim]No PR[/dim]"
            self._show()
            return

        lines: list[str] = []

        # Line 1: PR number + state
        state = pr_info.state
        if state == "OPEN":
            state_str = "[green]OPEN[/green]"
        elif state == "MERGED":
            state_str = "[magenta]MERGED[/magenta]"
        elif state == "CLOSED":
            state_str = "[red]CLOSED[/red]"
        else:
            state_str = f"[dim]{state}[/dim]"
        lines.append(f"[bold]#{pr_info.number}[/bold] {state_str}")

        # Line 2: title (truncated)
        title = pr_info.title
        if len(title) > 34:
            title = title[:31] + "\u2026"
        lines.append(title)

        # Line 3: CI checks
        overall = pr_info.overall_status
        if overall == "pass":
            checks_str = f"[green]{pr_info.checks_summary}[/green]"
        elif overall == "fail":
            checks_str = f"[red]{pr_info.checks_summary}[/red]"
        elif overall == "pending":
            checks_str = f"[yellow]{pr_info.checks_summary}[/yellow]"
        else:
            checks_str = f"[dim]{pr_info.checks_summary}[/dim]"
        lines.append(f"CI: {checks_str}")

        # Line 4: review decision (if set)
        rd = pr_info.review_decision
        if rd == "APPROVED":
            lines.append("[green]Approved[/green]")
        elif rd == "CHANGES_REQUESTED":
            lines.append("[red]Changes requested[/red]")
        elif rd == "REVIEW_REQUIRED":
            lines.append("[yellow]Review required[/yellow]")

        # Conflict warning (only when conflicting)
        if pr_info.mergeable == "CONFLICTING":
            lines.append("[bold red]Conflicts[/bold red]")

        # URL (clickable via @click action)
        if pr_info.url:
            short_url = pr_info.url
            for prefix in ("https://github.com/", "https://", "http://"):
                if short_url.startswith(prefix):
                    short_url = short_url[len(prefix):]
                    break
            lines.append(f'[@click=app.open_pr_url("{pr_info.url}")]{short_url}[/]')

        self._pr = "\n".join(lines)
        self._show()

    def update_review(self, row: dict[str, Any] | None) -> None:
        """The summary and the reviewer's verdict of the selected worktree's
        status row, above the PR."""
        self._review = review_lines(row)
        self._show()

    def _show(self) -> None:
        self.update("\n".join([*self._review, self._pr] if self._review else [self._pr]))
