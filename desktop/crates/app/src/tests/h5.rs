//! Home by owner (proposal 0015, H5): with the hierarchy on, every card
//! names its owner path (`billing › api`) and `⇡ escalated by <orch>` when
//! its brief climbed; In flight groups by the owner's top-level project;
//! a chip per project narrows every zone; the strip of orchestrators, folded
//! by default, has one line per running one. Off (no `owner` on the rows),
//! Home is H5a's. Screenshots: docs/design/desktop-screenshots/h5-*.png
//! (`LAZYAGENT_UPDATE_SCREENSHOTS=1 cargo test h5_` writes them).

use super::how::{PIXEL_TOLERANCE, STALE_PIXELS, UPDATE, changed_pixels, crop, png, render};
use super::*;
use crate::home::Zone;

fn caps() -> Vec<&'static str> {
    I4E.iter().copied().chain(["rules", "actions", "work_items"]).collect()
}

fn owner(id: &str, level: &str, title: &str, path: &[&str]) -> serde_json::Value {
    json!({"id": id, "level": level, "title": title, "path": path})
}

/// The doc's dataset with owners: Now an approval (bugs); the Round a red
/// CI (billing › api) and a conflict (onboarding); To sit down with a brief
/// billing escalated; In flight main's own item, billing's worker, an item
/// bugs holds and one waiting for QA (onboarding); one parked (billing).
fn dataset(tx: &mpsc::Sender<Msg>) {
    let now = crate::app::unix_now();
    let billing = owner("billing", "project", "Billing rework", &["billing"]);
    let api = owner("billing.api", "part", "Billing API", &["billing", "api"]);
    let bugs = owner("bugs", "project", "Bugs", &["bugs"]);
    let onboarding = owner("onboarding", "project", "Onboarding", &["onboarding"]);
    let main = owner("main", "main", "Main", &[]);

    let approval = ask_item("login-ttl", "approval", "now", "npm run migrate:test");
    let mut approve = status_row("login-ttl", "inbox", Some("now"), "you", "approve: npm run migrate:test", 60.0);
    approve["needs_you"] = json!({"count": 1, "top": approval["id"]});
    approve["agents"] = json!([{"id": "a1", "status": "waiting_for_approval", "since": now - 60.0}]);
    approve["owner"] = bugs.clone();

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
    (red["owner"], red["priority"]) = (api, json!("high"));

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
    clash["owner"] = onboarding.clone();

    let d = brief("d1", "retry-backoff", true);
    let d_item = brief_item("d1", "retry-backoff", "deep", true);
    let mut deep =
        status_row("retry-backoff", "inbox", Some("deep"), "you", "decide: retries: fixed or exponential?", 720.0);
    (deep["needs_you"], deep["class"]) = (json!({"count": 1, "top": "Decision:d1"}), json!("deep"));
    deep["owner"] = billing.clone();
    deep["escalated"] = json!({"by": "billing", "via": ["billing", "main"]});

    let mut mine = status_row("docs-index", "in_flight", None, "others", "waiting for a teammate", 3000.0);
    mine["owner"] = main;
    let mut working = status_row("rename-amount", "in_flight", None, "agent", "working", 240.0);
    working["agents"] = json!([{"id": "a4", "status": "running", "since": now - 240.0}]);
    working["note"] = json!({"text": "renaming the amount field", "by": "agent:a4", "at": now - 60.0});
    working["owner"] = billing.clone();
    let mut held = status_row("export-csv", "in_flight", None, "agent", "bugs · checking a brief", 600.0);
    (held["rule"], held["holder"]) = (json!(15), json!("orchestrator"));
    held["hold"] = json!({"key": "repo:export-csv", "holder": "orch:bugs", "at": now - 600.0,
                          "until": now + 480.0, "by": "orch:bugs", "note": "checking a6's brief", "auto": false});
    held["owner"] = bugs;
    let mut qa = status_row("onboarding-form", "in_flight", None, "others", "QA pending", 86400.0);
    qa["owner"] = onboarding;
    let mut parked = status_row("cart-coupons", "parked", None, "you", "parked until something changes", 900.0);
    parked["rule"] = json!(7);
    parked["gesture"] = json!({"kind": "park", "at": now - 900.0, "by": "user", "until": "change"});
    parked["owner"] = billing;

    for e in [
        event("actionable.created", json!({"item": approval})),
        event("actionable.created", json!({"item": ci})),
        event("actionable.created", json!({"item": conflict})),
        event("decision.created", json!({"decision": d})),
        event("actionable.created", json!({"item": d_item})),
    ] {
        tx.send(e).unwrap();
    }
    for r in [approve, red, clash, deep, mine, working, held, qa, parked] {
        tx.send(event("status.updated", json!({"row": r}))).unwrap();
    }
}

/// `status_list.orchestrators`: main, billing and its part, bugs running;
/// onboarding not.
fn strip() -> Vec<lazyagent_proto::types::OrchestratorLine> {
    let now = crate::app::unix_now();
    serde_json::from_value(json!([
        {"id": "main", "level": "main", "title": "Main", "path": [], "alive": true,
         "report": {"note": "planning the week", "at": now - 300.0}, "holds": [], "today": 3},
        {"id": "billing", "level": "project", "title": "Billing rework", "path": ["billing"], "alive": true,
         "report": {"note": "verifying the refunds fix", "at": now - 120.0}, "holds": [], "today": 2},
        {"id": "billing.api", "level": "part", "title": "Billing API", "path": ["billing", "api"], "alive": true,
         "report": null, "holds": [], "today": 0},
        {"id": "bugs", "level": "project", "title": "Bugs", "path": ["bugs"], "alive": true,
         "report": {"note": "triaging the export bug", "at": now - 600.0},
         "holds": [{"key": "repo:export-csv", "kind": "hold", "note": "checking a6's brief", "until": now + 480.0}],
         "today": 1},
        {"id": "onboarding", "level": "project", "title": "Onboarding", "path": ["onboarding"], "alive": false,
         "report": null, "holds": [], "today": 0}
    ]))
    .unwrap()
}

/// The tree behind the dataset: billing (with its part), bugs and
/// onboarding, each with the colour the engine stored (H8: distinct, where
/// their hashed hues were three yellows).
fn tree() -> serde_json::Value {
    use super::h3::node;
    let api = node("billing.api", "part", Some("billing"), "Billing API", "pseudo", vec![]);
    let mut projects = vec![
        node("billing", "project", Some("main"), "Billing rework", "project", vec![api]),
        node("bugs", "project", Some("main"), "Bugs", "pseudo", vec![]),
        node("onboarding", "project", Some("main"), "Onboarding", "pseudo", vec![]),
    ];
    for (i, p) in projects.iter_mut().enumerate() {
        p["color"] = json!(i);
    }
    json!({"enabled": true, "limits": {"max_projects": 6, "max_parts_per_project": 2},
           "root": node("main", "main", None, "Main", "pseudo", projects)})
}

fn home(width: f32, height: f32, gpu: bool) -> (Harness<'static, App>, mpsc::Sender<Msg>) {
    let (app, tx) = engine_home(&caps());
    let builder = Harness::builder().with_size([width, height]);
    let builder = if gpu { builder.wgpu() } else { builder };
    let mut h = builder.build_ui_state(|ui, app: &mut App| app.draw(ui), app);
    let d = brief("d1", "retry-backoff", true);
    fake_engine(&h, move |m, p| match m {
        "status_timeline" => Some(json!({"key": p["key"], "since": null, "seen_at": null, "entries": []})),
        "decision_get" => Some(json!({"decision": d.clone()})),
        _ => None,
    });
    dataset(&tx);
    h.state_mut().state.orchestrators = strip();
    h.state_mut().state.set_hierarchy(serde_json::from_value(tree()).unwrap());
    h.run_steps(3);
    h.state_mut().state.home.cut(crate::app::unix_now());
    h.state_mut().state.home.parked_open = true;
    h.run_steps(3);
    (h, tx)
}

fn names(h: &Harness<'static, App>, zone: Zone) -> Vec<String> {
    h.state().state.home.shown_in(zone).iter().map(|l| l.name.clone()).collect()
}

#[test]
fn every_project_has_its_own_colour_in_the_band_and_the_strip() {
    use crate::theme::{PROJECT_PALETTE_DARK, PROJECT_PALETTE_LIGHT};
    let (mut h, _tx) = home(1100.0, 1000.0, false);
    let t = h.state().state.theme;
    let colours: Vec<_> = ["billing", "bugs", "onboarding"].iter().map(|id| t.project_color(id)).collect();
    assert_eq!(colours, PROJECT_PALETTE_DARK[..3]);
    // The band of a card owned by a part is its project's.
    let red = h.state().state.home.get("repo:refund-api").cloned().unwrap();
    assert_eq!(crate::home_view::card::band_color(&t, &red), PROJECT_PALETTE_DARK[0]);
    // Light keeps the assignment with its own shades.
    let ctx = h.ctx.clone();
    h.state_mut().state.toggle_theme(&ctx);
    let t = h.state().state.theme;
    assert_eq!(t.project_color("onboarding"), PROJECT_PALETTE_LIGHT[2]);
    // An id the engine gave no colour (a feeder's project): the hashed hue.
    assert!(!PROJECT_PALETTE_LIGHT.contains(&t.project_color("atlas")));
}

#[test]
fn cards_name_their_owner_path_and_who_escalated() {
    let (h, _tx) = home(1100.0, 1000.0, false);
    // The owner path after the title: a part's in full.
    h.get_by_label("billing › api");
    assert!(h.query_all_by_label("bugs").count() >= 1, "Now's approval names bugs");
    // The brief billing passed up: who escalated it, on its card.
    h.get_by_label_contains("⇡ escalated by billing");
    // Main's own item names no project.
    let docs = h.state().state.home.get("repo:docs-index").cloned().unwrap();
    assert!(crate::home::group_of(&docs).is_none());
}

#[test]
fn in_flight_groups_by_the_owners_project() {
    let (h, _tx) = home(1100.0, 1000.0, false);
    // Main's first, then each project in the order of its first line.
    assert_eq!(names(&h, Zone::Flight), ["docs-index", "rename-amount", "export-csv", "onboarding-form"]);
    // A header per project, coloured as its sidebar card.
    let rename = h.get_by_label("rename-amount").rect();
    let header = h.query_all_by_label("billing").map(|n| n.rect()).filter(|r| r.max.y <= rename.min.y);
    assert!(header.count() >= 1, "billing's header above its card");
    // A part's card shares its project's colour (its group).
    let line = h.state().state.home.get("repo:refund-api").cloned().unwrap();
    assert_eq!(crate::home::group_of(&line).map(|g| g.id()), Some("billing"));
}

#[test]
fn a_chip_narrows_every_zone_to_one_project() {
    let (mut h, _tx) = home(1100.0, 1000.0, false);
    assert_eq!(h.state().state.home.owner_groups(), ["bugs", "billing", "onboarding"]);
    h.get_by_label("● billing").click();
    h.run_steps(3);
    assert_eq!(h.state().state.home.only.as_deref(), Some("billing"));
    h.get_by_label("● only billing ×");
    // Every zone: Now's bugs approval and Round's conflict leave; the
    // part's red CI stays (billing › api is billing's).
    assert!(names(&h, Zone::Now).is_empty());
    assert_eq!(names(&h, Zone::Round), ["refund-api #43"]);
    assert_eq!(names(&h, Zone::Deep), ["retry-backoff"]);
    assert_eq!(names(&h, Zone::Flight), ["rename-amount"]);
    assert_eq!(names(&h, Zone::Parked), ["cart-coupons"]);
    assert!(h.query_by_label("login-ttl").is_none());
    // The keyboard walks only what shows.
    let visible: Vec<String> = h.state().state.home.visible(false).iter().map(|l| l.name.clone()).collect();
    assert!(!visible.contains(&"login-ttl".to_string()), "{visible:?}");
    // Its chip again: every project.
    h.get_by_label("● only billing ×").click();
    h.run_steps(3);
    assert!(h.state().state.home.only.is_none());
    assert_eq!(names(&h, Zone::Now), ["login-ttl"]);
    // A chip whose project has no line left lets go.
    h.state_mut().state.home.only = Some("retired".into());
    h.run_steps(2);
    assert!(h.state().state.home.only.is_none());
}

#[test]
fn the_strip_is_folded_and_unfolds_one_line_per_running_orchestrator() {
    let (mut h, _tx) = home(1100.0, 1000.0, false);
    assert!(!h.state().state.saved.home_orchs_open, "folded by default");
    h.get_by_label("▸ Orchestrators · 4 running · 1 not running · 1 held · 6 answered today");
    assert!(h.query_by_label_contains("verifying the refunds fix").is_none());
    h.get_by_label_contains("▸ Orchestrators").click();
    h.run_steps(3);
    assert!(h.state().state.saved.home_orchs_open, "kept per repo");
    // One line each: what it says it does, what it holds, its count today.
    h.get_by_label_contains("verifying the refunds fix");
    h.get_by_label_contains("triaging the export bug");
    h.get_by_label("running; it has said nothing yet");
    h.get_by_label("holds 1");
    h.get_by_label("2 today");
    assert!(h.query_all_by_label("billing › api").count() >= 2, "the part's line and its card");
    // Onboarding is not running: no line of its own.
    assert_eq!(h.query_all_by_label("0 today").count(), 1, "the part's line; none for onboarding");
    h.get_by_label_contains("▾ Orchestrators").click();
    h.run_steps(3);
    assert!(!h.state().state.saved.home_orchs_open);
}

#[test]
fn the_pane_names_the_owner_and_who_escalated() {
    let (mut h, _tx) = home(crate::home_view::PANE_MIN_WIDTH + 400.0, 1000.0, false);
    h.get_by_label("refund-api").click();
    h.run_steps(4);
    h.get_by_label("Owner");
    h.get_by_label("billing › api · Billing API");
    h.get_by_label("retry-backoff").click();
    h.run_steps(4);
    h.get_by_label("Escalated");
    h.get_by_label("by billing · billing › main");
}

#[test]
fn off_home_has_no_chips_no_strip_and_groups_by_feeder_project() {
    let (app, tx) = engine_home(&caps());
    let mut h = Harness::builder().with_size([1100.0, 900.0]).build_ui_state(|ui, app: &mut App| app.draw(ui), app);
    fake_engine(&h, |_, _| None);
    let mut a = status_row("a", "in_flight", None, "agent", "working", 60.0);
    a["project"] = json!({"id": "p-atlas", "title": "atlas"});
    let b = status_row("b", "in_flight", None, "others", "QA pending", 120.0);
    for r in [a, b] {
        tx.send(event("status.updated", json!({"row": r}))).unwrap();
    }
    h.run_steps(4);
    assert!(h.state().state.home.owner_groups().is_empty());
    assert!(h.query_by_label_contains("Orchestrators ·").is_none());
    assert_eq!(names(&h, Zone::Flight), ["b", "a"], "no project first, then atlas");
    let saved = serde_json::to_string(&h.state().state.saved).unwrap();
    assert!(!saved.contains("home_orchs_open"), "nothing new in the saved file");
}

// --- Screenshots ---------------------------------------------------------------

fn shots_dir() -> std::path::PathBuf {
    std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../docs/design/desktop-screenshots")
}

fn check(name: &str, img: &image::RgbaImage, stale: &mut Vec<String>) {
    let path = shots_dir().join(format!("h5-{name}.png"));
    let bytes = png(img);
    if std::env::var(UPDATE).as_deref() == Ok("1") {
        std::fs::write(&path, &bytes).unwrap();
        println!("wrote {} ({} KB)", path.display(), bytes.len() / 1024);
        return;
    }
    let committed = image::open(&path).map(|i| i.to_rgba8());
    let changed = committed.as_ref().map(|c| changed_pixels(c, img)).unwrap_or(usize::MAX);
    if changed > STALE_PIXELS {
        let fresh = std::env::temp_dir().join(format!("lazyagent-h5-{name}.png"));
        std::fs::write(&fresh, &bytes).unwrap();
        stale.push(format!("{name}: {changed} pixels changed (tolerance {PIXEL_TOLERANCE}; new: {})", fresh.display()));
    }
}

/// Home's list, from its toolbar to `bottom`, the sidebar left out.
fn list_rect(h: &Harness<'static, App>, bottom: f32) -> egui::Rect {
    let left = h.get_by_label("In flight").rect().min.x - 30.0;
    egui::Rect::from_min_max(egui::pos2(left, 30.0), egui::pos2(1100.0, bottom))
}

#[test]
fn h5_screenshots_grouped_filtered_and_the_strip_dark_and_light() {
    let mut stale = vec![];
    let (mut h, _tx) = home(1100.0, 1100.0, true);
    let ctx = h.ctx.clone();
    for theme in ["dark", "light"] {
        if theme == "light" {
            h.state_mut().state.toggle_theme(&ctx);
        }
        // Grouped by owner, the strip folded.
        let Some(img) = render(&mut h) else { return };
        let bottom = h.get_by_label("cart-coupons").rect().max.y + 10.0;
        check(&format!("home-{theme}"), &crop(&img, list_rect(&h, bottom)), &mut stale);
        // The strip unfolded: its lines, down to the first zone.
        h.state_mut().state.saved.home_orchs_open = true;
        let img = render(&mut h).unwrap();
        let bottom = h.get_by_label("Now").rect().min.y - 4.0;
        check(&format!("strip-{theme}"), &crop(&img, list_rect(&h, bottom)), &mut stale);
        h.state_mut().state.saved.home_orchs_open = false;
        // Only billing.
        h.state_mut().state.home.only = Some("billing".into());
        let img = render(&mut h).unwrap();
        let bottom = h.get_by_label("cart-coupons").rect().max.y + 10.0;
        check(&format!("only-{theme}"), &crop(&img, list_rect(&h, bottom)), &mut stale);
        h.state_mut().state.home.only = None;
        h.run_steps(2);
    }
    assert!(
        stale.is_empty(),
        "H5's screenshots are stale: run `{UPDATE}=1 cargo test h5_` and commit docs/design/desktop-screenshots/\n{}",
        stale.join("\n")
    );
}
