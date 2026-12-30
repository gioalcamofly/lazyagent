//! The review card of a wide Home (feature `owner_review`): the agent's
//! summary first, the reviewer's verdict with the places to look at (each
//! opens the diff there) and its questions, and "Seen · approve this head"
//! (⇧S), only for an AUTO_OK of the current head with a summary.

use super::*;

pub(super) const HEAD: &str = "3f2a9c1e5b7d40a8c6e2f1b0d9a8c7e6f5d4c3b2";
/// A window whose Home has its detail pane.
pub(super) const WIDE: f32 = 1720.0;
pub(super) const KEY: &str = "repo:export-retries";
const SEEN: &str = "Seen · approve this head";
const SUMMARY: &str = "Exports now **retry** when the storage answers `429`, up to 5 times.\n\n\
     - Backoff doubles from 1 s, with jitter\n- The job's log says each retry\n\n\
     Checked with the unit tests and one real export; see the [run](https://example.com/runs/12).";

pub(super) fn caps() -> Vec<&'static str> {
    I4E.iter()
        .copied()
        .chain(["rules", "actions", "item_capabilities", "owner_approve", "owner_review"])
        .chain([crate::home_view::F_ROW_FIELDS])
        .collect()
}

/// A verdict of the head as the engine keeps it (`rules_explain`).
fn record(verdict: &str) -> serde_json::Value {
    let mut r = json!({"id": format!("v-{verdict}"), "verdict": verdict, "sha": HEAD, "critical_paths": [],
        "questions": [], "missing": [], "overrides": [], "gates": [], "ceiling": "FOCUSED", "pr": 41});
    r["overrides"] = json!([{"check": "draft", "team_value": "not ready", "stage_value": "ignored"}]);
    match verdict {
        "FOCUSED" => {
            r["reason"] = json!("Retries touch the export job's billing counters.");
            r["critical_paths"] = json!([
                {"path": "src/retry.py", "lines": "3-4", "gate": "billing", "check": "A retried export is counted once."},
                {"path": "src/storage/client.py", "lines": "88", "gate": "", "check": "429 and 503 only: a 4xx must not retry."},
                {"path": "migrations/0042_export_attempts.sql", "lines": "", "gate": "schema", "check": "The new column has a default."}]);
            r["questions"] = json!([
                {"id": "Q1", "file_line": "src/retry.py:4", "text": "Is 5 attempts enough for the nightly export?", "author_clearable": false},
                {"id": "Q2", "file_line": "tests/test_retry.py:12", "text": "No test covers the last attempt failing.", "author_clearable": true}]);
        }
        "NOT_READY" => {
            r["reason"] = json!("CI has not finished on this commit.");
            r["missing"] = json!(["CI green on this commit", "A test of the last attempt failing"]);
        }
        _ => r["reason"] = json!("Docs and logs only; no gate is touched."),
    }
    r
}

fn risk(state: &str, verdict: Option<&str>, stale: bool, seen_ok: bool) -> serde_json::Value {
    let now = crate::app::unix_now();
    let verdict = verdict.map(|v| {
        let r = record(v);
        let n = |k: &str| r[k].as_array().unwrap().len();
        json!({"id": r["id"], "verdict": v, "reason": r["reason"], "sha": HEAD, "at": now - 240.0, "stale": stale,
               "critical_paths": n("critical_paths"), "questions": n("questions"), "overrides": r["overrides"]})
    });
    let mut out = json!({"state": state, "text": "", "verdict": verdict, "seen_ok": seen_ok});
    match state {
        "running" => {
            out["text"] = json!("reviewer a2 reads 9b8a7c6");
            (out["agent_id"], out["started_at"]) = (json!("a2"), json!(now - 180.0));
        }
        "failed" => out["text"] = json!("no reviewer: it ended twice without a verdict"),
        "waiting" => out["text"] = json!("no reviewer: the agent has not reported a summary"),
        _ => {}
    }
    out
}

/// The cases of the card, by name: the state text of the user's rules, the
/// row's risk_review, and whether there is a summary.
fn case(name: &str) -> (&'static str, serde_json::Value, bool) {
    match name {
        "auto-ok" => ("low risk: summary, then Seen", risk("verdict", Some("AUTO_OK"), false, true), true),
        "focused" => ("review 3 critical paths", risk("verdict", Some("FOCUSED"), false, false), true),
        "not-ready" => ("not ready for review", risk("verdict", Some("NOT_READY"), false, false), true),
        "running" => ("a reviewer is reading it", risk("running", None, false, false), true),
        "stale" => ("a reviewer is reading it", risk("running", Some("AUTO_OK"), true, false), true),
        "failed" => ("draft · your review", risk("failed", None, false, false), true),
        "no-summary" => ("draft · your review", risk("waiting", None, false, false), false),
        _ => unreachable!("{name}"),
    }
}

fn pr() -> serde_json::Value {
    json!({"number": 41, "state": "OPEN", "review": "", "ci": "green", "mergeable": "MERGEABLE", "draft": true})
}

/// The user's draft in the Round, as `case` says.
pub(super) fn draft(tx: &mpsc::Sender<Msg>, name: &str) {
    let since = crate::app::unix_now() - 600.0;
    let (state, risk, summary) = case(name);
    let id = "Rule:owner_review:repo:export-retries";
    let item = json!({"id": id, "occurrence": format!("{id}@1"), "kind": "rule", "level": "round", "title": "Review",
        "label": "#41 Retry the export when the storage is busy", "detail": "", "state": state, "work_item": KEY,
        "worktree_path": "/r/repo-export-retries", "agent_id": null,
        "pr": {"number": 41, "title": "Retry the export when the storage is busy", "url": "https://example.com/pull/41"},
        "job_id": null, "exit_code": null, "blocks_agent": false, "priority": "medium", "since": since,
        "park": null, "run": null, "class": "quick", "rule_id": "owner_review", "verb": "Review",
        "delegable": false, "passable": false});
    let mut row = status_row("export-retries", "inbox", Some("round"), "you", state, 600.0);
    row["needs_you"] = json!({"count": 1, "top": id, "items": [
        {"id": id, "kind": "rule", "level": "round", "state": state, "since": since}]});
    row["urls"] = json!(["https://example.com/pull/41"]);
    row["pr"] = pr();
    row["agents"] = json!([{"id": "a1", "status": "waiting", "since": since}]);
    (row["rule_id"], row["verb"], row["action"]) = (json!("owner_review"), json!("Review"), json!("open_pr"));
    row["approvable"] = json!({"sha": HEAD, "pr": 41, "approved": false});
    row["risk_review"] = risk;
    if summary {
        row["summary"] =
            json!({"text": SUMMARY, "artifact_url": "https://example.com/report", "agent": "a1", "at": since});
    }
    tx.send(event("actionable.created", json!({"item": item}))).unwrap();
    tx.send(event("status.updated", json!({"row": row}))).unwrap();
}

/// The other lines of the list.
fn others(tx: &mpsc::Sender<Msg>) {
    let mut search = status_row("search-filters", "in_flight", None, "agent", "working", 240.0);
    search["agents"] = json!([{"id": "a3", "status": "running", "since": crate::app::unix_now() - 900.0}]);
    let mut docs = status_row("docs-index", "in_flight", None, "others", "waiting for peer review", 5400.0);
    docs["pr"] =
        json!({"number": 38, "state": "OPEN", "review": "REVIEW_REQUIRED", "ci": "green", "mergeable": "MERGEABLE"});
    docs["risk_review"] = risk("verdict", Some("FULL"), false, false);
    for r in [search, docs] {
        tx.send(event("status.updated", json!({"row": r}))).unwrap();
    }
}

/// The row once the approval was told and the agent marked the PR ready.
pub(super) fn moved_on(tx: &mpsc::Sender<Msg>) {
    let mut row = status_row("export-retries", "in_flight", None, "others", "waiting for peer review", 1.0);
    row["pr"] = pr();
    (row["pr"]["draft"], row["pr"]["review"]) = (json!(false), json!("REVIEW_REQUIRED"));
    row["urls"] = json!(["https://example.com/pull/41"]);
    (_, row["risk_review"], _) = case("auto-ok");
    row["risk_review"]["seen_ok"] = json!(false);
    row["summary"] =
        json!({"text": SUMMARY, "artifact_url": null, "agent": "a1", "at": crate::app::unix_now() - 600.0});
    tx.send(event("actionable.resolved", json!({"id": "Rule:owner_review:repo:export-retries"}))).unwrap();
    tx.send(event("status.updated", json!({"row": row}))).unwrap();
}

pub(super) fn engine(h: &Harness<'static, App>, verdict: &'static str) -> Calls {
    fake_engine(h, move |m, p| match m {
        "rules_explain" => {
            let mut full = risk("verdict", Some(verdict), false, false);
            full["record"] = record(verdict);
            Some(json!({"key": p["key"], "rule": null, "risk_review": full}))
        }
        "owner_seen" => Some(json!({"key": p["key"], "sha": HEAD, "source": "home", "seen_auto_ok": true,
                                    "delivery": {"state": "sent", "agent_id": "a1", "at": null, "text": "agent a1 is told"}})),
        "get_diff" => Some(json!({"worktree_path": p["worktree_path"], "diff": diff_text(), "truncated": false})),
        _ => None,
    })
}

/// A long file, whose lines 60 and 61 changed, then src/retry.py.
fn diff_text() -> String {
    let mut out = String::from(
        "diff --git a/src/long.py b/src/long.py\n--- a/src/long.py\n+++ b/src/long.py\n@@ -1,80 +1,81 @@\n",
    );
    for n in 1..=80 {
        out.push_str(&format!(" line {n}\n"));
        if n == 59 {
            out.push_str("+added 60\n");
        }
    }
    out + "diff --git a/src/retry.py b/src/retry.py\n--- a/src/retry.py\n+++ b/src/retry.py\n@@ -1,3 +1,5 @@\n import time\n \n+ATTEMPTS = 5\n+DELAY = 1.0\n END = 0\n"
}

/// Home with the case's card open; `verdict` is what the engine explains.
pub(super) fn open(name: &str, width: f32, dark: bool) -> (Harness<'static, App>, mpsc::Sender<Msg>, Calls) {
    let (mut app, tx) = engine_home(&caps());
    app.state.look_from = crate::app::unix_now();
    let mut h = headless().with_size([width, 960.0]).build_ui_state(|ui, app: &mut App| app.draw(ui), app);
    h.run_steps(2);
    if dark != (h.state().state.theme.kind == ThemeKind::Dark) {
        let ctx = h.ctx.clone();
        h.state_mut().state.toggle_theme(&ctx);
    }
    let calls = engine(
        &h,
        match name {
            "focused" => "FOCUSED",
            "not-ready" => "NOT_READY",
            _ => "AUTO_OK",
        },
    );
    draft(&tx, name);
    others(&tx);
    h.run_steps(3);
    h.state_mut().state.home.cut(crate::app::unix_now());
    h.state_mut().state.home.selected = Some(KEY.into());
    h.state_mut().state.home.expanded = Some(KEY.into());
    h.run_steps(6);
    (h, tx, calls)
}

pub(super) fn has(h: &Harness<'static, App>, text: &str) -> bool {
    h.query_all_by_label_contains(text).next().is_some()
}

#[test]
fn seen_shows_only_for_an_auto_ok_of_this_head_with_a_summary() {
    let names = ["auto-ok", "focused", "not-ready", "running", "stale", "failed", "no-summary"];
    // One column, then with the detail pane.
    for (name, width) in names.iter().flat_map(|n| [(*n, 1400.0), (*n, WIDE)]) {
        let (mut h, _tx, calls) = open(name, width, true);
        let shows = h.query_all_by_label_contains(SEEN).next().is_some();
        assert_eq!(shows, name == "auto-ok", "{name}");
        assert!(name == "auto-ok" || !has(&h, "approve this head"), "{name}: no dead button either");
        h.key_press_modifiers(egui::Modifiers::SHIFT, egui::Key::S);
        h.run_steps(3);
        let sent = calls_of(&calls, "owner_seen");
        if name == "auto-ok" {
            assert_eq!(sent, [json!({"key": KEY, "sha": HEAD, "source": "home"})]);
        } else {
            assert!(sent.is_empty(), "{name}");
            assert!(!h.state().state.toasts.is_empty(), "{name}: ⇧S says why not");
        }
        assert!(h.state().state.dialog.is_none(), "⇧S is not s (Spawn)");
    }
}

#[test]
fn approve_leads_a_review_unless_the_verdict_is_not_ready() {
    for (name, leads) in [("focused", true), ("not-ready", false)] {
        let (h, _tx, _) = open(name, WIDE, true);
        let (approve, pr) = (h.get_by_label("Approve · ⇧A").rect(), h.get_by_label("Open PR · p").rect());
        let facts = h.get_by_label("FACTS").rect();
        assert!(approve.max.y < facts.min.y, "{name}: in the next step");
        // The PR is main, before Approve; else it is among the others.
        assert_eq!(pr.min.y > facts.max.y, leads, "{name}");
        assert!(leads || pr.min.x < approve.min.x, "{name}");
    }
}

#[test]
fn the_engine_alone_does_not_make_an_odd_row_seen() {
    let line = |edit: &dyn Fn(&mut serde_json::Value)| {
        let mut row = status_row("export-retries", "inbox", Some("round"), "you", "x", 60.0);
        row["risk_review"] = risk("verdict", Some("AUTO_OK"), false, true);
        row["summary"] = json!({"text": "Did it", "artifact_url": null, "agent": "a1", "at": 1.0});
        edit(&mut row);
        let row: lazyagent_proto::types::StatusRow = serde_json::from_value(row).unwrap();
        let rows = [(row.key.clone(), row)].into_iter().collect();
        crate::home::engine_lines(&rows, &Default::default(), &Default::default(), 0.0).remove(0)
    };
    assert_eq!(line(&|_| ()).seen_sha(), Some(HEAD));
    assert_eq!(line(&|r| r["summary"] = json!(null)).seen_sha(), None);
    assert_eq!(line(&|r| r["risk_review"]["seen_ok"] = json!(false)).seen_sha(), None);
    assert_eq!(line(&|r| r["risk_review"]["verdict"]["stale"] = json!(true)).seen_sha(), None);
    assert_eq!(line(&|r| r["risk_review"]["verdict"]["verdict"] = json!("FULL")).seen_sha(), None);
    assert_eq!(line(&|r| r["risk_review"]["state"] = json!("running")).seen_sha(), None);
    assert_eq!(line(&|r| r["risk_review"] = json!(null)).seen_sha(), None);
}

#[test]
fn seen_is_an_approval_with_its_undo_and_the_row_moves_on() {
    let (mut h, tx, calls) = open("auto-ok", 1400.0, true);
    h.get_by_label_contains(SEEN).click();
    h.run_steps(3);
    assert_eq!(calls_of(&calls, "owner_seen").len(), 1);
    assert!(calls_of(&calls, "owner_approve").is_empty());
    let undo = h.state().state.undo.clone().expect("an Undo");
    assert_eq!(undo.text, "Seen: approved export-retries #41 at 3f2a9c1 · agent a1 is told");
    moved_on(&tx);
    h.run_steps(4);
    assert!(home_names(&h, crate::home::Zone::Flight).iter().any(|n| n.starts_with("export-retries")));
    assert!(home_names(&h, crate::home::Zone::Round).is_empty());
    assert!(h.query_by_label_contains(SEEN).is_none());
    h.key_press_modifiers(egui::Modifiers::CTRL, egui::Key::Z);
    h.run_steps(3);
    assert_eq!(calls_of(&calls, "owner_approval_revoke"), [json!({"key": KEY, "sha": HEAD, "undo": true})]);
}

#[test]
fn the_card_says_the_summary_first_then_the_verdict_and_its_state() {
    let (h, _tx, calls) = open("focused", 1400.0, true);
    let y = |text: &str| h.query_all_by_label_contains(text).map(|n| n.rect().min.y).fold(f32::MAX, f32::min);
    let order =
        ["SUMMARY", "Backoff doubles", "REVIEWER", "Retries touch the export", "src/retry.py:3-4", "Is 5 attempts"];
    for pair in order.windows(2) {
        assert!(y(pair[0]) < y(pair[1]), "{pair:?}");
    }
    assert!(y("Stage overrides: draft: ignored here, not ready for the team") > y("No test covers"));
    assert_eq!(h.query_all_by_label("✔ its agent can clear this one").count(), 1);
    assert_eq!(calls_of(&calls, "rules_explain"), [json!({"key": KEY})], "read once per verdict");
    for (name, texts) in [
        ("running", vec!["Reviewer a2 reads 9b8a7c6 · for 3m"]),
        ("stale", vec!["New commit, re-reviewing: reviewer a2 reads 9b8a7c6", "Last verdict: AUTO_OK, of 3f2a9c1"]),
        ("failed", vec!["The reviewer failed: it ended twice without a verdict"]),
        ("no-summary", vec!["No summary yet, so no review."]),
        ("not-ready", vec!["CI has not finished", "It waits for", "CI green on this commit"]),
    ] {
        let (h, _tx, _) = open(name, 1400.0, true);
        for text in texts {
            assert!(has(&h, text), "{name}: {text}");
        }
        // The row's badge, only of a verdict on this head.
        let badges = h.query_all_by_label("AUTO_OK").count() + h.query_all_by_label("NOT_READY").count();
        assert_eq!(badges, if name == "not-ready" { 2 } else { 0 }, "{name}");
    }
}

#[test]
fn a_failed_read_of_the_verdict_can_be_tried_again() {
    let (mut h, _tx, _) = open("running", 1400.0, true);
    *h.state().state.conn.fake.lock().unwrap() = Some(Box::new(|m, _| {
        Some(match m {
            "rules_explain" => Err(lazyagent_proto::ClientError::Timeout),
            _ => Ok(json!({})),
        })
    }));
    draft(&_tx, "focused");
    h.run_steps(5);
    assert!(has(&h, "could not be read: request timed out"));
    engine(&h, "FOCUSED");
    h.get_by_label("Try again").click();
    h.run_steps(5);
    assert!(has(&h, "src/retry.py:3-4"));
}

/// Steps until the diff is parsed (off the UI thread) and drawn.
fn diff_ready(h: &mut Harness<'static, App>) {
    for _ in 0..200 {
        h.run_steps(1);
        if h.state().state.diff.as_ref().is_some_and(|d| !d.loading && !d.rows.is_empty() && d.goto.is_none()) {
            h.run_steps(2);
            return;
        }
        std::thread::sleep(std::time::Duration::from_millis(10));
    }
    panic!("no diff");
}

/// A delta review says from where it read, under the verdict, in the pane and
/// on the full page; and the next step of a ready PR follows its verdict.
#[test]
fn a_delta_review_says_since_when_and_a_ready_pr_gets_its_next_step() {
    let since = "abc1234def5678900000000000000000000000ff";
    for (name, next) in [
        ("auto-ok", "then take it as seen (⇧S)"),
        ("focused", "Review the 3 critical paths of the PR #41, then approve it (⇧A)."),
        ("not-ready", "The PR #41 is not ready for your review: it goes back to its agent."),
    ] {
        let (mut h, tx, _) = open(name, WIDE, true);
        assert!(!has(&h, "delta since"), "{name}: a review of the whole PR");
        for (kind, says) in [("approval", "your approval"), ("verdict", "previous verdict")] {
            let mut row = serde_json::to_value(&h.state().state.status_rows[KEY]).unwrap();
            row["pr"]["draft"] = json!(false);
            (row["risk_review"]["verdict"]["since"], row["risk_review"]["verdict"]["since_kind"]) =
                (json!(since), json!(kind));
            tx.send(event("status.updated", json!({"row": row}))).unwrap();
            h.run_steps(4);
            let line = h.get_by_label(&format!("delta since abc1234 ({says})")).rect();
            assert!(line.min.y > h.get_by_label("REVIEWER").rect().max.y, "{name}");
        }
        assert!(has(&h, next), "{name}");
        assert_eq!(has(&h, SEEN), name == "auto-ok");
        h.key_press(egui::Key::V);
        h.run_steps(4);
        assert!(h.state().state.home.page.is_some(), "{name}: the full page");
        h.get_by_label("delta since abc1234 (previous verdict)");
    }
}

#[test]
fn a_critical_path_opens_the_diff_at_its_lines() {
    for split in [false, true] {
        let (mut h, _tx, calls) = open("focused", 1400.0, true);
        h.state_mut().state.saved.diff_split = split;
        h.get_by_label("src/retry.py:3-4").click();
        h.run_steps(2);
        assert_eq!(calls_of(&calls, "get_diff")[0]["worktree_path"], "/r/repo-export-retries");
        diff_ready(&mut h);
        let s = &h.state().state;
        assert!(s.view == crate::app::View::Worktrees && s.diff_open);
        assert_eq!(s.selected.as_deref(), Some("/r/repo-export-retries"));
        let d = s.diff.as_ref().unwrap();
        let sel = d.sel.expect("its lines are selected");
        assert_eq!((sel.file, sel.side), (1, split.then_some(false)));
        let code: Vec<&str> = d.diff.files[1].rows[sel.from..=sel.to].iter().map(|r| r.text.as_str()).collect();
        assert_eq!(code, ["ATTEMPTS = 5", "DELAY = 1.0"], "split: {split}");
        assert!(d.top > 40, "scrolled past the long file: {}", d.top);
        assert!(s.ask.is_none(), "no comment popup opens by itself");
    }
    // A file the diff does not have says so.
    let (mut h, _tx, _) = open("focused", 1400.0, true);
    h.get_by_label("migrations/0042_export_attempts.sql").click();
    diff_ready(&mut h);
    let toasts: Vec<String> = h.state().state.toasts.iter().map(|t| t.text.clone()).collect();
    assert!(toasts.iter().any(|t| t == "migrations/0042_export_attempts.sql is not in this diff."), "{toasts:?}");
}

#[test]
fn places_are_read_in_the_ways_a_reviewer_writes_them() {
    use crate::home_view::review::{file_line, line_range};
    assert_eq!(line_range("10-40"), Some((10, 40)));
    assert_eq!(line_range("L10–L40"), Some((10, 40)));
    assert_eq!(line_range("42"), Some((42, 42)));
    assert_eq!(line_range("40-10"), Some((40, 40)));
    assert_eq!(line_range(""), None);
    assert_eq!(line_range("whole file"), None);
    assert_eq!(file_line("src/x.py:42"), ("src/x.py", Some((42, 42))));
    assert_eq!(file_line("src/x.py"), ("src/x.py", None));
    assert_eq!(file_line("the README: intro"), ("the README: intro", None));
}

/// The pane keeps its width and stays right of the list, whatever the card
/// holds.
#[test]
fn a_long_card_never_lies_over_the_list() {
    let long = "src/exports/".to_string() + &"a_very_long_module_name_".repeat(8) + "retry.py";
    for width in [1520.0, WIDE] {
        let (mut h, tx, _) = open("focused", width, true);
        let before = h.query_all_by_label("SUMMARY").next().unwrap().rect().min.x;
        let path = long.clone();
        *h.state().state.conn.fake.lock().unwrap() = Some(Box::new(move |m, p| {
            let mut full = risk("verdict", Some("FOCUSED"), false, false);
            full["record"] = record("FOCUSED");
            full["record"]["critical_paths"][0]["path"] = json!(path);
            full["record"]["questions"][0]["file_line"] = json!(format!("{path}:4"));
            Some(Ok(if m == "rules_explain" {
                json!({"key": p["key"], "rule": null, "risk_review": full})
            } else {
                json!({})
            }))
        }));
        h.state_mut().state.risks.clear();
        let mut row = serde_json::to_value(&h.state().state.status_rows[KEY]).unwrap();
        row["summary"]["text"] = json!(format!("{long} and `{long}`\n- {long}\n```\n{long}\n```"));
        tx.send(event("status.updated", json!({"row": row}))).unwrap();
        h.run_steps(14);
        assert!(has(&h, &format!("{long}:3-4")));
        let after = h.query_all_by_label("SUMMARY").next().unwrap().rect().min.x;
        assert!((before - after).abs() < 1.0, "the pane moved: {before} → {after} ({width})");
        for n in h.query_all_by_label_contains(&long) {
            let r = n.rect();
            assert!(r.min.x >= after - 1.0 && r.max.x <= width, "{r:?} is out of the pane at {after} ({width})");
        }
    }
}

/// A summary's local page: a link only when it is one the engine kept, both
/// as its artifact and in its text, in the pane and on the full page.
#[test]
fn a_local_page_opens_only_from_the_engines_copies() {
    for page in [false, true] {
        local_page_links(page);
    }
}

/// The URLs a click just made hands to the system.
fn opened(h: &mut Harness<'static, App>) -> Vec<String> {
    let mut urls = vec![];
    for _ in 0..3 {
        h.run_steps(1);
        urls.extend(h.output().platform_output.commands.iter().filter_map(|c| match c {
            egui::OutputCommand::OpenUrl(o) => Some(o.url.clone()),
            _ => None,
        }));
    }
    urls
}

fn local_page_links(page: bool) {
    let (mut h, tx, _) = open("auto-ok", WIDE, true);
    if page {
        h.key_press(egui::Key::V);
        h.run_steps(3);
    }
    assert_eq!(h.state().state.home.page.is_some(), page);
    let pages = crate::local_page::dir(&h.state().state.conn.env);
    let kept = pages.join("abc/repo-export-retries/20260102T030405Z-0123456789ab.html");
    let other = pages.parent().unwrap().join("other.html");
    std::fs::create_dir_all(kept.parent().unwrap()).unwrap();
    for f in [&kept, &other] {
        std::fs::write(f, "<p>x</p>").unwrap();
    }
    let report = |h: &mut Harness<'static, App>, file: &std::path::Path| {
        let url = format!("file://{}", file.display());
        let mut row = serde_json::to_value(&h.state().state.status_rows[KEY]).unwrap();
        row["summary"]["text"] = json!(format!("Did it: [the page]({url})"));
        row["summary"]["artifact_url"] = json!(url);
        tx.send(event("status.updated", json!({"row": row}))).unwrap();
        h.run_steps(4);
        url
    };
    let url = report(&mut h, &kept);
    for link in ["Open the artifact ▸", "the page"] {
        h.get_by_label(link).click();
        assert_eq!(opened(&mut h), std::slice::from_ref(&url), "{link}");
    }
    let url = report(&mut h, &other);
    assert!(h.query_by_label("Open the artifact ▸").is_none() && h.query_by_label("the page").is_none());
    assert!(has(&h, &format!("Its artifact cannot be opened: {url}")));
    assert!(has(&h, &format!("[the page]({url})")), "as it was written");
}

const REVIEW_PAGE: &str = "Open the review page ▸";

/// The verdict with a page: `inside` the engine's copies, or elsewhere.
fn attach_page(h: &mut Harness<'static, App>, tx: &mpsc::Sender<Msg>, inside: bool) -> String {
    let pages = crate::local_page::dir(&h.state().state.conn.env);
    let dir = if inside { pages.join("abc/repo-export-retries") } else { pages.parent().unwrap().to_path_buf() };
    let file = dir.join("20260102T030405Z-0123456789ab.html");
    std::fs::create_dir_all(&dir).unwrap();
    std::fs::create_dir_all(&pages).unwrap();
    std::fs::write(&file, "<p>x</p>").unwrap();
    let url = format!("file://{}", file.display());
    let mut row = serde_json::to_value(&h.state().state.status_rows[KEY]).unwrap();
    row["risk_review"]["verdict"]["page_url"] = json!(url);
    tx.send(event("status.updated", json!({"row": row}))).unwrap();
    h.run_steps(4);
    url
}

/// The reviewer's page: a link on the REVIEWER card, in the pane and on the
/// full page, only for a verdict on this head and one of the engine's copies.
#[test]
fn the_review_page_opens_only_for_this_heads_verdict_and_from_the_engines_copies() {
    for page in [false, true] {
        let start = |name: &str| {
            let (mut h, tx, _) = open(name, WIDE, true);
            assert!(h.query_by_label(REVIEW_PAGE).is_none(), "{name}: none attached");
            if page {
                h.key_press(egui::Key::V);
                h.run_steps(3);
            }
            assert_eq!(h.state().state.home.page.is_some(), page);
            (h, tx)
        };
        let (mut h, tx) = start("focused");
        let url = attach_page(&mut h, &tx, true);
        let (link, reviewer) = (h.get_by_label(REVIEW_PAGE).rect(), h.get_by_label("REVIEWER").rect());
        assert!(link.min.y > reviewer.max.y);
        h.get_by_label(REVIEW_PAGE).click();
        assert_eq!(opened(&mut h), [url]);
        let url = attach_page(&mut h, &tx, false);
        assert!(h.query_by_label(REVIEW_PAGE).is_none());
        assert!(has(&h, &format!("The review page cannot be opened: {url}")));
        // Of an older commit: not shown at all.
        let (mut h, tx) = start("stale");
        attach_page(&mut h, &tx, true);
        assert!(has(&h, "Last verdict: AUTO_OK, of 3f2a9c1, an older commit"));
        assert!(!has(&h, "review page"));
    }
}

/// `$TMPDIR/lazyagent-desktop-reviewer-page.png` (offscreen; skipped without
/// a GPU unless LAZYAGENT_REQUIRE_GPU).
#[test]
fn reviewer_page_screenshot() {
    let (mut h, tx, _) = open("focused", WIDE, true);
    attach_page(&mut h, &tx, true);
    h.get_by_label(REVIEW_PAGE);
    match h.render() {
        Ok(image) => image.save(std::env::temp_dir().join("lazyagent-desktop-reviewer-page.png")).unwrap(),
        Err(e) if std::env::var("LAZYAGENT_REQUIRE_GPU").as_deref() == Ok("1") => panic!("{e}"),
        Err(e) => eprintln!("skipped: {e}"),
    }
}

/// `$TMPDIR/lazyagent-desktop-review-*.png`: each case, dark and light, and
/// the steps of taking an AUTO_OK as seen (offscreen; skipped without a GPU
/// unless LAZYAGENT_REQUIRE_GPU).
#[test]
fn review_card_screenshots() {
    let out = std::env::temp_dir();
    let shot = |h: &mut Harness<'static, App>, name: String| match h.render() {
        Ok(image) => image.save(out.join(format!("lazyagent-desktop-review-{name}.png"))).unwrap(),
        Err(e) if std::env::var("LAZYAGENT_REQUIRE_GPU").as_deref() == Ok("1") => panic!("{e}"),
        Err(e) => eprintln!("skipped: {e}"),
    };
    for (tag, dark) in [("dark", true), ("light", false)] {
        for name in ["auto-ok", "focused", "not-ready", "running", "stale", "no-summary"] {
            let (mut h, _tx, _) = open(name, WIDE, dark);
            shot(&mut h, format!("{name}-{tag}"));
        }
    }
    let (mut h, tx, _) = open("auto-ok", WIDE, true);
    shot(&mut h, "seq-1".into());
    let at = h.get_by_label_contains(SEEN).rect().center();
    h.hover_at(at);
    h.run_steps(3);
    shot(&mut h, "seq-2".into());
    h.get_by_label_contains(SEEN).click();
    h.run_steps(3);
    shot(&mut h, "seq-3".into());
    moved_on(&tx);
    h.run_steps(4);
    shot(&mut h, "seq-4".into());
}
