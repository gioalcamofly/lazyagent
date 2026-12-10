//! "Move to…" (proposal 0015, H4): `m` on a worktree or a part, a drop on
//! a card, the targets the user may choose, the ⚠ base mismatch with its
//! retarget box, the open question that moves, and `hierarchy_move`.
//! Screenshots, dark and light, are checked against
//! docs/design/desktop-screenshots/h4-*.png (`LAZYAGENT_UPDATE_SCREENSHOTS=1
//! cargo test h4` writes them).

use super::h3::{rows, shots_dir, tree, worktrees};
use super::how::{PIXEL_TOLERANCE, STALE_PIXELS, UPDATE, changed_pixels, crop, png, render};
use super::*;
use crate::move_dialog::{METHOD, Subject};
use egui_kittest::kittest::NodeT;

fn harness(gpu: bool) -> (Harness<'static, App>, Calls, mpsc::Sender<Msg>) {
    let (mut app, tx) = app(worktrees());
    app.state.capabilities =
        Some(["status", "actionables", "hierarchy", "decisions", METHOD].iter().map(|c| c.to_string()).collect());
    app.state.inbox_loaded = 3;
    app.state.hierarchy = Some(serde_json::from_value(tree()).unwrap());
    let builder = Harness::builder().with_size([1100.0, 760.0]);
    let builder = if gpu { builder.wgpu() } else { builder };
    let mut h = builder.build_ui_state(|ui, app: &mut App| app.draw(ui), app);
    let calls = fake_engine(&h, |m, p| match m {
        "orchestrator_list" => Some(tree()),
        "hierarchy_move" => Some(json!({
            "what": p["key"], "kind": "item", "from": "bugs", "to": "billing", "dry_run": false,
            "noop": false, "rerouted": [{"id": "d1", "from": "bugs", "to": "billing"}], "holds_ended": [],
            "base_mismatch": null, "retarget": null, "open_briefs": ["d1"]})),
        _ => None,
    });
    rows(&tx);
    // fix-csv (bugs') has PR #47 on main, and a1's open question.
    let pr = json!({"number": 47, "title": "Fix CSV export", "state": "OPEN", "url": "https://github.com/o/r/pull/47",
                    "review_decision": "", "mergeable": "MERGEABLE", "checks": [], "base_ref": "main"});
    tx.send(event("pr_info.updated", json!({"path": "/r/repo-fix-csv", "pr_info": pr}))).unwrap();
    let mut d = brief("d1", "fix-csv", true);
    d["agent"] = json!("a1");
    tx.send(event("decision.created", json!({"decision": d}))).unwrap();
    h.run_steps(4);
    // Outside a terminal (the selected worktree's has the keyboard).
    h.key_press_modifiers(egui::Modifiers::CTRL, egui::Key::K);
    h.run_steps(2);
    (h, calls, tx)
}

fn press_m(h: &mut Harness<'static, App>, sel: &str) {
    h.state_mut().state.selected = Some(sel.into());
    h.run_steps(1);
    h.key_press(egui::Key::M);
    h.run_steps(3);
}

#[test]
fn m_lists_every_target_marks_the_mismatches_and_says_the_question_moves() {
    let (mut h, _, _) = harness(false);
    press_m(&mut h, "/r/repo-fix-csv");
    let d = h.state().state.move_dialog.clone().expect("m opens Move to…");
    assert_eq!(d.from, "bugs");
    assert!(matches!(&d.subject, Subject::Item { key, .. } if key == "repo:fix-csv"));
    let ids: Vec<&str> = d.targets.iter().map(|t| t.id.as_str()).collect();
    assert_eq!(ids, ["main", "billing", "billing.api", "bugs"]);
    let current: Vec<bool> = d.targets.iter().map(|t| t.current).collect();
    assert_eq!(current, [false, false, false, true]);
    // Its PR targets main: billing (and its part) use billing-rework.
    let mismatch: Vec<bool> = d.targets.iter().map(|t| t.mismatch).collect();
    assert_eq!(mismatch, [false, true, true, false]);
    assert_eq!(d.targets[2].base, "billing-rework", "a part targets its project's base");
    assert_eq!(d.selected, None, "nothing chosen yet");
    h.get_by_label("(owned by bugs)");
    h.get_by_label("bugs  (current)");
    h.get_by_label("base billing-rework");
    assert_eq!(h.query_all_by_label("base mismatch").count(), 2);
    h.get_by_label("The open question of a1 moves to the new owner.");
    assert!(h.get_by_label("Move").accesskit_node().is_disabled(), "choose where first");
    // ↓ chooses main, then billing: the mismatch is explained.
    h.key_press(egui::Key::ArrowDown);
    h.run_steps(2);
    assert_eq!(h.state().state.move_dialog.as_ref().unwrap().selected, Some(0));
    assert!(h.query_by_label("ask the worker to retarget").is_none());
    h.key_press(egui::Key::ArrowDown);
    h.run_steps(2);
    h.get_by_label_contains("Its PR #47 targets main; billing's base is billing-rework.");
    h.get_by_label("ask the worker to retarget");
    // ↓ past the part stops before the current owner.
    for _ in 0..3 {
        h.key_press(egui::Key::ArrowDown);
        h.run_steps(1);
    }
    assert_eq!(h.state().state.move_dialog.as_ref().unwrap().selected, Some(2));
}

#[test]
fn move_sends_hierarchy_move_with_retarget() {
    let (mut h, calls, _) = harness(false);
    press_m(&mut h, "/r/repo-fix-csv");
    h.get_by_label("move to billing").click();
    h.run_steps(2);
    h.get_by_label("ask the worker to retarget").click();
    h.run_steps(2);
    h.get_by_label("Move").click();
    h.run_steps(4);
    let sent = calls_of(&calls, METHOD);
    assert_eq!(sent, [json!({"key": "repo:fix-csv", "to": "orch:billing", "retarget": true})]);
    assert!(h.state().state.move_dialog.is_none(), "closed on success");
    assert!(
        h.state().state.toasts.iter().any(|t| t.text == "Moved fix-csv to billing; 1 open question re-routed"),
        "{:?}",
        h.state().state.toasts.iter().map(|t| t.text.clone()).collect::<Vec<_>>()
    );
    assert!(!calls_of(&calls, "orchestrator_list").is_empty(), "the tree again");
}

#[test]
fn a_refused_move_stays_in_the_dialog_with_the_rule() {
    let (mut h, _, _) = harness(false);
    *h.state().state.conn.fake.lock().unwrap() = Some(Box::new(|method, _| match method {
        "hierarchy_move" => Some(Err(lazyagent_proto::ClientError::Rpc(lazyagent_proto::RpcError {
            code: "VALIDATION_ERROR".into(),
            message: "Cannot move repo:fix-csv to main: no".into(),
            data: None,
        }))),
        _ => Some(Ok(json!({}))),
    }));
    press_m(&mut h, "/r/repo-fix-csv");
    h.key_press(egui::Key::ArrowDown);
    h.run_steps(1);
    h.key_press(egui::Key::Enter);
    h.run_steps(4);
    let d = h.state().state.move_dialog.clone().expect("still open");
    assert!(!d.busy);
    h.get_by_label_contains("Could not move it: ");
}

#[test]
fn a_part_moves_only_to_a_project() {
    let (mut h, calls, _) = harness(false);
    press_m(&mut h, "orch:billing.api");
    let d = h.state().state.move_dialog.clone().unwrap();
    assert_eq!(d.subject, Subject::Part { id: "billing.api".into() });
    let ids: Vec<&str> = d.targets.iter().map(|t| t.id.as_str()).collect();
    assert_eq!(ids, ["billing", "bugs"], "no main, no part");
    assert!(d.targets[0].current);
    h.get_by_label("move to bugs").click();
    h.run_steps(2);
    h.get_by_label("Move").click();
    h.run_steps(3);
    assert_eq!(calls_of(&calls, METHOD), [json!({"orch_id": "orch:billing.api", "to": "orch:bugs"})]);
    // A project's header or main does not move.
    h.state_mut().state.move_dialog = None;
    press_m(&mut h, "orch:billing");
    assert!(h.state().state.move_dialog.is_none());
}

#[test]
fn dropping_a_worktree_on_a_card_opens_the_same_confirmation() {
    let (mut h, calls, _) = harness(false);
    // The pointer enters bugs' card first: its actions show and its rows
    // settle where they are while hovered.
    let first = h.get_by_label("repo-fix-csv").rect().center();
    h.hover_at(first);
    h.run_steps(3);
    let from = h.get_by_label("repo-fix-csv").rect().center();
    let main = h.get_by_label("2 projects · 7 worktrees").rect().center();
    h.hover_at(from);
    h.run_steps(1);
    h.drag_at(from);
    h.run_steps(1);
    for i in 1..=6 {
        let f = i as f32 / 6.0;
        h.hover_at(from + (main - from) * f);
        h.run_steps(1);
    }
    assert!(egui::DragAndDrop::has_any_payload(&h.ctx), "dragging the worktree");
    // Released over the card (kittest's drop_at also removes the cursor,
    // which a real release does not).
    h.event(egui::Event::PointerButton {
        pos: main,
        button: egui::PointerButton::Primary,
        pressed: false,
        modifiers: egui::Modifiers::NONE,
    });
    h.run_steps(3);
    let d = h.state().state.move_dialog.clone().expect("the drop opens Move to…");
    assert_eq!(d.target().map(|t| t.id.as_str()), Some("main"), "the card it was dropped on");
    assert!(calls_of(&calls, METHOD).is_empty(), "nothing moves before Move");
    // Dropped where it already is: nothing opens.
    h.state_mut().state.move_dialog = None;
    h.state_mut().state.open_move("/r/repo-fix-csv", Some("bugs"));
    assert!(h.state().state.move_dialog.is_none());
}

#[test]
fn hierarchy_changed_reads_the_tree_again() {
    let (mut h, calls, tx) = harness(false);
    let before = calls_of(&calls, "orchestrator_list").len();
    tx.send(event(
        "hierarchy.changed",
        json!({"change": "item_moved", "key": "repo:fix-csv", "from": "bugs",
                                              "to": "billing", "by": "orch:main", "at": 1.0}),
    ))
    .unwrap();
    h.run_steps(3);
    assert!(calls_of(&calls, "orchestrator_list").len() > before);
}

// --- Screenshots ---------------------------------------------------------------

fn check(name: &str, img: &image::RgbaImage, stale: &mut Vec<String>) {
    let path = shots_dir().join(format!("h4-{name}.png"));
    let bytes = png(img);
    if std::env::var(UPDATE).as_deref() == Ok("1") {
        std::fs::write(&path, &bytes).unwrap();
        println!("wrote {} ({} KB)", path.display(), bytes.len() / 1024);
        return;
    }
    let committed = image::open(&path).map(|i| i.to_rgba8());
    let changed = committed.as_ref().map(|c| changed_pixels(c, img)).unwrap_or(usize::MAX);
    if changed > STALE_PIXELS {
        let fresh = std::env::temp_dir().join(format!("lazyagent-h4-{name}.png"));
        std::fs::write(&fresh, &bytes).unwrap();
        stale.push(format!("{name}: {changed} pixels changed (tolerance {PIXEL_TOLERANCE}; new: {})", fresh.display()));
    }
}

#[test]
fn h4_screenshots_of_the_move_dialog_dark_and_light() {
    let mut stale = vec![];
    let (mut h, _, _) = harness(true);
    let ctx = h.ctx.clone();
    for theme in ["dark", "light"] {
        if theme == "light" {
            h.state_mut().state.toggle_theme(&ctx);
        }
        h.state_mut().state.move_dialog = None;
        h.state_mut().state.open_move("/r/repo-fix-csv", Some("billing"));
        let Some(img) = render(&mut h) else { return };
        let title = h.get_by_label("(owned by bugs)").rect();
        let cancel = h.get_by_label("Cancel").rect();
        let rect = egui::Rect::from_min_max(
            egui::pos2(title.min.x - 90.0, title.min.y - 20.0),
            egui::pos2(title.min.x + 420.0, cancel.max.y + 20.0),
        );
        check(&format!("move-{theme}"), &crop(&img, rect), &mut stale);
    }
    assert!(
        stale.is_empty(),
        "H4's screenshots are stale: run `{UPDATE}=1 cargo test h4` and commit docs/design/desktop-screenshots/\n{}",
        stale.join("\n")
    );
}
