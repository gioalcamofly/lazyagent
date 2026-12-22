"""A running engine applies an edited rule file at once: the next pass, the
next ``status_list`` and ``--why`` read the new text (engine/rules/hub.py).
The files are real, under the test's XDG dirs (conftest.py)."""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

import pytest

from lazyagent.config import Config
from lazyagent.engine.engine import Engine
from lazyagent.engine.rules import hub as hub_module
from lazyagent.engine.rules.hub import RULES_CHANGED, RULES_ERRORS, digest
from tests.protocol.golden_cases import _call, _status_engine

KEY = "repo:docs-index"
HUB_LOG = "lazyagent.engine.rules.hub"


def rules(when: str, state: str = "mine", head: str = "") -> str:
    return (f"{head}[[rule]]\nid = \"mine\"\nwhen = '{when}'\n[rule.then]\n"
            f"ball = \"others\"\nstate = \"{state}\"\n")


# The same size, one true on the row and one not.
OPEN = rules('pr.number == 14')
SHUT = rules('pr.number == 41')


@pytest.fixture
def path() -> Path:
    path = Path(os.environ["XDG_CONFIG_HOME"]) / "lazyagent" / "rules.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


@pytest.fixture
def engine():
    engine = _status_engine()
    # Within COALESCE of the last pass, as when a client asks twice.
    engine.status._started = True
    return engine


def why(engine) -> dict:
    return asyncio.run(_call(engine, "rules_explain", {"key": KEY}))[2]["result"]


def mine(explained: dict) -> dict | None:
    """The rule "mine" in an explain: matched, or above the match."""
    if explained["rule"]["id"] == "mine":
        return explained["rule"]
    above = explained["above"] + (explained.get("item_rule") or {}).get("above", [])
    return next((a for a in above if a["id"] == "mine"), None)


def listed(engine) -> dict:
    return {r["key"]: r for r in engine.status.list()["rows"]}[KEY]


def lines(caplog, level: int) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == HUB_LOG and r.levelno == level]


def test_the_size_does_not_tell_the_two_apart():
    assert len(OPEN) == len(SHUT)


def test_why_reads_the_file_as_it_is_now(engine, path):
    path.write_text(SHUT)
    assert listed(engine)["state"] != "mine"
    assert mine(why(engine))["line"] == 1
    path.write_text("# moved down\n" + OPEN)
    explained = why(engine)
    assert (explained["rule"]["id"], explained["rule"]["line"]) == ("mine", 2)
    # The row is the new rule's too, not only its explanation.
    assert engine.status.row(KEY)["state"] == "mine"


def test_status_list_reads_the_file_as_it_is_now(engine, path):
    path.write_text(OPEN)
    assert listed(engine)["state"] == "mine"
    path.write_text(SHUT)
    assert listed(engine)["state"] != "mine"


def test_the_next_pass_and_the_catalog_read_the_file_as_it_is_now(engine, path):
    path.write_text(SHUT)
    engine.status.flush()
    path.write_text(OPEN)
    assert engine.status.flush()[KEY]["state"] == "mine"
    path.write_text(rules("false"))
    payload = asyncio.run(_call(engine, "rules_catalog", {}))[2]["result"]
    assert next(r for r in payload["rules"] if r["id"] == "mine")["when"] == "false"


def test_a_file_with_the_same_size_and_timestamp_is_read_again(engine, path):
    path.write_text(SHUT)
    os.utime(path, (1, 1))
    assert listed(engine)["state"] != "mine"
    path.write_text(OPEN)
    os.utime(path, (1, 1))
    assert listed(engine)["state"] == "mine"
    # Replaced (an editor's rename), again with that timestamp.
    new = path.with_suffix(".new")
    new.write_text(SHUT)
    os.utime(new, (1, 1))
    new.replace(path)
    assert listed(engine)["state"] != "mine"


@pytest.mark.parametrize("bad", [b"[[rule]\nbroken", b"# \xff\n"])
def test_an_invalid_file_keeps_the_last_good_rules_and_says_so_once(engine, path, caplog, bad):
    caplog.set_level(logging.INFO, HUB_LOG)
    path.write_text(OPEN)
    engine.status.flush()
    caplog.clear()
    path.write_bytes(bad)
    for _ in range(3):
        engine.status.flush()
        assert mine(why(engine)) is not None
    assert engine.status.row(KEY)["state"] == "mine"
    [warning] = lines(caplog, logging.WARNING)
    assert str(path) in warning and "the last good version is in force" in warning
    [error] = engine.rules.errors
    assert error["fallback"] == "the last good version is in force"
    assert engine.rules.files[0]["applied"] == "last_good"
    path.write_text(SHUT)
    engine.status.flush()
    assert engine.rules.errors == [] and engine.status.row(KEY)["state"] != "mine"


def test_a_reload_that_fails_keeps_the_rules_and_says_so_once(engine, path, caplog, monkeypatch):
    path.write_text(OPEN)
    engine.status.flush()

    def broken(*args):
        raise RuntimeError("boom")

    with monkeypatch.context() as m:
        m.setattr(hub_module, "compose", broken)
        path.write_text(SHUT)
        for _ in range(3):
            assert engine.status.flush()[KEY]["state"] == "mine"
    assert len(lines(caplog, logging.ERROR)) == 1
    assert "boom" in engine.rules.errors[0]["message"]
    path.write_text(SHUT + "\n")
    assert engine.status.flush()[KEY]["state"] != "mine"
    assert engine.rules.errors == []


def test_each_reload_is_one_info_line(engine, path, caplog):
    caplog.set_level(logging.INFO, HUB_LOG)
    path.write_text(SHUT)
    engine.status.flush()
    caplog.clear()
    engine.status.flush()
    assert lines(caplog, logging.INFO) == []
    path.write_text(OPEN)
    for _ in range(3):
        engine.status.flush()
    [line] = lines(caplog, logging.INFO)
    assert str(path) in line and digest(OPEN)[:12] in line and "1 rule" in line


def test_a_change_of_only_the_outputs_or_the_review_table_is_a_change(engine, path):
    path.write_text(OPEN)
    engine.status.flush()
    seen = []
    engine.events.subscribe(seen.append, {RULES_CHANGED, RULES_ERRORS})
    path.write_text(rules("pr.number == 14", "ours"))
    assert engine.rules.check()
    assert engine.status.flush()[KEY]["state"] == "ours"
    review = '[review]\nnot_human = ["Robot"]\ngenerated_paths = ["map.json"]\n'
    path.write_text(review + OPEN)
    engine.status.flush()
    assert engine.status.catalog.not_human == {"robot"}
    assert engine.worktree_service.base_merges.generated_paths == ("map.json",)
    assert [e.event for e in seen] == [RULES_CHANGED, RULES_CHANGED]


def test_edited_ci_tables_drop_the_verdicts_made_with_the_old_ones(engine, path):
    from lazyagent.engine.actions import ActionsHub

    tests = ActionsHub("/r").tests
    path.write_text(OPEN)
    tests.config = engine.status.catalog.ci
    tests._memo["row"] = None
    path.write_text(OPEN + "# only a comment\n")
    engine.status.flush()
    tests.config = engine.status.catalog.ci
    assert tests._memo
    path.write_text(OPEN + '[ci.check."*/tests.yml/unit"]\ntests_from = ["log:pytest"]\n')
    engine.status.flush()
    tests.config = engine.status.catalog.ci
    assert tests.config.checks and not tests._memo


def test_an_edited_repo_file_waits_for_its_allow_and_then_applies(engine, tmp_path, monkeypatch):
    monkeypatch.setattr(hub_module, "repo_path", lambda root: tmp_path / "repo-rules.toml")
    path = tmp_path / "repo-rules.toml"
    path.write_text(SHUT)
    engine.rules.allow(digest(SHUT))
    assert listed(engine)["state"] != "mine"
    path.write_text(OPEN)
    assert listed(engine)["state"] != "mine"
    assert engine.rules.errors[0]["pending"] == digest(OPEN)
    engine.rules.allow(digest(OPEN))
    assert listed(engine)["state"] == "mine"


@pytest.mark.asyncio
async def test_a_started_engine_applies_an_edit_without_waiting_for_its_timer(tmp_path, path):
    from tests.engine.test_worktree_watch import Manager, Repo

    repo = Repo(tmp_path)
    path.write_text(rules("false"))
    engine = Engine(str(repo.root), manager_factory=Manager, persist_ids=False,
                    config_loader=lambda _: Config())
    await engine.start(ipc=False)
    try:
        await engine.wait_idle()
        engine.status.flush()
        path.write_text(rules("true "))
        explained = engine.status.explain("repo:feat")
        assert explained["rule"]["id"] == "mine"
        assert engine.status.row("repo:feat")["state"] == "mine"
    finally:
        await engine.stop()
