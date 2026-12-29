"""An agent's local HTML page (engine/artifact_pages.py): the copy that
outlives its worktree, what is refused, and when a copy goes."""

from __future__ import annotations

import os
import stat
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest

from lazyagent.engine import artifact_pages
from lazyagent.engine.artifact_pages import KEEP, MAX_BYTES, keep, pages_dir, prune
from lazyagent.engine.runtime import repo_digest, state_dir
from lazyagent.worker_prompt import SUMMARY_LINE
from tests.engine.test_owner_review import HEAD, KEY, NEXT, NOW, Rig, reviewed

REPO = "/tmp/repo"


def local(url: str) -> Path:
    return Path(unquote(urlsplit(url).path))


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@pytest.fixture
def page(tmp_path) -> Path:
    path = tmp_path / "page.html"
    path.write_text("<h1>é</h1>")
    return path


@pytest.fixture
def rig(monkeypatch):
    return Rig(monkeypatch)


def test_the_copy_is_private_and_outlives_the_file(page):
    page.chmod(0o644)
    url = keep(REPO, "repo:feat/a b", str(page), NOW)
    copy = local(url)
    page.unlink()
    assert url.startswith("file:///") and copy.read_text() == "<h1>é</h1>"
    assert copy.parent == state_dir() / "artifacts" / repo_digest(REPO) / "repo-feat-a-b"
    assert copy.name.startswith("20270115T080000Z-") and copy.suffix == ".html"
    assert mode(copy) == 0o600
    assert {mode(d) for d in (copy.parent, *list(copy.parents)[1:3])} == {0o700}
    assert [f.name for f in copy.parent.iterdir()] == [copy.name], "no temp file left"


def test_a_copy_is_never_overwritten(page):
    first = local(keep(REPO, KEY, str(page), NOW))
    inode = first.stat().st_ino
    assert local(keep(REPO, KEY, str(page), NOW)) == first and first.stat().st_ino == inode
    page.write_text("other")
    second = local(keep(REPO, KEY, str(page), NOW))
    third = local(keep(REPO, KEY, str(page), NOW + 1))
    assert len({first, second, third}) == 3 and first.read_text() == "<h1>é</h1>"


def test_a_state_dir_with_a_space_gives_an_encoded_url(page, monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "my state"))
    url = keep(REPO, KEY, str(page), NOW)
    assert "my%20state" in url and local(url).is_file()


@pytest.mark.parametrize("key", ["..", "../../x", "/etc", "é"])
def test_a_work_item_never_names_a_place_outside(page, key):
    copy = local(keep(REPO, key, str(page), NOW))
    assert copy.resolve().parent.parent == pages_dir(REPO).resolve()


def test_what_is_refused(page, tmp_path):
    def refused(path, why):
        with pytest.raises(ValueError, match=why):
            keep(REPO, KEY, path, NOW)

    refused("page.html", "absolute path")
    refused(3, "must be a string")
    refused(f"{tmp_path}/a\0.html", "must be a string")
    text = tmp_path / "page.txt"
    text.write_text("x")
    refused(str(text), "an .html file")
    refused(str(tmp_path / "none.html"), "does not exist")
    link = tmp_path / "link.html"
    link.symlink_to(page)
    refused(str(link), "symlink")
    folder = tmp_path / "dir.html"
    folder.mkdir()
    refused(str(folder), "not a regular file")
    fifo = tmp_path / "fifo.html"
    os.mkfifo(fifo)
    refused(str(fifo), "not a regular file")
    big = tmp_path / "big.html"
    big.write_bytes(b"x" * (MAX_BYTES + 1))
    refused(str(big), "over 5 MB")
    assert not pages_dir(REPO).exists()
    big.write_bytes(b"x" * MAX_BYTES)
    assert local(keep(REPO, KEY, str(big), NOW)).stat().st_size == MAX_BYTES


def test_old_copies_go_unless_a_summary_links_to_them(page):
    old, linked = (keep(REPO, k, str(page), NOW) for k in ("repo:old", "repo:linked"))
    new = keep(REPO, "repo:new", str(page), NOW)
    other_repo = keep("/tmp/other", "repo:old", str(page), NOW)
    for url in (old, linked, other_repo):
        os.utime(local(url), (NOW - KEEP, NOW - KEEP))
    os.utime(local(new), (NOW - KEEP + 60,) * 2)
    assert prune(REPO, [linked, None, "https://example.test"], NOW) == [local(old)]
    assert not local(old).parent.exists(), "nor its empty folder"
    assert all(local(u).is_file() for u in (linked, new, other_repo))
    assert prune("/tmp/none", [], NOW) == []


@pytest.mark.asyncio
async def test_the_engine_prunes_when_it_starts(page, monkeypatch, tmp_path):
    from tests.engine.fakes import make_engine, no_pty, worktree

    no_pty(monkeypatch)
    engine = make_engine([worktree()])
    url = keep(engine.repo_root, KEY, str(page), NOW)
    os.utime(local(url), (1.0, 1.0))
    engine.open_manifest(tmp_path / "m.json")
    await engine.start(ipc=False)
    try:
        assert not local(url).exists()
    finally:
        await engine.stop()


@pytest.mark.asyncio
async def test_a_page_goes_with_a_summary_as_its_file_url(rig, page):
    a1 = await rig.worker(summary=False)
    out = await rig.call("status_report", a1, summary="Did it", artifact_path=str(page))
    url = out["summary"]["artifact_url"]
    assert local(url).read_text() == "<h1>é</h1>" and url.startswith("file:///")
    assert rig.row()["summary"]["artifact_url"] == url


@pytest.mark.asyncio
async def test_a_refused_page_keeps_nothing_of_the_report(rig, page):
    a1 = await rig.worker(summary=False)
    path = str(page)
    for bad, why in (({"artifact_path": path}, "goes with a summary"),
                     ({"summary": " ", "artifact_path": path}, "goes with a summary"),
                     ({"summary": "s", "artifact_path": path,
                       "artifact_url": "https://example.test"}, "not both"),
                     ({"summary": "s", "artifact_path": ""}, "absolute path"),
                     ({"summary": "s", "artifact_path": 3}, "must be a string"),
                     ({"summary": "s", "artifact_path": path + "x.html"}, "does not exist"),
                     # A file:// link is the engine's own to make.
                     ({"summary": "s", "artifact_url": page.as_uri()}, r"http\(s\) link"),
                     ({"summary": "s", "artifact_path": path, "until": "9 days"}, "until")):
        with pytest.raises(ValueError, match=why):
            await rig.call("status_report", a1, note="n", outward={"kind": "tracker"}, **bad)
    overlay = rig.engine.overlay
    assert KEY not in overlay.summaries and KEY not in overlay.reports
    assert not [e for e in overlay.entries(KEY) if e["kind"] == "outward"]
    assert not artifact_pages.pages_dir(rig.engine.repo_root).exists()


# --- a reviewer's page, on its verdict ---


@pytest.mark.asyncio
async def test_a_reviewers_page_goes_with_its_verdict(rig, page):
    record = await reviewed(rig, page_path=str(page))
    page.unlink()
    url = record["page_url"]
    copy = local(url)
    assert copy.read_text() == "<h1>é</h1>" and url.startswith("file:///")
    assert copy.parent == pages_dir(rig.engine.repo_root) / "repo-feat"
    assert rig.review.store.records[KEY][HEAD]["page_url"] == url
    assert rig.row()["risk_review"]["verdict"]["page_url"] == url
    assert rig.engine.status.explain(KEY)["risk_review"]["record"]["page_url"] == url


@pytest.mark.asyncio
async def test_a_verdict_without_a_page_is_as_before(rig):
    record = await reviewed(rig)
    assert record["page_url"] is None
    # One kept by an engine that knew no pages.
    del rig.review.store.records[KEY][HEAD]["page_url"]
    assert rig.row()["risk_review"]["verdict"]["page_url"] is None
    assert rig.review.store.pages() == [None]


@pytest.mark.asyncio
async def test_a_refused_page_refuses_the_verdict_and_it_can_be_sent_again(rig, page, tmp_path):
    await rig.worker()
    await rig.step()
    link = tmp_path / "link.html"
    link.symlink_to(page)
    for bad, why in ((3, "page_path must be a string"), ("page.html", "page_path must be an abs"),
                     ("", "page_path must be an abs"), (str(tmp_path), "page_path must be an .html"),
                     (f"{page}x.html", "page_path does not exist"),
                     (str(link), "page_path is a symlink")):
        with pytest.raises(ValueError, match=why):
            await rig.verdict(page_path=bad)
    assert rig.review.store.records == {} and rig.lines("verdict") == []
    assert not pages_dir(rig.engine.repo_root).exists()
    assert (await rig.verdict(page_path=str(page)))["verdict"]["page_url"]


@pytest.mark.asyncio
@pytest.mark.parametrize("moved", ["head", "cancelled"])
async def test_a_review_that_ended_while_its_page_was_copied_is_refused(
        rig, page, monkeypatch, moved):
    await rig.worker()
    await rig.step()
    real = artifact_pages.keep

    def slow(*args):
        url = real(*args)
        if moved == "head":
            rig.pr(NEXT)
        else:
            rig.review.runs.clear()
        return url

    monkeypatch.setattr(artifact_pages, "keep", slow)
    with pytest.raises(ValueError, match="stale" if moved == "head" else "cancelled"):
        await rig.verdict(page_path=str(page))
    assert rig.review.store.records == {}


@pytest.mark.asyncio
async def test_the_engine_keeps_an_old_page_a_verdict_links_to(page, monkeypatch, tmp_path):
    import json

    from lazyagent.engine.owner_review import verdicts_path
    from tests.engine.fakes import make_engine, no_pty, worktree

    no_pty(monkeypatch)
    engine = make_engine([worktree()])
    linked, other = (keep(engine.repo_root, k, str(page), NOW) for k in (KEY, "repo:other"))
    for url in (linked, other):
        os.utime(local(url), (1.0, 1.0))
    path = verdicts_path(engine.repo_root)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"version": 1, "verdicts": {KEY: {HEAD: {
        "id": "v1", "pr": 7, "sha": HEAD, "at": engine.status.clock(), "verdict": "FULL",
        "owner": {}, "page_url": linked}}}}))
    engine.open_manifest(tmp_path / "m.json")
    await engine.start(ipc=False)
    try:
        assert local(linked).is_file() and not local(other).exists()
    finally:
        await engine.stop()


def test_the_worker_prompt_offers_both():
    assert "artifact_path" in SUMMARY_LINE and "artifact_url" in SUMMARY_LINE
