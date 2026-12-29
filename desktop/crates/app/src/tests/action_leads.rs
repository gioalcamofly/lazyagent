//! A Home line shows what the user has to do, not the channel the news came
//! by: a rule item (a user rule's Review) leads with its own verb, the
//! agent's report behind it is context on the line, the primary button
//! follows the leading item (Approve on a Review, then Open PR), and the expanded line says
//! each thing once (a draft's "review required" is no peer review yet).

use super::*;

fn caps() -> Vec<&'static str> {
    I4E.iter().copied().chain(["rules", "actions", "item_capabilities", "owner_approve"]).collect()
}

fn settle(h: &mut Harness<'static, App>) {
    h.run_steps(3);
    h.state_mut().state.home.cut(crate::app::unix_now());
    h.run_steps(2);
}

const NOTE: &str = "Draft PR ready for your review, CI green, handoff posted";

/// The user's own draft PR: their rule's Review item first, the finished
/// agent's report (needs you) behind it, as the engine sends them.
fn draft_review(tx: &mpsc::Sender<Msg>) {
    let since = crate::app::unix_now() - 600.0;
    let rule = json!({"id": "Rule:owner_review:repo:flags", "occurrence": "Rule:owner_review:repo:flags@1",
                      "kind": "rule", "level": "round", "title": "Review", "label": "#23 Retire old flags",
                      "detail": "", "state": "draft · your review", "work_item": "repo:flags",
                      "worktree_path": "/r/repo-flags", "agent_id": null,
                      "pr": {"number": 23, "title": "Retire old flags", "url": "https://example.com/pull/23"},
                      "job_id": null, "exit_code": null, "blocks_agent": false, "priority": "medium",
                      "since": since, "park": null, "run": null, "class": "quick",
                      "rule_id": "owner_review", "verb": "Review", "delegable": false, "passable": false});
    let report = json!({"id": "Report:/r/repo-flags/a1", "occurrence": "Report:/r/repo-flags/a1@1",
                        "kind": "report", "level": "round", "title": "Agent reports", "label": "Agent a1",
                        "detail": NOTE, "state": format!("needs you: {NOTE}"), "work_item": "repo:flags",
                        "worktree_path": "/r/repo-flags", "agent_id": "a1", "pr": null, "job_id": null,
                        "exit_code": null, "blocks_agent": false, "priority": "medium", "since": since - 60.0,
                        "park": null, "run": null, "class": "quick"});
    let mut row = status_row("flags", "inbox", Some("round"), "you", "draft · your review", 600.0);
    row["rule"] = json!(2);
    row["needs_you"] = json!({"count": 2, "top": rule["id"], "items": [
        {"id": rule["id"], "kind": "rule", "level": "round", "state": rule["state"], "since": since,
         "verb": "Review"},
        {"id": report["id"], "kind": "report", "level": "round", "state": report["state"], "since": since - 60.0}]});
    row["urls"] = json!(["https://example.com/pull/23"]);
    row["pr"] = json!({"number": 23, "state": "OPEN", "review": "REVIEW_REQUIRED", "draft": true,
                       "ci": "green", "mergeable": "MERGEABLE"});
    row["agents"] = json!([{"id": "a1", "status": "completed", "since": since}]);
    row["note"] = json!({"text": NOTE, "by": "agent:a1", "at": since - 60.0, "agent_id": "a1"});
    (row["rule_id"], row["verb"], row["action"]) = (json!("queue"), json!("Review"), json!("open_pr"));
    (row["delegable"], row["passable"]) = (json!(false), json!(false));
    row["approvable"] = json!({"sha": "3f2a9c1e5b7d", "pr": 23, "approved": false});
    for i in [rule, report] {
        tx.send(event("actionable.created", json!({"item": i}))).unwrap();
    }
    tx.send(event("status.updated", json!({"row": row}))).unwrap();
}

fn expand(h: &mut Harness<'static, App>) {
    h.state_mut().state.home.expanded = Some("repo:flags".into());
    h.state_mut().state.home.selected = Some("repo:flags".into());
    h.run_steps(3);
}

#[test]
fn the_rule_leads_with_its_verb_and_the_report_is_context() {
    let (app, tx) = engine_home(&caps());
    let mut h = harness(app);
    fake_engine(&h, |m, p| match m {
        "status_timeline" => Some(json!({"key": p["key"], "since": null, "seen_at": null, "entries": []})),
        _ => None,
    });
    draft_review(&tx);
    settle(&mut h);
    let line = h.state().state.home.lines.get("repo:flags").cloned().unwrap();
    assert_eq!(line.verb(), "Review");
    assert_eq!(line.action(), Some("open_pr"));
    assert_eq!(line.report_context().as_deref(), Some(NOTE));
    // The report is said on the line: no "+1" for it.
    assert_eq!(line.more, 0);
    h.get_by_label("Review");
    h.get_by_label_contains("draft · your review · agent: \"Draft PR ready");
    assert!(h.query_by_label("Read").is_none());

    expand(&mut h);
    // The user's review leads: Approve, then the PR, the terminal after.
    let pr = h.get_by_label("Open PR  (p)").rect();
    let approve = h.get_by_label("Approve  (⇧A)").rect();
    let terminal = h.get_by_label("Open terminal  (o)").rect();
    assert!(approve.min.x < pr.min.x && pr.min.x < terminal.min.x, "{pr:?} {approve:?} {terminal:?}");
    assert!(h.query_by_label("PR  (p)").is_none(), "one button for the PR");
    // Said once: the PR line, with the draft's review in words.
    assert_eq!(h.query_all_by_label_contains("PR #23").count(), 1);
    h.get_by_label_contains("draft PR #23 · no peer review yet · CI green");
    assert!(h.query_by_label_contains("review required").is_none());

    show_more(&mut h);
    // Each item by its own verb: the rule's Review, not "Look".
    h.get_by_label_contains("1. Review · draft · your review · first");
    h.get_by_label_contains("2. Read · needs you: Draft PR ready");
    assert!(h.query_by_label_contains("Look ·").is_none());
    // The report's note is not repeated under the facts.
    assert!(h.query_by_label_contains("notes: \"").is_none());
    assert_eq!(h.query_all_by_label_contains("PR #23").count(), 1);
}

#[test]
fn a_report_alone_leads_with_read_and_the_terminal() {
    let (app, tx) = engine_home(&caps());
    let mut h = harness(app);
    fake_engine(&h, |_, _| None);
    let report = json!({"id": "Report:/r/repo-notes/a1", "occurrence": "Report:/r/repo-notes/a1@1",
                        "kind": "report", "level": "round", "title": "Agent reports", "label": "Agent a1",
                        "detail": "pick a reviewer", "state": "needs you: pick a reviewer",
                        "work_item": "repo:notes", "worktree_path": "/r/repo-notes", "agent_id": "a1",
                        "pr": null, "job_id": null, "exit_code": null, "blocks_agent": false,
                        "priority": "medium", "since": crate::app::unix_now() - 60.0, "park": null,
                        "run": null, "class": "quick"});
    let mut row = status_row("notes", "inbox", Some("round"), "you", "needs you: pick a reviewer", 60.0);
    row["rule"] = json!(2);
    row["needs_you"] = json!({"count": 1, "top": report["id"], "items": [
        {"id": report["id"], "kind": "report", "level": "round", "state": report["state"],
         "since": report["since"]}]});
    row["note"] = json!({"text": "pick a reviewer", "by": "agent:a1", "at": 1.0, "agent_id": "a1"});
    tx.send(event("actionable.created", json!({"item": report}))).unwrap();
    tx.send(event("status.updated", json!({"row": row}))).unwrap();
    settle(&mut h);
    let line = h.state().state.home.lines.get("repo:notes").cloned().unwrap();
    assert_eq!((line.verb(), line.action(), line.report_context()), ("Read", None, None));
    h.get_by_label("Read");
    h.state_mut().state.home.expanded = Some("repo:notes".into());
    h.run_steps(3);
    assert!(h.query_by_label_contains("Open PR").is_none());
    h.get_by_label("Open terminal  (o)");
}

#[test]
fn an_items_verb_is_its_rules_own() {
    let item = |kind: &str, verb: Option<&str>| lazyagent_proto::types::NeedsYouItem {
        id: "x".into(),
        kind: kind.into(),
        level: "round".into(),
        state: String::new(),
        since: 0.0,
        verb: verb.map(str::to_string),
    };
    assert_eq!(crate::home::item_verb(&item("rule", Some("Review")), None), "Review");
    // An older engine lists no verb: the line's, for its top item.
    assert_eq!(crate::home::item_verb(&item("rule", None), Some("Merge")), "Merge");
    assert_eq!(crate::home::item_verb(&item("rule", None), None), "Look");
    assert_eq!(crate::home::item_verb(&item("report", None), Some("Review")), "Read");
    assert_eq!(crate::home::item_verb(&item("ci", None), None), "Fix CI");
}
