"""What a worktree has checked out, read from git's own files: no
subprocess, a few small reads.

Only what git documents is read (gitrepository-layout(5)): ``HEAD``,
``gitdir`` and ``commondir``, and the branch an operation on a detached HEAD
goes back to (``rebase-merge/head-name``, ``rebase-apply/head-name``,
``BISECT_START``). Whatever cannot be read says so (None): the caller keeps
what it knew.
"""

from __future__ import annotations

import os
import re
from typing import NamedTuple

BRANCHES = "refs/heads/"
# HEAD in a repository with the reftable backend: the ref is elsewhere.
REFTABLE_HEAD = "refs/heads/.invalid"
_SHA = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")


class Head(NamedTuple):
    """``branch``, or None on a detached HEAD at ``sha``. ``busy``: a rebase
    whose branch cannot be told yet, so the detached HEAD means nothing."""

    branch: str | None
    sha: str | None = None
    busy: bool = False


def read(*parts: str) -> str | None:
    try:
        with open(os.path.join(*parts), encoding="utf-8", errors="surrogateescape") as f:
            return f.read().strip()
    except OSError:
        return None


def git_dir(worktree: str) -> str | None:
    """The worktree's git dir: ``.git``, or where a linked worktree's
    ``.git`` file points."""
    dot_git = os.path.join(worktree, ".git")
    if os.path.isdir(dot_git):
        return dot_git
    text = read(dot_git)
    if text is None or not text.startswith("gitdir: "):
        return None
    return os.path.normpath(os.path.join(worktree, text[len("gitdir: "):]))


def common_dir(gitdir: str) -> str:
    """The git dir every worktree shares (the main checkout's)."""
    text = read(gitdir, "commondir")
    return os.path.normpath(os.path.join(gitdir, text)) if text else gitdir


def branch_in_progress(gitdir: str) -> str | None:
    """The branch a rebase or a bisect left HEAD detached from, and goes
    back to; None with neither (or when it started detached)."""
    for state in ("rebase-merge", "rebase-apply"):
        name = read(gitdir, state, "head-name")
        if name and name.startswith(BRANCHES):
            return name[len(BRANCHES):]
    name = read(gitdir, "BISECT_START")
    return name if name and not _SHA.fullmatch(name) else None


def parse_head(gitdir: str, text: str) -> Head | None:
    """What ``HEAD``'s ``text`` checks out in ``gitdir``."""
    if text.startswith("ref: "):
        ref = text[len("ref: "):].strip()
        if ref == REFTABLE_HEAD:
            return None
        return Head(ref[len(BRANCHES):] if ref.startswith(BRANCHES) else ref)
    if not _SHA.fullmatch(text):
        return None
    branch = branch_in_progress(gitdir)
    if branch is not None:
        return Head(branch, text)
    busy = any(os.path.isdir(os.path.join(gitdir, d)) for d in ("rebase-merge", "rebase-apply"))
    return Head(None, text, busy)


def read_head(gitdir: str) -> Head | None:
    text = read(gitdir, "HEAD")
    return parse_head(gitdir, text) if text else None


def branch_sha(gitdir: str, branch: str) -> str | None:
    """``branch``'s commit when its ref is a loose file (it is, right after
    a commit or ``switch -c``); None when it is packed."""
    text = read(common_dir(gitdir), BRANCHES + branch)
    return text if text and _SHA.fullmatch(text) else None
