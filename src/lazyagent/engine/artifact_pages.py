"""The local HTML pages agents attach to their summary
(``status_report artifact_path``) and reviewers to their verdict
(``review_verdict_report page_path``), copied where they outlive the worktree.

Kept in ``$XDG_STATE_HOME/lazyagent/artifacts/<repo hash>/<work item>/
<UTC time>-<sha256, short>.html`` (dirs 0700, files 0600). A copy is written
whole or not at all and never overwritten; the summary or the verdict has its
``file://`` URL. The desktop opens a ``file://`` link only inside ``artifacts``
(local_page.rs). A copy goes :data:`KEEP` after it was made, unless a summary
or a verdict still links to it (:func:`prune`, when the engine starts).
"""

from __future__ import annotations

import datetime as dt
import errno
import hashlib
import logging
import os
import re
import stat
from collections.abc import Iterable
from pathlib import Path

from lazyagent.engine.runtime import repo_digest, state_dir

log = logging.getLogger(__name__)

# Verdicts are kept as long (owner_review.py).
KEEP = 180 * 86400.0
MAX_BYTES = 5 * 1024 * 1024
SUFFIX = ".html"
SLUG_CHARS = 80


def pages_dir(repo_root: str) -> Path:
    return state_dir() / "artifacts" / repo_digest(repo_root)


def check_path(path: object, name: str = "artifact_path") -> str:
    """The path as given in the param ``name``, before anything is read."""
    if not isinstance(path, str) or "\0" in path:
        raise ValueError(f"{name} must be a string: the absolute path of an .html file")
    if not os.path.isabs(path):
        raise ValueError(f"{name} must be an absolute path, not {path}")
    if not path.lower().endswith(SUFFIX):
        raise ValueError(f"{name} must be an .html file, not {path}")
    return path


def _read(path: str, name: str) -> bytes:
    # Not through a symlink; and a FIFO is refused, not waited for.
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError as e:
        if e.errno == errno.ELOOP:
            raise ValueError(f"{name} is a symlink: give the file itself ({path})") from None
        if e.errno in (errno.ENOENT, errno.ENOTDIR):
            raise ValueError(f"{name} does not exist: {path}") from None
        raise ValueError(f"{name} cannot be read: {e.strerror} ({path})") from None
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ValueError(f"{name} is not a regular file: {path}")
    with os.fdopen(fd, "rb") as f:
        data = f.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError(f"{name} is over {MAX_BYTES // 1024 // 1024} MB: {path}")
    return data


def _slug(key: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]+", "-", key).strip("-")[:SLUG_CHARS] or "item"


def keep(repo_root: str, key: str, path: str, now: float, name: str = "artifact_path") -> str:
    """Copy the page at ``path`` for work item ``key``: the copy's
    ``file://`` URL. Raises ValueError, about the param ``name``, when it
    cannot be taken."""
    data = _read(check_path(path, name), name)
    folder = pages_dir(repo_root) / _slug(key)
    for d in (folder.parent.parent, folder.parent, folder):
        d.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(d, 0o700)
    at = dt.datetime.fromtimestamp(now, dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dest = folder / f"{at}-{hashlib.sha256(data).hexdigest()[:12]}{SUFFIX}"
    tmp = folder / f".{dest.name}.{os.getpid()}.{os.urandom(4).hex()}.tmp"
    try:
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.link(tmp, dest)  # unlike a rename, never over an older copy
        except FileExistsError:
            pass  # the same page, in the same second
    finally:
        tmp.unlink(missing_ok=True)
    return dest.absolute().as_uri()


def prune(repo_root: str, linked: Iterable[str | None], now: float) -> list[Path]:
    """Remove the repo's copies older than :data:`KEEP` that nothing links to
    (``linked``: the URLs of the summaries and the verdicts), and the folders
    left empty."""
    linked, removed = set(linked), []
    try:
        folders = [d for d in pages_dir(repo_root).iterdir() if d.is_dir() and not d.is_symlink()]
    except OSError:
        return []
    for folder in folders:
        try:
            for f in list(folder.iterdir()):
                if now - f.lstat().st_mtime >= KEEP and f.absolute().as_uri() not in linked:
                    f.unlink()
                    removed.append(f)
            if not any(folder.iterdir()):
                folder.rmdir()
        except OSError as e:
            log.warning("could not prune %s: %s", folder, e)
    return removed
