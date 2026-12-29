//! A row the orchestrator handed back with a note ("Decide: …") whose draft
//! PR waits for the user's review: Approve is the next step's main action,
//! and Open terminal never is with no agent alive.

use super::*;

const HEAD: &str = "3f2a9c1e5b7d40a8c6e2f1b0d9a8c7e6f5d4c3b2";
const KEY: &str = "repo:export-retries";
const NOTE: &str = "FOCUSED, only small details left";
const APPROVE: &str = "Approve · ⇧A";
const TERMINAL: &str = "Open terminal · o";

fn item(kind: &str, id: &str, title: &str, state: &str, since: f64) -> serde_json::Value {
    json!({"id": id, "occurrence": format!("{id}@1"), "kind": kind, "level": "round", "title": title,
           "label": "#41 Retry the export when the storage is busy", "detail": "", "state": state, "work_item": KEY,
           "worktree_path": "/r/repo-export-retries", "agent_id": null,
           "pr": {"number": 41, "title": "Retry the export when the storage is busy",
                  "url": "https://example.com/pull/41"},
           "job_id": null, "exit_code": null, "blocks_agent": false, "priority": "medium", "since": since,
           "park": null, "run": null, "class": "quick", "delegable": false, "passable": false})
}

fn verdict(verdict: &str, stale: bool) -> serde_json::Value {
    json!({"state": "verdict", "text": "", "seen_ok": verdict == "AUTO_OK" && !stale,
           "verdict": {"id": "v1", "verdict": verdict, "reason": "Retries touch the export job's counters.",
                       "sha": HEAD, "at": crate::app::unix_now() - 240.0, "stale": stale, "critical_paths": 2,
                       "questions": 0, "overrides": []}})
}

/// The verdict in full, as the open card reads it.
fn explained(key: &serde_json::Value) -> serde_json::Value {
    let mut full = verdict("FOCUSED", false);
    full["record"] = json!({"id": "v1", "verdict": "FOCUSED", "sha": HEAD, "critical_paths": [
        {"path": "src/retry.py", "lines": "3-4", "gate": "", "check": "A retried export is counted once."},
        {"path": "src/storage/client.py", "lines": "88", "gate": "", "check": "A 4xx is not retried."}],
        "questions": [], "missing": [], "overrides": [], "gates": [], "ceiling": "FOCUSED", "pr": 41,
        "reason": full["verdict"]["reason"]});
    json!({"key": key, "rule": null, "risk_review": full})
}

/// The handed-back item alone on an approvable draft with green CI, no
/// verdict and no agent; its item, and its row.
fn handed_back() -> (serde_json::Value, serde_json::Value) {
    let since = crate::app::unix_now() - 600.0;
    let back = item("delegation", &format!("Delegation:{KEY}"), "Handed back", NOTE, since);
    let mut row = status_row("export-retries", "inbox", Some("round"), "you", NOTE, 600.0);
    row["needs_you"] = json!({"count": 1, "top": back["id"], "items": [
        {"id": back["id"], "kind": "delegation", "level": "round", "state": NOTE, "since": since}]});
    row["urls"] = json!(["https://example.com/pull/41"]);
    row["pr"] =
        json!({"number": 41, "state": "OPEN", "review": "", "ci": "green", "mergeable": "MERGEABLE", "draft": true});
    row["agents"] = json!([]);
    row["note"] = json!({"text": NOTE, "by": "orchestrator", "at": since, "agent_id": null});
    (row["rule_id"], row["verb"]) = (json!("queue"), json!("Decide"));
    (row["delegable"], row["passable"]) = (json!(false), json!(false));
    row["approvable"] = json!({"sha": HEAD, "pr": 41, "approved": false});
    row["summary"] = json!({"text": "Exports now retry when the storage is busy.", "artifact_url": null,
                            "agent": "a1", "at": since});
    (back, row)
}

/// The row with the user's Review rule behind the handed-back item.
fn with_review_rule(row: &mut serde_json::Value) {
    let since = row["needs_you"]["items"][0]["since"].clone();
    row["needs_you"]["count"] = json!(2);
    row["needs_you"]["items"].as_array_mut().unwrap().push(json!({
        "id": format!("Rule:owner_review:{KEY}"), "kind": "rule", "level": "round",
        "state": "review 2 critical paths", "since": since, "verb": "Review"}));
}

/// A wide Home with the row open in its pane.
fn open(edit: impl FnOnce(&mut serde_json::Value)) -> Harness<'static, App> {
    let caps: Vec<&str> = I4E
        .iter()
        .copied()
        .chain(["rules", "actions", "item_capabilities", "owner_approve", "owner_review"])
        .chain([crate::home_view::F_ROW_FIELDS])
        .collect();
    let (app, tx) = engine_home(&caps);
    let mut h = headless().with_size([1720.0, 960.0]).build_ui_state(|ui, app: &mut App| app.draw(ui), app);
    fake_engine(&h, |m, p| (m == "rules_explain").then(|| explained(&p["key"])));
    let (back, mut row) = handed_back();
    edit(&mut row);
    tx.send(event("actionable.created", json!({"item": back}))).unwrap();
    tx.send(event("status.updated", json!({"row": row}))).unwrap();
    h.run_steps(3);
    h.state_mut().state.home.cut(crate::app::unix_now());
    h.state_mut().state.home.selected = Some(KEY.into());
    h.state_mut().state.home.expanded = Some(KEY.into());
    h.run_steps(6);
    assert_eq!(h.state().state.home.lines[KEY].verb(), "Decide", "the handed-back item leads");
    h
}

/// The next step's buttons, from the left: those between its header and
/// the facts.
fn next_step(h: &Harness<'static, App>) -> Vec<&'static str> {
    let (top, bottom) = (h.get_by_label("NEXT STEP").rect().max.y, h.get_by_label("FACTS").rect().min.y);
    let mut found: Vec<(f32, &str)> = ["Seen · approve this head · ⇧S", APPROVE, TERMINAL, "Dismiss · x", "PR · p"]
        .into_iter()
        .filter_map(|b| Some((h.query_by_label(b)?.rect(), b)))
        .filter(|(r, _)| r.min.y > top && r.max.y < bottom)
        .map(|(r, b)| (r.min.x, b))
        .collect();
    found.sort_by(|a, b| a.0.total_cmp(&b.0));
    found.into_iter().map(|(_, b)| b).collect()
}

#[test]
fn a_handed_back_draft_with_a_verdict_is_approved_from_its_next_step() {
    let mut h = open(|row| {
        with_review_rule(row);
        row["risk_review"] = verdict("FOCUSED", false);
    });
    assert_eq!(next_step(&h), [APPROVE]);
    // The orchestrator's note stays: in the next step, and as a fact.
    assert!(h.query_by_label_contains(&format!("Decide: {NOTE}")).is_some());
    h.get_by_label("Agent says");
    assert!(h.query_by_label_contains(&format!("\"{NOTE}\"")).is_some());
    let calls = fake_engine(&h, |_, _| None);
    h.get_by_label(APPROVE).click();
    h.run_steps(3);
    let [sent] = calls_of(&calls, "owner_approve").try_into().unwrap();
    assert_eq!((&sent["key"], &sent["sha"]), (&json!(KEY), &json!(HEAD)));
}

#[test]
fn a_verdict_or_a_review_rule_alone_is_enough() {
    let h = open(|row| row["risk_review"] = verdict("FOCUSED", false));
    assert_eq!(next_step(&h), [APPROVE]);
    let h = open(with_review_rule);
    assert_eq!(next_step(&h), [APPROVE]);
    // An AUTO_OK can still be taken as seen, first.
    let h = open(|row| row["risk_review"] = verdict("AUTO_OK", false));
    assert_eq!(next_step(&h), ["Seen · approve this head · ⇧S", APPROVE]);
}

#[test]
fn the_terminal_leads_only_with_an_agent_alive() {
    for (agents, leads) in [
        (json!([]), false),
        (json!([{"id": "a1", "status": "completed", "since": 1.0}]), false),
        (json!([{"id": "a1", "status": "waiting", "since": 1.0}]), true),
        (json!([{"id": "a1", "status": "running", "since": 1.0}]), true),
    ] {
        let h = open(|row| row["agents"] = agents.clone());
        // Nothing else takes its place, and it is still there to click.
        assert_eq!(next_step(&h), if leads { vec![TERMINAL] } else { vec![] }, "{agents}");
        h.get_by_label(TERMINAL);
    }
}

/// With no reviewer's verdict on this head and no Review rule, a
/// handed-back row is as before: the terminal of its agent, no Approve.
#[test]
fn without_a_verdict_or_a_review_rule_nothing_changes() {
    let agent = json!([{"id": "a1", "status": "waiting", "since": 1.0}]);
    for risk in [json!(null), verdict("FOCUSED", true)] {
        let h = open(|row| {
            row["agents"] = agent.clone();
            row["risk_review"] = risk.clone();
        });
        assert_eq!(next_step(&h), [TERMINAL], "{risk}");
        assert!(h.query_by_label(APPROVE).is_none(), "{risk}");
    }
    // Nor once this head is approved.
    let h = open(|row| {
        row["agents"] = agent.clone();
        row["risk_review"] = verdict("FOCUSED", false);
        row["approvable"]["approved"] = json!(true);
    });
    assert_eq!(next_step(&h), [TERMINAL]);
}

#[test]
fn a_line_answered_in_place_keeps_its_answer_first() {
    let h = open(|row| {
        with_review_rule(row);
        row["risk_review"] = verdict("FOCUSED", false);
        row["agents"] = json!([{"id": "a1", "status": "running", "since": 1.0}]);
    });
    let mut l = h.state().state.home.lines[KEY].clone();
    assert!(l.approve_leads() && l.terminal_leads());
    for kind in ["approval", "question", "decision"] {
        l.top.as_mut().unwrap().kind = kind.into();
        assert!(!l.approve_leads() && !l.terminal_leads(), "{kind}");
    }
}

/// Something the branch's agent could fix, with none alive: its restore is
/// the main action, and Approve goes before it on a head to review.
#[test]
fn a_restore_leads_with_no_agent_unless_the_head_waits_for_review() {
    let restore = "Restore agent and delegate";
    for reviewed in [false, true] {
        let mut h = open(|row| {
            row["delegable"] = json!(true);
            row["delegates"] = json!([format!("Delegation:{KEY}")]);
            if reviewed {
                row["risk_review"] = verdict("FOCUSED", false);
            }
        });
        h.state_mut().state.restorable =
            vec![serde_json::from_value(restorable("e1", "/r/repo-export-retries", "a1", "agent")).unwrap()];
        h.run_steps(3);
        let (button, facts) = (h.get_by_label(restore).rect(), h.get_by_label("FACTS").rect());
        assert_eq!(button.max.y < facts.min.y, !reviewed, "in the next step");
        assert_eq!(next_step(&h), if reviewed { vec![APPROVE] } else { vec![] });
    }
}

#[test]
fn on_a_narrow_home_approve_comes_first_too() {
    let mut h = open(|row| row["risk_review"] = verdict("FOCUSED", false));
    h.set_size(egui::vec2(1000.0, 960.0));
    h.run_steps(6);
    assert!(!h.state().state.home.pane_on);
    let (approve, terminal) = (h.get_by_label("Approve  (⇧A)").rect(), h.get_by_label("Open terminal  (o)").rect());
    assert!(approve.min.x < terminal.min.x, "{approve:?} {terminal:?}");
}

/// A NOT_READY of this head goes back to the author: Approve does not lead,
/// with a Review rule or without; ⇧A still approves. One of an older commit
/// says nothing of this head.
#[test]
fn a_not_ready_verdict_does_not_lead_with_approve() {
    for rule in [false, true] {
        let mut h = open(|row| {
            row["agents"] = json!([{"id": "a1", "status": "waiting", "since": 1.0}]);
            row["risk_review"] = verdict("NOT_READY", false);
            if rule {
                with_review_rule(row);
            }
        });
        assert_eq!(next_step(&h), [TERMINAL], "rule: {rule}");
        let calls = fake_engine(&h, |_, _| None);
        h.key_press_modifiers(egui::Modifiers::SHIFT, egui::Key::A);
        h.run_steps(3);
        assert_eq!(calls_of(&calls, "owner_approve").len(), 1, "rule: {rule}");
        // Led by the Review rule itself: Approve is there, not first.
        let mut l = h.state().state.home.lines[KEY].clone();
        let top = l.top.as_mut().unwrap();
        (top.kind, top.verb) = ("rule".into(), Some("Review".into()));
        assert!(l.verb() == "Review" && !l.approve_leads());
    }
    let h = open(|row| {
        with_review_rule(row);
        row["risk_review"] = verdict("NOT_READY", true);
    });
    assert_eq!(next_step(&h), [APPROVE]);
}

/// `$TMPDIR/lazyagent-desktop-handed-back.png` (offscreen; skipped without
/// a GPU unless LAZYAGENT_REQUIRE_GPU).
#[test]
fn handed_back_screenshot() {
    let mut h = open(|row| {
        with_review_rule(row);
        row["risk_review"] = verdict("FOCUSED", false);
    });
    match h.render() {
        Ok(image) => image.save(std::env::temp_dir().join("lazyagent-desktop-handed-back.png")).unwrap(),
        Err(e) if std::env::var("LAZYAGENT_REQUIRE_GPU").as_deref() == Ok("1") => panic!("{e}"),
        Err(e) => eprintln!("skipped: {e}"),
    }
}
