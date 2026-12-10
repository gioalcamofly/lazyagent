"""The v1 schemas and the stdlib validator."""

from __future__ import annotations

import pytest

from lazyagent.protocol import EVENTS, validation
from lazyagent.protocol.validation import SchemaValidationError, validate

# One representative payload per §4e event.
ACTIONABLE = {
    "id": "Approval:/r/a1", "occurrence": "Approval:/r/a1@1.0", "kind": "approval",
    "level": "now", "title": "Needs approval", "label": "Agent a1", "detail": "Bash",
    "state": "approve: Bash", "work_item": "r:feat", "worktree_path": "/r", "agent_id": "a1",
    "pr": None, "job_id": None, "exit_code": None, "blocks_agent": True, "priority": "medium",
    "since": 1.0, "park": None, "class": "quick", "decision_id": None, "run": None,
}

DECISION = {
    "id": "d1", "key": "r:feat", "worktree_path": "/r", "agent": "a1", "holder": "user",
    "replaces": None, "state": "open", "valid": True, "class": "deep", "blocking": False,
    "brief": {
        "question": "Retries: fixed or exponential?",
        "options": [{"key": "A", "label": "Exponential"}, {"key": "B", "label": "Fixed"}],
        "recommendation": "A", "tried": "fixed: 3/30 time out",
        "evidence": [{"kind": "diff", "path": "src/retry.py", "sha": "abc123"}],
        "reversible": "yes", "impact_if_wrong": "slower failures",
    },
    "invalid": [], "problems": [], "sha": "abc123", "created_at": 1.0, "closed_at": None,
    "answer": None,
}

CLAIM = {
    "key": "r:feat", "holder": "orchestrator", "at": 1.0, "until": 7201.0, "by": "user",
    "allowed": ["relay", "mark"],
}

EVENT_SAMPLES = {
    "agent.status": {
        "seq": 3, "time": 1700000000.5, "worktree_path": "/r", "agent_id": "a1",
        "label": "Agent 1", "status": "waiting", "previous_status": "running", "detail": "",
    },
    "agent.updated": {
        "worktree_path": "/r", "agent_id": "a1", "status": "running", "confidence": "high",
        "detail": "Bash",
    },
    "agent.spawned": {
        "worktree_path": "/r", "agent_id": "a2", "session_id": "s-7", "label": "Agent 2",
        "session_name": "r-a2", "kind": "agent",
    },
    "agent.exited": {
        "worktree_path": "/r", "agent_id": "a2", "session_id": "s-7", "exit_code": 0,
        "stopped": False,
    },
    "worktrees.changed": [
        {
            "path": "/r", "branch": None, "head": "abc", "is_main": True, "is_bare": False,
            "agent_status": "no_agent", "agents": [],
        }
    ],
    "git_status.updated": {
        "/r": {"dirty_count": 1, "ahead": 0, "behind": 2, "has_upstream": True,
               "last_commit_subject": "fix"},
    },
    "pr_info.updated": {
        "path": "/r",
        "pr_info": {
            "number": 12, "title": "t", "state": "OPEN", "url": "https://x/12",
            "review_decision": "", "mergeable": "MERGEABLE",
            "checks": [{"name": "ci", "status": "COMPLETED", "conclusion": "success"}],
        },
    },
    "stream.resized": {"stream_id": 1, "rows": 50, "cols": 200, "offset": 4096},
    "stream.reset": {"stream_id": 1, "rows": 50, "cols": 200, "offset": 8192},
    "stream.closed": {"stream_id": 1, "session_id": "s3", "offset": 9000, "exit_code": 0},
    "engine.notice": {"severity": "warning", "message": "gh is not installed"},
    "job.started": {"job_id": "j1", "title": "Create worktree feat", "command": "make wt"},
    "job.output": {"job_id": "j1", "text": "Preparing worktree\n"},
    "job.finished": {"job_id": "j1", "exit_code": None},
    "engine.shutdown": {"reason": "lazyagent engine stop"},
    "engine.restored": {
        "restored": [
            {
                "id": "3f2a9c1d0b7e", "worktree_path": "/r", "agent_id": "a2",
                "session_id": "s1", "label": "Agent 2", "session_name": "r-a2",
                "kind": "agent", "resumed": "conversation",
            },
        ],
        "failed": [{"id": "9d8c7b6a5f4e", "reason": "Unknown worktree: /gone"}],
    },
    "restorable.changed": {
        "agents": [
            {
                "id": "3f2a9c1d0b7e", "worktree_path": "/r", "agent_id": "a2", "kind": "agent",
                "provider": "claude", "label": "Agent 2", "session_name": "r-a2",
                "skip_permissions": False, "conversation_id": None, "instruction": None,
                "started_at": 1699990000.0, "engine_id": None, "ended_at": 1699999000.0,
            },
        ],
    },
    "notes.updated": {
        "worktree_path": "/r", "agent_id": "a2", "notes_id": "3f2a9c1d0b7e", "rev": 4,
        "size": 312, "by": "user", "sections": ["Decisions"],
    },
    "notes.removed": {
        "notes_id": "3f2a9c1d0b7e", "worktree_path": "/r", "agent_id": "a2",
        "reason": "orphaned",
    },
    "review.replied": {
        "reply_id": "r0a1b2c3d4e5", "comment_id": "c1a2b3", "worktree_path": "/r",
        "agent_id": "a1", "text": "Renamed it.", "at": 1700000000.0,
    },
    "status.updated": {
        "row": {
            "key": "r:feat", "repo": "r", "branch": "feat", "worktree_path": "/r-feat",
            "title": "feat", "urls": [], "zone": "in_flight", "level": None, "ball": "agent",
            "priority": "medium", "state": "working", "rule": 9, "blocks_agent": False,
            "needs_you": None, "agents": [{"id": "a1", "status": "running", "since": 1.0}],
            "pr": None, "note": None, "gesture": None, "claim": None, "stale": False,
            "changed_at": 1.0,
            "fingerprint": "0123456789ab",
        },
    },
    "status.removed": {"key": "r:feat"},
    "actionable.created": {"item": ACTIONABLE},
    "actionable.updated": {"item": {**ACTIONABLE, "detail": "Edit"}},
    "actionable.resolved": {
        "id": "Approval:/r/a1", "occurrence": "Approval:/r/a1@1.0", "reason": "dismissed",
    },
    "orchestrator.claim": {"claim": CLAIM},
    "orchestrator.released": {
        "key": "r:feat", "outcome": "done", "note": "rebased", "claim": CLAIM,
    },
    "orchestrator.lapsed": {"key": "r:feat", "reason": "expired", "claim": CLAIM},
    "orchestrator.hold": {"hold": {
        "key": "r:feat", "holder": "orchestrator", "at": 1.0, "until": 7201.0,
        "by": "orchestrator", "note": "waiting on the merge", "auto": False,
    }},
    "status.timeline": {
        "key": "r:feat",
        "entry": {"at": 1.0, "kind": "commit", "actor": "engine", "text": "commit abc123", "ref": "abc123"},
    },
    "decision.created": {"decision": DECISION},
    "decision.resolved": {"decision": {**DECISION, "state": "withdrawn", "closed_at": 2.0}},
    "decision.answered": {"decision": {
        **DECISION, "holder": "orchestrator", "state": "answered", "closed_at": 2.0,
        "answer": {"choice": "A", "label": "Exponential", "reason": "3/30 time out",
                   "presence": "away", "at": 2.0},
        "answered_by": "orchestrator", "revertible": True,
        "inverse": [{"kind": "git_reset", "sha": "abc123", "branch": "feat"}],
    }},
    "decision.explain": {"explain": {
        "target": "d1", "id": "d1", "key": "repo:feat", "kind": "explain", "route": "owner",
        "to": "agent:a1", "agent": "a1", "worktree_path": "/r", "state": "answered",
        "asked_at": 1.0, "sent_at": 1.5, "text": "A backs off.", "by": "agent:a1",
        "answered_at": 2.0, "truncated": False,
    }},
    "hierarchy.changed": {"change": "item_moved", "key": "repo:feat", "from": "billing",
                          "to": "bugs", "by": "user", "at": 1.0},
    "rules.changed": {"files": [{"scope": "global", "path": "/c/rules.toml", "exists": True,
                                 "hash": "ab" * 32, "applied": "current", "rules": 2}],
                      "rules": 38},
    "github.updated": {"available": False, "since": 1699990000.0,
                       "error": "error connecting to api.github.com",
                       "retry_at": 1699990060.0, "pr_data_at": 1699989940.0},
    "rules.errors": {"errors": [{"scope": "global", "file": "/c/rules.toml", "line": 7,
                                 "rule": "merge", "message": "rule merge when: no fact 'x'",
                                 "fallback": "skipped; the built-in is in force"}]},
    "ui.command": {"command": "focus_agent", "worktree_path": "/r", "agent_id": None},
    "ui.view_changed": {
        "worktree_path": "/r", "orchestrator": False, "agent_id": "a1", "focus": "agent",
        "modal": None,
    },
}


def test_all_schema_files_load_with_supported_keywords():
    assert validation.schema_files() == [
        "envelope.json", "events.json", "handshake.json", "methods.json",
    ]
    for name in validation.schema_files():
        validation.load_schema(name)


def test_events_constant_matches_schema():
    assert set(EVENTS) == set(validation.event_names()) == set(EVENT_SAMPLES)


@pytest.mark.parametrize("event", sorted(EVENT_SAMPLES))
def test_event_samples_are_valid(event):
    validation.validate_event(event, EVENT_SAMPLES[event], strict=True)


def test_pr_info_may_be_null():
    validation.validate_event("pr_info.updated", {"path": "/r", "pr_info": None}, strict=True)


@pytest.mark.parametrize(
    ("event", "data", "match"),
    [
        ("agent.status", {**EVENT_SAMPLES["agent.status"], "status": "dancing"}, "anyOf"),
        ("agent.exited", {"worktree_path": "/r", "agent_id": "a"}, "session_id"),
        ("git_status.updated", {"/r": {"dirty_count": "1", "ahead": 0, "behind": 0}}, "integer"),
        ("stream.resized", {"stream_id": 1, "rows": 0, "cols": 80, "offset": 0}, "minimum"),
        ("engine.notice", {"severity": "loud", "message": ""}, "not one of"),
    ],
)
def test_invalid_events_are_rejected(event, data, match):
    with pytest.raises(SchemaValidationError, match=match):
        validation.validate_event(event, data, strict=True)


def test_errors_point_at_the_offending_field():
    with pytest.raises(SchemaValidationError) as info:
        validation.validate_result(
            "list_agents",
            {"worktree_path": "/r", "agents": [{"agent_id": "a1", "label": "", "session_name": "",
                                                 "status": "running", "confidence": "sure", "detail": ""}]},
            strict=True,
        )
    assert info.value.path == "$.agents[0].confidence"


def test_lenient_mode_ignores_unknown_fields_strict_mode_does_not():
    data = {"worktree_path": "/r", "agents": [], "new_field": 1}
    validation.validate_result("list_agents", data)
    with pytest.raises(SchemaValidationError, match="not declared"):
        validation.validate_result("list_agents", data, strict=True)


@pytest.mark.parametrize(
    ("method", "result"),
    [
        ("get_agent_status", {"worktree_path": "/r", "agent_id": "a1", "status": "dancing",
                              "confidence": "sure", "detail": ""}),
        ("send_agent_input", {"worktree_path": "/r", "agent_id": "a1", "status": "sent",
                              "status_before": "dancing", "cursor": 0, "delivery": "queued"}),
    ],
)
def test_open_enums_take_any_string_on_the_wire_but_not_in_strict_mode(method, result):
    validation.validate_result(method, result)
    with pytest.raises(SchemaValidationError, match="not a known value"):
        validation.validate_result(method, result, strict=True)


def test_open_enums_still_require_a_string():
    with pytest.raises(SchemaValidationError, match="string"):
        validation.validate_result(
            "get_agent_status",
            {"worktree_path": "/r", "agent_id": "a1", "status": 3, "detail": ""},
        )


def test_unknown_event_status_is_tolerated_on_the_wire():
    validation.validate_event("agent.status", {**EVENT_SAMPLES["agent.status"], "status": "dancing"})


def test_v1_additions_are_optional_and_typed():
    validation.validate_params(
        "spawn_agent",
        {"worktree_path": "/r", "kind": "orchestrator", "env": {"PATH": "/bin"}},
        strict=True,
    )
    with pytest.raises(SchemaValidationError, match="string"):
        validation.validate_params("spawn_agent", {"worktree_path": "/r", "env": {"N": 1}})


@pytest.mark.parametrize(
    ("value", "schema", "ok"),
    [
        (True, {"type": "integer"}, False),
        (1, {"type": "number"}, True),
        (1.0, {"const": 1}, True),
        (True, {"const": 1}, False),
        (None, {"type": ["string", "null"]}, True),
        ([1, "a"], {"type": "array", "items": {"type": "integer"}}, False),
        ([], {"type": "array", "minItems": 1}, False),
        ("x", {"oneOf": [{"type": "string"}, {"minLength": 1}]}, False),
        (3, {"oneOf": [{"type": "string"}, {"type": "integer"}]}, True),
        ({"a": 1}, {"additionalProperties": {"type": "string"}}, False),
        ({}, False, False),
    ],
)
def test_validator_keywords(value, schema, ok):
    if ok:
        validate(value, schema, doc="methods.json")
    else:
        with pytest.raises(SchemaValidationError):
            validate(value, schema, doc="methods.json")


def test_unsupported_keywords_are_refused(tmp_path, monkeypatch):
    (tmp_path / "bad.json").write_text('{"$defs": {"x": {"type": "string", "pattern": "^a"}}}')
    monkeypatch.setattr(validation, "SCHEMA_DIR", tmp_path)
    validation.load_schema.cache_clear()
    try:
        with pytest.raises(ValueError, match="unsupported schema keywords.*pattern"):
            validation.load_schema("bad.json")
    finally:
        validation.load_schema.cache_clear()
