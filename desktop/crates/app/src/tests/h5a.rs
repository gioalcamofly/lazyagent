//! Home as cards by zone (proposal 0015, H5a): every line a compact card
//! with its project's colour, the action first, PR, CI and the agent as
//! named icons; focus mode on `f` walks the inbox one card at a time with
//! the keyboard; past [`PANE_MIN_WIDTH`] the open card shows in a pane on
//! the right. The zones' screenshots, dark and light, are checked against
//! docs/design/desktop-screenshots/h5a-*.png (`LAZYAGENT_UPDATE_SCREENSHOTS=1
//! cargo test h5a` writes them).

use super::how::{PIXEL_TOLERANCE, STALE_PIXELS, UPDATE, changed_pixels, crop, png, render};
use super::*;
use crate::home::Zone;
use crate::home_view::PANE_MIN_WIDTH;

fn caps() -> Vec<&'static str> {
    I4E.iter().copied().chain(["rules", "actions", "work_items"]).collect()
}

fn project(id: &str, title: &str) -> serde_json::Value {
    json!({"id": id, "title": title})
}

/// The doc's dataset on invented projects: Now an approval; the Round a
/// red CI and a conflict; To sit down with a brief; In flight an agent
/// working, a hold by the orchestrator and a wait for QA; one parked.
fn dataset(tx: &mpsc::Sender<Msg>) {
    let now = crate::app::unix_now();
    let atlas = project("p-atlas", "atlas");
    let harbor = project("p-harbor", "harbor");

    let approval = ask_item("login-ttl", "approval", "now", "npm run migrate:test");
    let mut approve = status_row("login-ttl", "inbox", Some("now"), "you", "approve: npm run migrate:test", 60.0);
    approve["needs_you"] = json!({"count": 1, "top": approval["id"]});
    approve["agents"] = json!([{"id": "a1", "status": "waiting_for_approval", "since": now - 60.0}]);

    let ci = json!({"id": "CiFailing:repo:refund-api", "occurrence": "CiFailing:repo:refund-api@1", "kind": "ci",
        "level": "round", "title": "CI failing", "label": "#43 Refunds API", "detail": "tests / unit",
        "state": "CI red: tests / unit", "work_item": "repo:refund-api", "worktree_path": "/r/repo-refund-api",
        "agent_id": null, "pr": {"number": 43, "title": "Refunds API", "url": "https://example.com/pull/43"},
        "job_id": null, "exit_code": null, "blocks_agent": false, "priority": "high", "since": now - 1500.0,
        "park": null});
    let mut red = status_row("refund-api", "inbox", Some("round"), "you", "CI red: tests / unit", 1500.0);
    (red["rule"], red["needs_you"]) = (json!(2), json!({"count": 1, "top": ci["id"]}));
    red["pr"] = json!({"number": 43, "state": "OPEN", "review": "", "draft": false, "ci": "red",
                       "mergeable": "MERGEABLE"});
    red["urls"] = json!(["https://example.com/pull/43"]);
    (red["project"], red["priority"]) = (atlas.clone(), json!("high"));

    let conflict = json!({"id": "Conflict:repo:mail-templates", "occurrence": "Conflict:repo:mail-templates@1",
        "kind": "conflict", "level": "round", "title": "Conflict", "label": "#44 Mail templates",
        "detail": "", "state": "conflict with the base", "work_item": "repo:mail-templates",
        "worktree_path": "/r/repo-mail-templates", "agent_id": null,
        "pr": {"number": 44, "title": "Mail templates", "url": "https://example.com/pull/44"},
        "job_id": null, "exit_code": null, "blocks_agent": false, "priority": "medium", "since": now - 2400.0,
        "park": null});
    let mut clash = status_row("mail-templates", "inbox", Some("round"), "you", "conflict with the base", 2400.0);
    (clash["rule"], clash["needs_you"]) = (json!(2), json!({"count": 1, "top": conflict["id"]}));
    clash["pr"] = json!({"number": 44, "state": "OPEN", "review": "", "draft": true, "ci": "green",
                         "mergeable": "CONFLICTING"});
    clash["urls"] = json!(["https://example.com/pull/44"]);
    clash["project"] = harbor.clone();

    let d = brief("d1", "retry-backoff", true);
    let d_item = brief_item("d1", "retry-backoff", "deep", true);
    let mut deep =
        status_row("retry-backoff", "inbox", Some("deep"), "you", "decide: retries: fixed or exponential?", 720.0);
    (deep["needs_you"], deep["class"]) = (json!({"count": 1, "top": "Decision:d1"}), json!("deep"));
    deep["project"] = atlas.clone();

    let mut working = status_row("rename-amount", "in_flight", None, "agent", "working", 240.0);
    working["agents"] = json!([{"id": "a4", "status": "running", "since": now - 240.0}]);
    working["note"] = json!({"text": "renaming the amount field", "by": "agent:a4", "at": now - 60.0});
    working["project"] = atlas;
    let mut held = status_row("export-csv", "in_flight", None, "agent", "orchestrator · checking a brief", 600.0);
    (held["rule"], held["holder"]) = (json!(15), json!("orchestrator"));
    held["hold"] = json!({"key": "repo:export-csv", "holder": "orchestrator", "at": now - 600.0,
                          "until": now + 480.0, "by": "orchestrator", "note": "checking a6's brief", "auto": false});
    held["project"] = harbor.clone();
    let mut qa = status_row("onboarding-form", "in_flight", None, "others", "QA pending", 86400.0);
    qa["project"] = harbor;
    let mut parked = status_row("cart-coupons", "parked", None, "you", "parked until something changes", 900.0);
    parked["rule"] = json!(7);
    parked["gesture"] = json!({"kind": "park", "at": now - 900.0, "by": "user", "until": "change"});

    for e in [
        event("actionable.created", json!({"item": approval})),
        event("actionable.created", json!({"item": ci})),
        event("actionable.created", json!({"item": conflict})),
        event("decision.created", json!({"decision": d})),
        event("actionable.created", json!({"item": d_item})),
    ] {
        tx.send(e).unwrap();
    }
    for r in [approve, red, clash, deep, working, held, qa, parked] {
        tx.send(event("status.updated", json!({"row": r}))).unwrap();
    }
}

fn home(width: f32, gpu: bool) -> (Harness<'static, App>, mpsc::Sender<Msg>, Calls) {
    let (app, tx) = engine_home(&caps());
    let builder = Harness::builder().with_size([width, 900.0]);
    let builder = if gpu { builder.wgpu() } else { builder };
    let mut h = builder.build_ui_state(|ui, app: &mut App| app.draw(ui), app);
    let d = brief("d1", "retry-backoff", true);
    let calls = fake_engine(&h, move |m, p| match m {
        "status_timeline" => Some(json!({"key": p["key"], "since": null, "seen_at": null, "entries": [
            {"at": crate::app::unix_now() - 900.0, "kind": "commit", "actor": "engine", "text": "retry: backoff"}]})),
        "decision_get" => Some(json!({"decision": d.clone()})),
        _ => None,
    });
    dataset(&tx);
    h.run_steps(3);
    h.state_mut().state.home.cut(crate::app::unix_now());
    h.state_mut().state.home.parked_open = true;
    h.run_steps(3);
    (h, tx, calls)
}

#[test]
fn every_zone_is_cards_with_named_icons() {
    let (h, _tx, _) = home(1100.0, false);
    // The action first, with what kind of thing it is beside it.
    for kind in ["kind: approval", "kind: CI red", "kind: conflict", "kind: brief"] {
        h.get_by_label(kind);
    }
    for verb in ["Approve", "Fix CI", "Resolve conflict", "Decide"] {
        h.get_by_label(verb);
    }
    // In flight: who has it, and its fact with the age.
    h.get_by_label("kind: working");
    h.get_by_label("kind: orchestrator");
    h.get_by_label("kind: waiting");
    h.get_by_label_contains("checking a6's brief · 8m left");
    h.get_by_label("kind: parked");
    // PR, CI and the running agent: icons that say what they are.
    h.get_by_label("pull request 43");
    h.get_by_label("pull request 44, draft");
    h.get_by_label("CI: red");
    h.get_by_label("CI: green");
    h.get_by_label("agent a4 running");
    h.get_by_label("high priority");
    // The brief's question, and the projects (In flight grouped by them).
    h.get_by_label_contains("Retries: fixed or exponential backoff?");
    assert!(h.query_all_by_label("atlas").count() >= 2, "the project on its cards and its In flight group");
    assert!(h.query_all_by_label("harbor").count() >= 2);
    let order: Vec<String> = h.state().state.home.shown_in(Zone::Flight).iter().map(|l| l.name.clone()).collect();
    assert_eq!(order, ["rename-amount", "export-csv", "onboarding-form"], "grouped by project");
    // A project's colour is its own and stable, and differs per theme.
    let (dark, light) = (crate::theme::Theme::DARK, crate::theme::Theme::LIGHT);
    assert_eq!(dark.project_color("p-atlas"), dark.project_color("p-atlas"));
    assert_ne!(dark.project_color("p-atlas"), dark.project_color("p-harbor"));
    assert_ne!(dark.project_color("p-atlas"), light.project_color("p-atlas"));
}

#[test]
fn a_selected_card_shows_its_actions_and_they_act() {
    let (mut h, _tx, calls) = home(1100.0, false);
    h.state_mut().state.home.selected = Some("repo:login-ttl".into());
    h.run_steps(3);
    // Not open: its first actions, with the same keys as the open card.
    h.get_by_label("Approve  (a)").click();
    h.run_steps(2);
    let sent = calls_of(&calls, "approval_answer");
    assert_eq!(sent.len(), 1, "{sent:?}");
    assert_eq!(sent[0]["allow"], true);
    h.state_mut().state.home.selected = Some("repo:refund-api".into());
    h.run_steps(3);
    // A red CI with no agent: start one for it first (as on the open card).
    h.get_by_label("Spawn an agent for this");
    // Open, the card has its full actions and no second copy of them.
    h.state_mut().state.home.expanded = Some("repo:refund-api".into());
    h.run_steps(3);
    assert_eq!(h.query_all_by_label("Spawn an agent for this").count(), 1);
}

#[test]
fn compact_by_default_and_comfortable_on_demand() {
    let (mut h, _tx, _) = home(1100.0, false);
    assert!(!h.state().state.saved.home_comfortable);
    let compact = h.get_by_label("kind: approval").rect().min.y;
    h.get_by_label("Comfortable cards").click();
    h.run_steps(3);
    assert!(h.state().state.saved.home_comfortable, "kept per repo");
    h.get_by_label("Compact cards");
    let comfortable = h.get_by_label("kind: approval").rect().min.y;
    assert!(comfortable > compact, "more padding: {compact} → {comfortable}");
}

#[test]
fn focus_mode_walks_the_inbox_with_the_keyboard() {
    let (mut h, _tx, calls) = home(1100.0, false);
    let sel = |h: &Harness<'static, App>| h.state().state.home.selected.clone().unwrap_or_default();
    h.key_press(egui::Key::F);
    h.run_steps(3);
    let s = &h.state().state;
    assert!(s.home.focus_mode);
    // The first inbox card, open: Now's approval.
    assert_eq!(sel(&h), "repo:login-ttl");
    assert_eq!(s.home.expanded.as_deref(), Some("repo:login-ttl"));
    h.get_by_label_contains("Now · 1 of 4");
    assert!(h.query_all_by_label("npm run migrate:test").count() >= 1, "the command, in full");
    // In flight stays outside, counted.
    assert!(h.query_by_label("rename-amount").is_none());
    h.get_by_label("Outside focus: in flight 3 · parked 1 · done today 0");
    // ↓ and j move on, ↑ and k back; never past the ends.
    let order: Vec<String> = h.state().state.home.inbox_lines().iter().map(|l| l.sel()).collect();
    assert_eq!(order.len(), 4);
    assert_eq!(order[3], "repo:retry-backoff", "To sit down with last");
    h.key_press(egui::Key::ArrowDown);
    h.run_steps(2);
    assert_eq!(sel(&h), order[1]);
    assert_eq!(h.state().state.home.expanded.as_deref(), Some(order[1].as_str()));
    h.get_by_label_contains("Round · 2 of 4");
    h.key_press(egui::Key::J);
    h.key_press(egui::Key::J);
    h.run_steps(2);
    assert_eq!(sel(&h), "repo:retry-backoff");
    h.key_press(egui::Key::J);
    h.run_steps(2);
    assert_eq!(sel(&h), "repo:retry-backoff", "the last card stays");
    // The brief: its options, 1-4 pick one (never a zone jump here).
    h.get_by_label_contains("Exponential, cap 30 s");
    h.key_press(egui::Key::Num2);
    h.run_steps(2);
    assert_eq!(h.state().state.home.brief_choice, Some(("d1".to_string(), "B".to_string())));
    assert_eq!(sel(&h), "repo:retry-backoff");
    // Enter opens it: the decision view.
    h.key_press(egui::Key::Enter);
    h.run_steps(3);
    assert!(h.state().state.decision.is_some(), "Enter opens the brief");
    h.state_mut().state.decision = None;
    h.run_steps(2);
    // Back to the approval; `a` approves it, as its button does.
    for _ in 0..3 {
        h.key_press(egui::Key::K);
    }
    h.run_steps(2);
    assert_eq!(sel(&h), "repo:login-ttl");
    h.key_press(egui::Key::A);
    h.run_steps(2);
    assert_eq!(calls_of(&calls, "approval_answer").len(), 1);
    // `z` opens the park menu on the card; Esc closes the menu first…
    h.key_press(egui::Key::ArrowDown);
    h.run_steps(2);
    h.key_press(egui::Key::Z);
    h.run_steps(2);
    assert_eq!(h.state().state.home.parking.as_deref(), Some(order[1].as_str()));
    h.key_press(egui::Key::Escape);
    h.run_steps(2);
    assert!(h.state().state.home.parking.is_none());
    assert!(h.state().state.home.focus_mode);
    // … then leaves focus mode: the list again, the card folded.
    h.key_press(egui::Key::Escape);
    h.run_steps(2);
    let s = &h.state().state;
    assert!(!s.home.focus_mode);
    assert!(s.home.expanded.is_none());
    assert_eq!(sel(&h), order[1], "the selection stays where focus left it");
    h.get_by_label("rename-amount");
    // `f` again in and out; `i` folds In flight now.
    h.key_press(egui::Key::F);
    h.run_steps(2);
    assert!(h.state().state.home.focus_mode);
    // ⇧F is the list's (done today): it does not leave focus.
    h.key_press_modifiers(egui::Modifiers::SHIFT, egui::Key::F);
    h.run_steps(2);
    assert!(h.state().state.home.focus_mode);
    h.key_press(egui::Key::F);
    h.run_steps(2);
    assert!(!h.state().state.home.focus_mode);
    h.key_press(egui::Key::I);
    h.run_steps(2);
    assert!(h.state().state.saved.home_fold);
}

#[test]
fn a_card_that_leaves_gives_focus_to_the_next() {
    let (mut h, tx, _) = home(1100.0, false);
    h.key_press(egui::Key::F);
    h.run_steps(3);
    assert_eq!(h.state().state.home.selected.as_deref(), Some("repo:login-ttl"));
    // The approval is answered: its row leaves the inbox.
    let row = status_row("login-ttl", "in_flight", None, "agent", "working", 1.0);
    tx.send(event("actionable.resolved", json!({"id": "Approval:/r/repo-login-ttl/a1"}))).unwrap();
    tx.send(event("status.updated", json!({"row": row}))).unwrap();
    h.run_steps(4);
    let first = h.state().state.home.inbox_lines()[0].sel();
    assert_ne!(first, "repo:login-ttl");
    assert_eq!(h.state().state.home.selected.as_deref(), Some(first.as_str()));
    assert_eq!(h.state().state.home.expanded.as_deref(), Some(first.as_str()));
}

#[test]
fn the_pane_shows_the_open_card_past_the_width_threshold() {
    // Narrow: no pane; the card opens in place.
    let (mut h, _tx, _) = home(1100.0, false);
    assert!(h.query_by_label("Open a card (a click, or Enter) to see it here.").is_none());
    h.get_by_label("refund-api").click();
    h.run_steps(3);
    assert_eq!(h.state().state.home.expanded.as_deref(), Some("repo:refund-api"));
    assert!(h.query_by_label("Close  (Esc)").is_none());
    let card = h.get_by_label("refund-api").rect();
    let failed = h.get_by_label("CI failed").rect();
    assert!(failed.min.y > card.max.y, "under its card");

    // Wide: the pane, empty until a card opens.
    let width = PANE_MIN_WIDTH + 400.0;
    let (mut h, _tx, _) = home(width, false);
    h.get_by_label("Open a card (a click, or Enter) to see it here.");
    let list = h.get_by_label("refund-api").rect();
    h.get_by_label("refund-api").click();
    h.run_steps(3);
    assert_eq!(h.state().state.home.expanded.as_deref(), Some("repo:refund-api"));
    // The open card is in the pane, right of the list, which did not move.
    let failed = h.get_by_label("CI failed").rect();
    assert!(failed.min.x > list.max.x, "{failed:?} right of {list:?}");
    assert_eq!(h.query_all_by_label("refund-api").count(), 2, "its card in the list and its head in the pane");
    let after = h.query_all_by_label("refund-api").map(|n| n.rect()).min_by(|a, b| a.min.x.total_cmp(&b.min.x));
    assert_eq!(after.unwrap().min.y, list.min.y, "the list never jumps");
    // A brief there: its question, its options with the recommendation.
    h.get_by_label("retry-backoff").click();
    h.run_steps(4);
    h.get_by_label_contains("Exponential, cap 30 s");
    // Its actions work from the pane; Close folds it.
    h.get_by_label("Close  (Esc)").click();
    h.run_steps(2);
    assert!(h.state().state.home.expanded.is_none());
    // Focus mode has no pane: the card is full width.
    h.key_press(egui::Key::F);
    h.run_steps(3);
    assert!(h.query_by_label("Open a card (a click, or Enter) to see it here.").is_none());
}

#[test]
fn the_list_fills_home_up_to_the_pane_on_a_wide_window() {
    // Far wider than the list once stopped at: no gap before the pane.
    let width = PANE_MIN_WIDTH + crate::home_view::CONTENT_MAX + 400.0;
    let (h, _tx, _) = home(width, false);
    let pane = h.get_by_label("Open a card (a click, or Enter) to see it here.").rect().min.x;
    // refund-api's age is right-aligned on its card's right edge.
    let age = h.get_by_label("25m").rect().max.x;
    let list = h.get_by_label("In flight").rect().min.x;
    assert!(age < pane, "{age} left of the pane at {pane}");
    assert!(pane - age <= 40.0, "the card ends at the pane: {age} vs {pane}");
    assert!(age - list > crate::home_view::CONTENT_MAX, "wider than the old cap: {list}..{age}");
}

// --- Screenshots ---------------------------------------------------------------

fn shots_dir() -> std::path::PathBuf {
    std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../docs/design/desktop-screenshots")
}

/// Writes (when updating) or checks one screenshot against the committed
/// one; a stale one goes to the temp dir for a look.
fn check(name: &str, img: &image::RgbaImage, stale: &mut Vec<String>) {
    let path = shots_dir().join(format!("h5a-{name}.png"));
    let bytes = png(img);
    if std::env::var(UPDATE).as_deref() == Ok("1") {
        std::fs::write(&path, &bytes).unwrap();
        println!("wrote {} ({} KB)", path.display(), bytes.len() / 1024);
        return;
    }
    let committed = image::open(&path).map(|i| i.to_rgba8());
    let changed = committed.as_ref().map(|c| changed_pixels(c, img)).unwrap_or(usize::MAX);
    if changed > STALE_PIXELS {
        let fresh = std::env::temp_dir().join(format!("lazyagent-h5a-{name}.png"));
        std::fs::write(&fresh, &bytes).unwrap();
        stale.push(format!("{name}: {changed} pixels changed (tolerance {PIXEL_TOLERANCE}; new: {})", fresh.display()));
    }
}

/// From a zone's header to the next one's (or `end`), the sidebar left out.
fn zone_rect(h: &Harness<'static, App>, from: &str, to: Option<&str>, end: f32) -> egui::Rect {
    let top = h.get_by_label(from).rect().min.y - 12.0;
    let bottom = to.map_or(end, |t| h.get_by_label(t).rect().min.y - 12.0);
    let left = h.get_by_label("kind: approval").rect().min.x - 30.0;
    egui::Rect::from_min_max(egui::pos2(left, top), egui::pos2(1100.0, bottom))
}

#[test]
fn h5a_screenshots_per_zone_dark_and_light() {
    let mut stale = vec![];
    let (mut h, _tx, _) = home(1100.0, true);
    let ctx = h.ctx.clone();
    for theme in ["dark", "light"] {
        if theme == "light" {
            h.state_mut().state.toggle_theme(&ctx);
        }
        let Some(img) = render(&mut h) else { return };
        let parked_end = h.get_by_label("cart-coupons").rect().max.y + 10.0;
        for (zone, from, to) in [
            ("now", "Now", Some("Round")),
            ("round", "Round", Some("To sit down with")),
            ("deep", "To sit down with", Some("In flight")),
            ("flight", "In flight", None),
        ] {
            check(&format!("{zone}-{theme}"), &crop(&img, zone_rect(&h, from, to, parked_end)), &mut stale);
        }
        // Focus mode on the brief, and the pane on a wide Home.
        h.state_mut().state.home.selected = Some("repo:retry-backoff".into());
        h.key_press(egui::Key::F);
        let img = render(&mut h).unwrap();
        let bottom = h.get_by_label_contains("Outside focus").rect().max.y + 10.0;
        let left = h.get_by_label("Focus").rect().min.x - 12.0;
        check(
            &format!("focus-{theme}"),
            &crop(&img, egui::Rect::from_min_max(egui::pos2(left, 30.0), egui::pos2(1100.0, bottom))),
            &mut stale,
        );
        h.key_press(egui::Key::Escape);
        h.run_steps(2);
    }
    let (mut h, _tx, _) = home(PANE_MIN_WIDTH + 500.0, true);
    let ctx = h.ctx.clone();
    for theme in ["dark", "light"] {
        if theme == "light" {
            h.state_mut().state.toggle_theme(&ctx);
        }
        h.state_mut().state.home.selected = Some("repo:retry-backoff".into());
        h.state_mut().state.home.expanded = Some("repo:retry-backoff".into());
        let line = h.state().state.home.lines["repo:retry-backoff"].clone();
        h.state_mut().state.look_at(&line);
        let Some(img) = render(&mut h) else { return };
        let left = h.get_by_label("kind: approval").rect().min.x - 30.0;
        let rect = egui::Rect::from_min_max(egui::pos2(left, 30.0), egui::pos2(img.width() as f32, 880.0));
        check(&format!("pane-{theme}"), &crop(&img, rect), &mut stale);
    }
    assert!(
        stale.is_empty(),
        "H5a's screenshots are stale: run `{UPDATE}=1 cargo test h5a` and commit docs/design/desktop-screenshots/\n{}",
        stale.join("\n")
    );
}
