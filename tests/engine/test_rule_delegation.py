"""A rule of the user's hands its item to the branch's agent
(``[rule.delegate]``): the brief and its placeholders, the opt-in, once per
key, several turns with a question to the user, how it ends (done, cannot, the
condition, a taken-back one), attempts and the give-up, and a restart."""

from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from lazyagent.config import Config, InboxConfig, load_config
from lazyagent.engine.delegation import RESUME_AFTER
from lazyagent.engine.methods import EngineMethods
from lazyagent.engine.overlay import Overlay
from lazyagent.engine.rules import builtin
from lazyagent.engine.rules.export import catalog_payload
from lazyagent.engine.rules.user import compose, parse_file
from lazyagent.engine.trackers import TrackerFact
from lazyagent.models import AgentState, AgentStatus, CiCheck, PrInfo
from lazyagent.protocol import validation
from tests.engine.fakes import add_session, make_engine, worktree

NOW = 1_700_000_000.0
FEAT = "/tmp/repo-feat"
KEY = "repo:feat"
HEAD = "a" * 40
HEAD2 = "b" * 40

RULES = """
version = 1

[[rule]]
id = "verify"
says = "A person approved it: verify it before it moves on."
when = '''
pr.state == "open" and pr.human_approvals >= 1 and tracker.qa == "pending"
'''
[rule.then]
ball = "you"
verb = "Verify"
state = "approved: verify it"
[rule.delegate]
brief = '''
PR #{pr.number} ({pr.url}) on {item.branch} is approved at {pr.head_sha}.
Task {tracker.key}: {tracker.url}. Reply with {{"ok": true}}.
'''

[[rule]]
id = "in_qa"
after = "verify"
when = 'pr.state == "open" and tracker.qa == "pending"'
[rule.then]
ball = "others"
state = "waiting for QA"
"""


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> float:
        return self.now


def _pr(head: str = HEAD, approved: tuple[str, ...] = ("peer",), **kw) -> PrInfo:
    return PrInfo(7, "Feat", "OPEN", [CiCheck("t", "COMPLETED", "SUCCESS")],
                  "https://example.com/pull/7", review_decision="APPROVED",
                  mergeable="MERGEABLE", head_sha=head, approved_by=list(approved),
                  approvals=tuple((a, "2026-01-02T03:04:05Z") for a in approved), **kw)


def _tracker(qa: str | None = "pending") -> TrackerFact:
    return TrackerFact("jira", "SHOP-12", "https://tracker.example.com/SHOP-12", "T", "In QA",
                       None, "In QA", None, NOW, False, qa=qa)


def catalog_of(text: str):
    composed = compose(builtin(), [parse_file(text, "global", "/rules.toml")])
    return composed.catalog, composed.errors


def _write_rules(text: str) -> None:
    """The user's rules.toml, under the test's XDG dirs (conftest.py)."""
    path = Path(os.environ["XDG_CONFIG_HOME"]) / "lazyagent" / "rules.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _engine(rules: str = RULES, **inbox):
    _write_rules(rules)
    inbox.setdefault("auto_delegate", ["rule:verify"])
    engine = make_engine(
        [worktree("/tmp/repo"), worktree(FEAT, "feat", is_main=False)],
        config=Config(inbox=InboxConfig(**inbox)),
    )
    clock = Clock()
    engine.status.clock = clock
    assert engine.rules.catalog and engine.rules.errors == []
    engine.autodelegate.teammate = AsyncMock(return_value=False)
    engine.worktree_service._pr_infos[FEAT] = _pr()
    engine.trackers.fact = lambda branch: engine.task if branch == "feat" else None
    engine.task = _tracker()
    engine.head_sha = AsyncMock(return_value=HEAD)
    return engine, clock


def _agent(engine, status, agent_id="a1"):
    engine.registry.states.setdefault(FEAT, {})[agent_id] = AgentState(
        status=AgentStatus(status), agent_id=agent_id)
    if agent_id not in engine.agent_ids(FEAT):
        session = MagicMock()
        session.worktree_path, session.agent_id = FEAT, agent_id
        session.running = True
        session.send_input = AsyncMock()
        add_session(engine, session)
        engine._tokens[f"tok-{agent_id}"] = (FEAT, agent_id)
    return engine.get_session(FEAT, agent_id)


async def _pass(engine):
    for _ in range(3):
        engine.status.flush()
        await engine.wait_idle()


async def _turn(engine, status="waiting"):
    """The agent works, then ends its turn."""
    _agent(engine, "running")
    await _pass(engine)
    _agent(engine, status)
    await _pass(engine)


def _sent(session):
    return [c.args[0] for c in session.send_input.await_args_list]


def _row(engine):
    result = engine.status.list()
    validation.validate_result("status_list", result, strict=True)
    return next(r for r in result["rows"] if r["key"] == KEY)


def _items(engine):
    return [i["id"] for i in (_row(engine)["needs_you"] or {}).get("items", ())]


async def _report(engine, **params):
    params["caller"] = "tok-a1"
    validation.validate_params("status_report", params)
    result = await EngineMethods(engine).status_report(params)
    validation.validate_result("status_report", result, strict=True)
    return result


async def _ask(engine):
    result = await EngineMethods(engine).request_decision({
        "caller": "tok-a1", "question": "It passes: mark it as verified?",
        "options": [{"key": "A", "label": "Mark it"}, {"key": "B", "label": "Leave it"}],
        "recommendation": "A", "tried": "ran it", "reversible": "yes",
        "evidence": [{"kind": "url", "url": "https://example.com/run"}],
        "impact_if_wrong": "a second look", "blocking": True})
    return result["decision"]["id"]


# --- The language ------------------------------------------------------------


def _with_delegate(table: str, then: str = 'ball = "you"\nstate = "x"') -> str:
    return (f"[[rule]]\nid = \"v\"\nwhen = 'pr.exists'\n[rule.then]\n{then}\n"
            f"[rule.delegate]\n{table}\n")


@pytest.mark.parametrize("table, then, message, line", [
    ('brief = "PR {pr.numbr}"', None, "no fact 'pr.numbr'; did you mean 'pr.number'?", 8),
    ('brief = "a { b"', None, "a lone '{': write '{{' for a brace", 8),
    ('brief = ""', None, "brief is required", 8),
    ('once = "pr.head_sha"', None, "brief is required", None),
    ('brief = "x"\nonce = "pr.number"', None, "once: expected text", 9),
    ('brief = "x"\nto = "me"', None, "unknown delegate key(s) to", None),
    ('brief = "{gesture.until}"', None, "cannot be put in text", 8),
    ('brief = "{items.count}"', None, "cannot read items.count", None),
    ('brief = "x"', 'ball = "others"\nstate = "x"', "hands over an inbox item", None),
    ('brief = "x"', 'ball = "you"\nstate = "x"\ndelegable = false', "nor delegable = false", None),
])
def test_a_bad_delegate_table_is_an_error_and_the_rule_is_skipped(table, then, message, line):
    catalog, [error] = catalog_of(_with_delegate(table, *([then] if then else [])))
    assert message in error["message"] and error["rule"] == "v"
    assert "v" not in catalog.by_id
    if line is not None:
        assert error["line"] == line


def test_the_catalog_shows_the_brief_and_a_narrowed_rule_keeps_it():
    catalog, _ = catalog_of(RULES)
    rule = catalog.by_id["verify"]
    assert rule.can_delegate and catalog.reads_review
    payload = catalog_payload(catalog, {"files": [], "errors": [], "warnings": []})
    validation.validate_result("rules_catalog", payload, strict=True)
    shown = {r["id"]: r for r in payload["rules"]}
    assert shown["verify"]["delegate"]["once"] is None
    assert "delegate" not in shown["in_qa"] and "delegate" not in shown["merge"]
    repo = parse_file("[[rule]]\nid = \"verify\"\nand_when = 'pr.mine'\n", "repo", "/r.toml")
    both = compose(builtin(), [parse_file(RULES, "global", "/g.toml"), repo])
    assert both.errors == []
    assert both.catalog.by_id["verify"].delegate is rule.delegate \
        or both.catalog.by_id["verify"].delegate == rule.delegate


def test_the_readme_recipe_and_its_opt_in_load(tmp_path):
    readme = (Path(__file__).resolve().parents[2] / "README.md").read_text(encoding="utf-8")
    blocks = re.findall(r"```toml\n(.*?)```", readme, re.S)
    [recipe] = [b for b in blocks if "verify after a person's approval" in b]
    [opt_in] = [b for b in blocks if b.endswith('auto_delegate = ["rule:verify"]\n')]
    (tmp_path / ".lazyagent.toml").write_text(opt_in)
    assert load_config(tmp_path).inbox.auto_delegate == ["rule:verify"]
    catalog, errors = catalog_of(recipe)
    assert errors == []
    assert "tracker.key" in catalog.by_id["verify"].facts


# --- Firing --------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_agent_gets_the_brief_with_its_facts_and_how_to_end_it():
    engine, _ = _engine()
    agent = _agent(engine, "waiting")
    await _pass(engine)
    [text] = _sent(agent)
    assert 'the user\'s rule "verify" hands you this on branch feat, attempt 1 of 2' in text
    assert f"PR #7 (https://example.com/pull/7) on feat is approved at {HEAD}." in text
    assert 'Task SHOP-12: https://tracker.example.com/SHOP-12. Reply with {"ok": true}.' in text
    assert 'status_report(delegation="done"' in text and "stay the user's" in text
    row = _row(engine)
    assert (row["ball"], row["zone"]) == ("agent", "in_flight")
    assert row["state"] == "agent a1 · approved: verify it"
    assert row["auto_delegate"] == "rule verify: agent a1 is on it"
    assert row["delegation"]["rule"] == "verify"


@pytest.mark.asyncio
async def test_a_fact_not_known_reads_unknown_and_its_text_is_never_a_placeholder():
    engine, _ = _engine()
    engine.task = _tracker()
    object.__setattr__(engine.task, "key", "{pr.number}")
    object.__setattr__(engine.task, "url", "")
    agent = _agent(engine, "waiting")
    await _pass(engine)
    assert "Task {pr.number}: (unknown)." in _sent(agent)[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("names", [[], ["ci_red"], ["rule:other"]])
async def test_not_opted_in_it_is_the_users_item_and_delegate_sends_the_same_brief(names):
    engine, _ = _engine(auto_delegate=names)
    agent = _agent(engine, "waiting")
    await _pass(engine)
    assert _sent(agent) == [] and _items(engine) == [f"Rule:verify:{KEY}"]
    engine.delegations.delegate(KEY, text="be quick")
    await _pass(engine)
    [text] = _sent(agent)
    assert "PR #7" in text and "The user adds: be quick" in text and "attempt" not in \
        text.splitlines()[0]
    await _turn(engine)
    assert len(_sent(agent)) == 1, "the user's own: nothing tries again"
    assert _items(engine) == [f"Rule:verify:{KEY}"]


@pytest.mark.asyncio
async def test_once_per_head_and_a_new_commit_fires_it_again():
    engine, _ = _engine()
    agent = _agent(engine, "waiting")
    await _pass(engine)
    _agent(engine, "running")
    await _pass(engine)
    result = await _report(engine, delegation="done", note="all checks pass")
    assert result["delegation"] == {"rule": "verify", "outcome": "done"}
    _agent(engine, "waiting")
    await _pass(engine)
    row = _row(engine)
    # The rule is done with this head: the rule below decides.
    assert (row["ball"], row["state"]) == ("others", "waiting for QA")
    assert row["auto_delegate"] == "rule verify: done by agent a1 · all checks pass"
    assert row["delegation"] is None and len(_sent(agent)) == 1
    why = engine.status.explain(KEY)
    [mine] = [a for a in why["above"] if a["id"] == "verify"]
    assert "already did it" in mine["failed"]

    engine.worktree_service._pr_infos[FEAT] = _pr(HEAD2)
    await _pass(engine)
    assert len(_sent(agent)) == 2 and HEAD2 in _sent(agent)[1]
    assert "attempt 1 of 2" in _sent(agent)[1]


@pytest.mark.asyncio
async def test_the_agents_own_commit_does_not_fire_it_again():
    engine, _ = _engine()
    agent = _agent(engine, "waiting")
    await _pass(engine)
    _agent(engine, "running")
    await _pass(engine)
    engine.head_sha.return_value = HEAD2  # it committed; the PR poll is behind
    await _report(engine, delegation="done", note="ok, evidence pushed")
    _agent(engine, "waiting")
    await _pass(engine)
    engine.worktree_service._pr_infos[FEAT] = _pr(HEAD2)
    await _pass(engine)
    assert len(_sent(agent)) == 1 and _row(engine)["state"] == "waiting for QA"


@pytest.mark.asyncio
async def test_once_may_name_another_key_such_as_the_last_approval():
    rules = RULES.replace("[[rule]]\nid = \"in_qa\"",
                          "once = 'pr.last_approval'\n\n[[rule]]\nid = \"in_qa\"")
    engine, _ = _engine(rules)
    agent = _agent(engine, "waiting")
    await _pass(engine)
    _agent(engine, "running")
    await _pass(engine)
    await _report(engine, delegation="done")
    _agent(engine, "waiting")
    engine.worktree_service._pr_infos[FEAT] = _pr(HEAD2)
    await _pass(engine)
    assert len(_sent(agent)) == 1, "a new commit is not a new approval"
    pr = _pr(HEAD2)
    pr.approvals = (("peer", "2026-02-02T00:00:00Z"),)
    engine.worktree_service._pr_infos[FEAT] = pr
    await _pass(engine)
    assert len(_sent(agent)) == 2


@pytest.mark.asyncio
async def test_the_limits_of_auto_delegation_hold(caplog):
    engine, _ = _engine(auto_delegate_max_per_day=1)
    agent = _agent(engine, "waiting")
    engine.autodelegate.teammate = AsyncMock(return_value=True)
    await _pass(engine)
    assert _sent(agent) == [], "a teammate's branch"

    engine, _ = _engine()
    agent = _agent(engine, "waiting")
    engine.task = None
    await _pass(engine)
    await EngineMethods(engine).status_gesture(
        {"key": KEY, "kind": "park", "until": "indefinite"})
    engine.task = _tracker()
    await _pass(engine)
    assert _sent(agent) == [], "parked"

    engine, _ = _engine(auto_delegate_max_per_day=1)
    agent = _agent(engine, "waiting")
    await _pass(engine)
    await _turn(engine)
    assert len(_sent(agent)) == 1, "the day's cap"

    engine, _ = _engine(auto_delegate=["rule:nope"])
    _agent(engine, "waiting")
    await _pass(engine)
    assert "no rule of that id" in caplog.text


@pytest.mark.asyncio
async def test_with_no_agent_one_is_spawned_with_the_brief(monkeypatch):
    engine, _ = _engine()

    async def spawn(path, instruction=None, **kw):
        _agent(engine, "running", "a2")
        spawned.append(instruction)
        return engine.get_agent(path, "a2")

    spawned: list[str] = []
    monkeypatch.setattr(engine, "spawn_agent", spawn)
    await _pass(engine)
    [text] = spawned
    assert "PR #7" in text
    d = engine.delegations.get(KEY)
    assert (d["agent"], d["phase"], d["held"]) == ("a2", "on_it", "")
    assert _sent(engine.get_session(FEAT, "a2")) == [], "its instruction, no letter too"


# --- Several turns, with the user --------------------------------------------------


@pytest.mark.asyncio
async def test_it_stays_on_it_while_the_agent_waits_for_the_user():
    engine, clock = _engine()
    agent = _agent(engine, "waiting")
    await _pass(engine)
    _agent(engine, "running")
    await _pass(engine)
    decision = await _ask(engine)
    _agent(engine, "waiting")
    await _pass(engine)
    clock.now += 3 * RESUME_AFTER
    await _pass(engine)
    row = _row(engine)
    assert row["zone"] == "inbox", "the brief leads the row"
    assert row["auto_delegate"] == "rule verify: agent a1 waits for you"
    assert (row["delegation"]["phase"], row["delegation"]["waits"]) == ("on_it", "a decision")
    assert f"Rule:verify:{KEY}" not in _items(engine)
    assert len(_sent(agent)) == 1

    await EngineMethods(engine).decision_answer({"id": decision, "choice": "A"})
    engine.status.flush()
    assert engine.delegations.get(KEY)["phase"] == "on_it", "answered, not run again yet"
    await _turn(engine)
    # It ended that turn with nothing said: now it is a failed attempt.
    assert "attempt 2 of 2" in _sent(agent)[-1]
    assert "Your last turn ended without saying" in _sent(agent)[-1]


@pytest.mark.asyncio
async def test_an_answer_the_agent_never_acts_on_is_not_waited_for_forever():
    engine, clock = _engine()
    agent = _agent(engine, "waiting")
    await _pass(engine)
    _agent(engine, "running")
    await _pass(engine)
    decision = await _ask(engine)
    _agent(engine, "waiting")
    await _pass(engine)
    engine.decisions.close(engine.decisions.store[decision], "withdrawn", clock.now, "a1", "gone")
    await _pass(engine)
    assert engine.delegations.get(KEY)["phase"] == "on_it"
    clock.now += RESUME_AFTER
    await _pass(engine)
    assert "attempt 2 of 2" in _sent(agent)[-1]


@pytest.mark.asyncio
async def test_background_work_keeps_it():
    engine, _ = _engine()
    agent = _agent(engine, "waiting")
    await _pass(engine)
    _agent(engine, "running")
    await _pass(engine)
    await _report(engine, ball="agent", note="suite running", until="45m")
    _agent(engine, "waiting")
    await _pass(engine)
    assert engine.delegations.get(KEY)["phase"] == "on_it" and len(_sent(agent)) == 1


# --- How it ends ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_two_turns_with_no_end_give_it_up_to_the_user():
    engine, _ = _engine()
    agent = _agent(engine, "waiting")
    await _pass(engine)
    await _turn(engine)
    await _turn(engine)
    await _pass(engine)
    assert len(_sent(agent)) == 2
    [brief] = engine.decisions.list()
    assert brief["source"] == "auto_delegate" and brief["holder"] == "user"
    assert brief["brief"]["question"].startswith("Rule verify: no agent got it done")
    row = _row(engine)
    assert row["auto_delegate"] == "rule verify: given up, yours now (agent a1)"
    assert f"Rule:verify:{KEY}" in _items(engine)
    # A late "done" still counts, and the engine's brief goes with it.
    _agent(engine, "running")
    await _pass(engine)
    await _report(engine, delegation="done", note="done after all")
    _agent(engine, "waiting")
    await _pass(engine)
    assert _row(engine)["state"] == "waiting for QA"
    assert engine.decisions.store[brief["id"]]["state"] == "resolved"


@pytest.mark.asyncio
async def test_cannot_goes_to_the_user_at_once():
    engine, _ = _engine()
    agent = _agent(engine, "waiting")
    await _pass(engine)
    _agent(engine, "running")
    await _pass(engine)
    with pytest.raises(ValueError, match="say why"):
        await _report(engine, delegation="cannot")
    with pytest.raises(ValueError, match="leave ball and needs_user out"):
        await _report(engine, delegation="done", ball="others")
    await _report(engine, delegation="cannot", note="no access to the staging site")
    _agent(engine, "waiting")
    await _pass(engine)
    assert len(_sent(agent)) == 1
    [brief] = engine.decisions.list()
    assert "agent a1 cannot do it" in brief["brief"]["question"]
    assert "it said: no access to the staging site" in brief["brief"]["tried"]


@pytest.mark.asyncio
async def test_it_ends_when_the_condition_no_longer_holds():
    engine, _ = _engine()
    agent = _agent(engine, "waiting")
    await _pass(engine)
    engine.task = _tracker("tested")
    await _turn(engine)
    row = _row(engine)
    assert row["delegation"] is None and engine.decisions.list() == []
    assert row["auto_delegate"] == \
        "rule verify: ended with agent a1 when its condition stopped holding"
    # Back for the same head: the user's, not fired twice.
    engine.task = _tracker()
    await _pass(engine)
    assert len(_sent(agent)) == 1 and _items(engine) == [f"Rule:verify:{KEY}"]


@pytest.mark.asyncio
async def test_settled_by_the_user_while_the_agent_waits_for_them():
    engine, clock = _engine()
    _agent(engine, "waiting")
    await _pass(engine)
    _agent(engine, "running")
    await _pass(engine)
    await _ask(engine)
    _agent(engine, "waiting")
    await _pass(engine)
    engine.task = _tracker("tested")
    await _pass(engine)
    assert engine.delegations.get(KEY) is not None, "a fact may flicker"
    clock.now += RESUME_AFTER
    await _pass(engine)
    assert engine.delegations.get(KEY) is None
    assert engine.rule_runs.get(KEY, "verify")["outcome"] == "cleared"


@pytest.mark.asyncio
async def test_taken_back_it_is_the_users_and_does_not_fire_again():
    engine, _ = _engine()
    agent = _agent(engine, "waiting")
    await _pass(engine)
    await EngineMethods(engine).status_gesture({"key": KEY, "kind": "clear"})
    await _pass(engine)
    assert len(_sent(agent)) == 1 and _items(engine) == [f"Rule:verify:{KEY}"]
    assert _row(engine)["auto_delegate"] == "rule verify: you took it back from agent a1"
    with pytest.raises(ValueError, match="took rule verify's work back"):
        await _report(engine, delegation="done")


@pytest.mark.asyncio
async def test_an_agent_with_no_such_work_cannot_end_any():
    engine, _ = _engine(auto_delegate=[])
    _agent(engine, "running")
    await _pass(engine)
    with pytest.raises(ValueError, match="you have none"):
        await _report(engine, delegation="done", note="x")
    assert KEY not in engine.overlay.reports, "nothing is kept of a refused report"


# --- A restart ------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_restart_neither_fires_again_nor_forgets_an_attempt(tmp_path):
    engine, _ = _engine()
    engine.overlay.open(tmp_path / "status.json")
    _agent(engine, "waiting")
    await _pass(engine)
    engine.overlay.save()
    kept = Overlay()
    kept.open(tmp_path / "status.json")
    assert kept.rule_runs == engine.overlay.rule_runs

    # Stopped with it: the next attempt, on the agent there now.
    engine, _ = _engine()
    engine.overlay.rule_runs, engine.overlay.delegations = kept.rule_runs, kept.delegations
    agent = _agent(engine, "waiting", "a2")
    await _pass(engine)
    assert "attempt 2 of 2" in _sent(agent)[0]

    # Done before the restart: nothing.
    kept.rule_runs[KEY]["verify"]["outcome"] = "done"
    engine, _ = _engine()
    engine.overlay.rule_runs = kept.rule_runs
    agent = _agent(engine, "waiting")
    await _pass(engine)
    assert _sent(agent) == [] and _row(engine)["state"] == "waiting for QA"


# --- An edited rules.toml ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_delegate_table_added_to_a_running_engine_fires_on_the_next_pass_once():
    table = RULES[RULES.index("[rule.delegate]"):RULES.index("[[rule]]\nid = \"in_qa\"")]
    engine, _ = _engine(RULES.replace(table, ""))
    agent = _agent(engine, "waiting")
    await _pass(engine)
    assert _sent(agent) == [] and _items(engine) == [f"Rule:verify:{KEY}"]
    _write_rules(RULES)
    await _pass(engine)
    [text] = _sent(agent)
    assert "attempt 1 of 2" in text and "PR #7" in text


@pytest.mark.asyncio
async def test_an_edited_brief_is_for_the_next_key_not_sent_again_for_this_one():
    engine, _ = _engine()
    agent = _agent(engine, "waiting")
    await _pass(engine)
    _agent(engine, "running")
    await _pass(engine)
    # While the agent has it, and once it is done with it.
    _write_rules(RULES.replace("PR #{pr.number}", "Edited: PR #{pr.number}"))
    await _pass(engine)
    assert "Edited: PR" in engine.rules.catalog.by_id["verify"].delegate.brief
    await _report(engine, delegation="done", note="ok")
    _agent(engine, "waiting")
    await _pass(engine)
    _write_rules(RULES.replace("PR #{pr.number}", "Edited again: PR #{pr.number}"))
    await _pass(engine)
    assert len(_sent(agent)) == 1 and _row(engine)["state"] == "waiting for QA"
    engine.worktree_service._pr_infos[FEAT] = _pr(HEAD2)
    await _pass(engine)
    assert len(_sent(agent)) == 2 and "Edited again: PR #7" in _sent(agent)[1]


# --- With the user's approval from Home (engine/approval_delivery.py) ------------------


async def _approve(engine, sha=HEAD):
    engine.worktree_service.github.set_installed(False)
    await EngineMethods(engine).owner_approve({"key": KEY, "sha": sha, "source": "home"})


def _kinds(session):
    """What the agent was typed, in order: approvals and briefs."""
    return re.findall(r"^(Owner approval|lazyagent: the user's rule)",
                      "\n".join(_sent(session)), re.M)


APPROVAL, BRIEF = "Owner approval", "lazyagent: the user's rule"


async def _both_wait(engine, clock):
    """A brief, then an approval, for an agent that turned busy; the
    approval's last look, which reads the PR again, waits for ``read``."""
    agent = _agent(engine, "waiting")
    engine.notices.blocked = lambda slot, keys=(): True
    await _pass(engine)
    _agent(engine, "running")
    await _approve(engine)
    await engine.wait_idle()
    mailbox = engine.first_responder.mailbox
    assert [x.tag for x in mailbox._letters] == [f"delegate:{KEY}", f"approval:{KEY}"]
    del engine.notices.blocked
    clock.now += 60
    reading, read = asyncio.Event(), asyncio.Event()

    async def slow(path, *, refresh=False):
        reading.set()
        await read.wait()
        return engine.worktree_service.pr_info(path)

    engine.worktree_service.ensure_pr_info = slow
    _agent(engine, "waiting")
    engine.status.flush()
    await reading.wait()
    assert _sent(agent) == []
    return agent, read


@pytest.mark.asyncio
async def test_a_brief_and_an_approval_that_wait_together_both_arrive_in_order():
    engine, clock = _engine()
    agent, read = await _both_wait(engine, clock)
    engine.status.flush()  # a pass during the last look posts neither again
    read.set()
    await _pass(engine)
    assert _kinds(agent) == [BRIEF, APPROVAL]
    assert engine.overlay.delegations[KEY]["sent_at"] == clock.now
    assert engine.owner_approvals.of_key(KEY)["delivery"]["state"] == "sent"
    await _turn(engine)
    assert "attempt 2 of 2" in _sent(agent)[-1], "its turn's end counts as after any brief"


@pytest.mark.asyncio
async def test_a_brief_goes_though_the_approval_with_it_no_longer_holds():
    engine, clock = _engine()
    agent, read = await _both_wait(engine, clock)
    pr = _pr()
    pr.state = "MERGED"
    engine.worktree_service._pr_infos[FEAT] = pr
    read.set()
    await engine.wait_idle()
    assert _kinds(agent) == [BRIEF]
    assert engine.owner_approvals.of_key(KEY)["delivery"]["state"] == "closed"


@pytest.mark.asyncio
async def test_a_brief_taken_back_during_the_last_look_is_not_typed():
    engine, clock = _engine()
    agent, read = await _both_wait(engine, clock)
    assert engine.delegations.clear(KEY)
    read.set()
    await _pass(engine)
    assert _kinds(agent) == [APPROVAL]
    assert engine.rule_runs.get(KEY, "verify")["outcome"] == "taken_back"


@pytest.mark.parametrize("once, fires", [
    (None, False), ("pr.last_approval", False), ("pr.owner_approved_sha", True)])
@pytest.mark.asyncio
async def test_an_approval_from_home_fires_only_a_rule_whose_once_reads_it(once, fires):
    """``pr.last_approval`` is the reviewers' on GitHub; the user's own is
    ``pr.owner_approved_sha``."""
    rules = RULES if once is None else RULES.replace(
        "[[rule]]\nid = \"in_qa\"", f"once = '{once}'\n\n[[rule]]\nid = \"in_qa\"")
    engine, _ = _engine(rules)
    agent = _agent(engine, "waiting")
    await _pass(engine)
    want = [] if fires else [BRIEF]  # nothing to fire once for yet
    assert _kinds(agent) == want
    if not fires:
        _agent(engine, "running")
        await _pass(engine)
        await _report(engine, delegation="done")
        _agent(engine, "waiting")
        await _pass(engine)

    await _approve(engine)
    await _pass(engine)
    want += [APPROVAL, BRIEF] if fires else [APPROVAL]
    assert _kinds(agent) == want
    if not fires:
        return
    _agent(engine, "running")
    await _pass(engine)
    await _report(engine, delegation="done")
    _agent(engine, "waiting")
    await _approve(engine)  # the same head again: nothing new
    await _pass(engine)
    assert _kinds(agent) == want
    engine.worktree_service._pr_infos[FEAT] = _pr(HEAD2)
    await _pass(engine)
    assert _kinds(agent) == want, "a new head is not approved yet"
    await _approve(engine, HEAD2)
    await _pass(engine)
    assert _kinds(agent) == want * 2


# --- [inbox] auto_delegate --------------------------------------------------------------


@pytest.mark.asyncio
async def test_auto_delegate_takes_rule_names(tmp_path):
    (tmp_path / ".lazyagent.toml").write_text(
        '[inbox]\nauto_delegate = ["ci_red", "rule:verify", "rule:", "rule:No Good", 3]\n')
    assert load_config(tmp_path).inbox.auto_delegate == ["ci_red", "rule:verify"]
    engine = make_engine([worktree(str(tmp_path))], repo_root=str(tmp_path))
    engine.worktree_service.repo_root = str(tmp_path)
    methods = EngineMethods(engine)
    params = {"auto_delegate": ["rule:verify", "agent_dead"]}
    validation.validate_params("inbox_config_set", params)
    result = await methods.inbox_config_set(params)
    validation.validate_result("inbox_config_set", result, strict=True)
    assert result["auto_delegate"] == ["rule:verify", "agent_dead"]
    with pytest.raises(ValueError, match="or rule:<id>"):
        await methods.inbox_config_set({"auto_delegate": ["rule:No Good"]})
