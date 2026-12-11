//! A project's or a part's orchestrator whose session is not running
//! (proposal 0015, after an engine restart or an exit): its card, its part
//! row and its page offer to start one with the spawn dialog's choices
//! (new, resume the last, pick), as a worktree's agent; the spawn goes to
//! the engine as kind orchestrator with its orch_id.

use super::h3::{cards, tree};
use super::how::{PIXEL_TOLERANCE, STALE_PIXELS, UPDATE, changed_pixels, crop, png, render};
use super::*;

fn select(h: &mut Harness<'static, App>, key: &str) {
    h.state_mut().state.selected = Some(key.into());
    h.state_mut().state.focus_request = Some(crate::app::Focus::Sidebar);
    h.run_steps(3);
}

/// The fake engine, answering spawn_agent as the real one does for an
/// orchestrator session.
fn engine(h: &Harness<'static, App>) -> Calls {
    let list = tree();
    fake_engine(h, move |m, p| match m {
        "orchestrator_list" => Some(list.clone()),
        "spawn_agent" => Some(json!({
            "worktree_path": format!("__orch__:{}", p["orch_id"].as_str().unwrap_or("")),
            "agent_id": "", "status": "spawned", "cursor": 7, "session_id": "so-new"})),
        _ => None,
    })
}

#[test]
fn a_project_not_running_starts_from_its_page_with_resume_last() {
    let (mut h, _) = cards(true, Some(tree()), false);
    let calls = engine(&h);
    select(&mut h, "orch:bugs");
    h.get_by_label("Its session is not running");
    h.get_by_label("Start a session…").click();
    h.run_steps(3);
    // The spawn dialog, for bugs' session: no label of its own to give.
    h.get_by_label("Start the session of bugs");
    assert!(h.query_by_label("Label").is_none());
    h.get_by_label("New");
    h.get_by_label("Resume (pick, r)");
    // Resume its last conversation.
    h.get_by_label("Resume the last (l)").click();
    h.run_steps(2);
    h.get_by_label("Spawn").click();
    h.run_steps(4);
    let sent = calls_of(&calls, "spawn_agent");
    assert_eq!(sent.len(), 1);
    assert_eq!(sent[0]["kind"], "orchestrator");
    assert_eq!(sent[0]["orch_id"], "bugs");
    assert_eq!(sent[0]["resume_mode"], "last");
    assert_eq!(sent[0]["label"], json!(null));
    assert!(sent[0].get("worktree_path").is_none());
    // Its page stays selected: its session shows there once it runs.
    let s = &h.state().state;
    assert!(s.dialog.is_none());
    assert_eq!(s.selected.as_deref(), Some("orch:bugs"));
}

#[test]
fn the_card_offers_start_only_while_its_session_is_not_running() {
    let (mut h, _) = cards(true, Some(tree()), false);
    let calls = engine(&h);
    // billing runs: Talk, no Start.
    select(&mut h, "orch:billing");
    h.get_by_label("Talk");
    assert!(h.query_by_label("Start").is_none());
    assert!(h.query_by_label("Start a session…").is_none());
    // bugs does not: Start opens the dialog, new by default.
    select(&mut h, "orch:bugs");
    h.get_by_label("Start").click();
    h.run_steps(3);
    h.get_by_label("Start the session of bugs");
    h.get_by_label("Spawn").click();
    h.run_steps(4);
    let sent = calls_of(&calls, "spawn_agent");
    assert_eq!((sent[0]["orch_id"].as_str(), sent[0]["resume_mode"].as_str()), (Some("bugs"), Some("new")));
}

#[test]
fn a_subagent_part_or_a_retired_project_offers_no_start() {
    let mut list = tree();
    list["root"]["children"][0]["children"][0]["mode"] = json!("subagent");
    list["root"]["children"][1]["state"] = json!("retired");
    let (h, _) = cards(true, Some(list), false);
    let s = &h.state().state;
    assert!(!s.orch_startable("billing.api"), "a subagent part has no session");
    assert!(!s.orch_startable("bugs"), "retired");
    assert!(!s.orch_startable("billing"), "running");
    assert!(!s.orch_startable("main"), "main starts as before");
    let (h, _) = cards(true, Some(tree()), false);
    assert!(h.state().state.orch_startable("billing.api"), "a part's own session, not running");
    assert!(h.state().state.orch_startable("bugs"));
}

fn check(name: &str, img: &image::RgbaImage, stale: &mut Vec<String>) {
    let path = super::h3::shots_dir().join(format!("orch-start-{name}.png"));
    let bytes = png(img);
    if std::env::var(UPDATE).as_deref() == Ok("1") {
        std::fs::write(&path, &bytes).unwrap();
        println!("wrote {} ({} KB)", path.display(), bytes.len() / 1024);
        return;
    }
    let committed = image::open(&path).map(|i| i.to_rgba8());
    let changed = committed.as_ref().map(|c| changed_pixels(c, img)).unwrap_or(usize::MAX);
    if changed > STALE_PIXELS {
        let fresh = std::env::temp_dir().join(format!("lazyagent-orch-start-{name}.png"));
        std::fs::write(&fresh, &bytes).unwrap();
        stale.push(format!("{name}: {changed} pixels changed (tolerance {PIXEL_TOLERANCE}; new: {})", fresh.display()));
    }
}

#[test]
fn orch_start_screenshots_dark_and_light() {
    let mut stale = vec![];
    let (mut h, _) = cards(true, Some(tree()), true);
    let _calls = engine(&h);
    let ctx = h.ctx.clone();
    for theme in ["dark", "light"] {
        if theme == "light" {
            h.state_mut().state.toggle_theme(&ctx);
        }
        // bugs' page: not running, the Start action on its card and page.
        select(&mut h, "orch:bugs");
        let Some(img) = render(&mut h) else { return };
        check(&format!("page-{theme}"), &img, &mut stale);
        // The dialog.
        h.state_mut().state.open_dialog(crate::dialogs::Kind::Spawn);
        let img = render(&mut h).unwrap();
        let title = h.get_by_label("Start the session of bugs").rect();
        let rect = egui::Rect::from_min_max(
            egui::pos2(title.min.x - 24.0, title.min.y - 24.0),
            egui::pos2(title.min.x + 490.0, title.min.y + 300.0),
        );
        check(&format!("dialog-{theme}"), &crop(&img, rect), &mut stale);
        h.state_mut().state.dialog = None;
        h.run_steps(2);
    }
    assert!(
        stale.is_empty(),
        "the orch-start screenshots are stale: run `{UPDATE}=1 cargo test orch_start` and commit docs/design/desktop-screenshots/\n{}",
        stale.join("\n")
    );
}
