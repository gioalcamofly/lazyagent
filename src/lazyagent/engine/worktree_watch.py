"""Notice what git did in the worktrees behind the engine's back: a branch
switched or created, a HEAD detached, a rebase that ended, a worktree added
or removed, a commit.

A **look** (:meth:`WorktreeWatch.look`) reads git's own files, with no
subprocess: it lists ``<git dir>/worktrees`` and, per worktree, stats
``HEAD`` (read again only when it changed), ``gitdir`` and ``logs/HEAD``
(which every commit, reset and pull appends to). The worktree service takes
one every :data:`WATCH_INTERVAL` seconds, in a thread, whatever the clients
watch, and runs ``git worktree list`` only when a look differs from the last
one it settled (worktrees.py, ``WorktreeService.watch``).

``places`` (what is checked out where) and ``logs`` (whether a head moved)
are apart because they do not weigh the same: the first renames work items,
the second is at most news for a head column.
"""

from __future__ import annotations

import os
from typing import Any, NamedTuple

from lazyagent import git_files
from lazyagent.git_files import Head

WATCH_INTERVAL = 2.0
# A head that moved on the same branch is reported at most this often (at
# once when an agent's turn ends): a rebase or a run of commits is one event.
HEADS_EVERY = 30.0
# How long to wait after `git worktree list` failed, doubling.
RETRY_FIRST = 2.0
RETRY_MAX = 60.0


class Place(NamedTuple):
    path: str
    # A Head, or, when the files do not say (reftable), what tells that it
    # may have changed.
    head: Any


class Look(NamedTuple):
    places: dict[str, Place]  # by git dir
    logs: dict[str, Any]


def _stamp(path: str) -> tuple[int, int, int] | None:
    try:
        info = os.stat(path)
    except OSError:
        return None
    return info.st_mtime_ns, info.st_size, info.st_ino


class WorktreeWatch:
    """Reads the repository's worktrees; keeps only what it read last."""

    def __init__(self) -> None:
        # file → (its stamp, its text)
        self._texts: dict[str, tuple[Any, str]] = {}

    def look(self, root: str) -> Look | None:
        """What every worktree of the repository at ``root`` has checked
        out; None when it cannot be read."""
        own = git_files.git_dir(root)
        if own is None:
            return None
        common = git_files.common_dir(own)
        linked = os.path.join(common, "worktrees")
        try:
            names = sorted(os.listdir(linked))
        except FileNotFoundError:
            names = []  # none was ever added
        except OSError:
            return None
        places: dict[str, Place] = {}
        logs: dict[str, Any] = {}
        texts: dict[str, tuple[Any, str]] = {}
        for gitdir in (common, *(os.path.join(linked, name) for name in names)):
            if gitdir == common:
                path = os.path.dirname(common)
            else:
                dot_git = self._text(os.path.join(gitdir, "gitdir"), texts)
                if not dot_git:
                    continue  # being added or removed: not there (yet)
                path = os.path.dirname(os.path.normpath(os.path.join(gitdir, dot_git)))
            text = self._text(os.path.join(gitdir, "HEAD"), texts)
            if not text:
                continue
            head: Any = git_files.parse_head(gitdir, text)
            if head is None:
                head = text, _stamp(os.path.join(gitdir, "reftable", "tables.list"))
            elif head.branch is not None:
                # A rebase's sha moves with each pick: its branch does not.
                head = Head(head.branch)
            places[gitdir] = Place(path, head)
            logs[gitdir] = _stamp(os.path.join(gitdir, "logs", "HEAD"))
        self._texts = texts
        return Look(places, logs)

    def _text(self, file: str, texts: dict[str, tuple[Any, str]]) -> str:
        stamp = _stamp(file)
        if stamp is None:
            return ""
        known = self._texts.get(file)
        if known is None or known[0] != stamp:
            known = (stamp, git_files.read(file) or "")
        texts[file] = known
        return known[1]
