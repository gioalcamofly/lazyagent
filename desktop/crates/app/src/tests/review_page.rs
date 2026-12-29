//! A line's full page (home_view/page.rs): Enter, `v` or the pane's button
//! on a line with a review card opens it in place of the list; its keys act
//! on that line only; Esc or its button goes back with the line selected.
//! Then the other two ways to read more at once: the detail pane's width and
//! the UI's zoom, both kept.

use super::review_card::{HEAD, KEY, WIDE, has, moved_on, open};
use super::*;
use crate::app::View;

const BACK: &str = "← Home  (Esc)";
const FULL_PAGE: &str = "Open full page · v";

/// Home with the case's line selected and its card not open.
fn closed(name: &str, width: f32) -> (Harness<'static, App>, mpsc::Sender<Msg>, Calls) {
    let (mut h, tx, calls) = open(name, width, true);
    h.state_mut().state.home.expanded = None;
    h.run_steps(2);
    (h, tx, calls)
}

fn on_page(h: &Harness<'static, App>) -> bool {
    let open = h.state().state.home.page.is_some();
    assert_eq!(h.query_by_label(BACK).is_some(), open);
    assert_eq!(h.query_by_label_contains("fold (i)").is_none(), open, "the page is in place of the list");
    open
}

fn press(h: &mut Harness<'static, App>, key: egui::Key) {
    h.key_press(key);
    h.run_steps(3);
}

#[test]
fn enter_v_and_the_button_open_the_page_and_esc_goes_back_to_the_line() {
    for width in [1400.0, WIDE] {
        for key in [egui::Key::Enter, egui::Key::V] {
            let (mut h, _tx, _) = closed("focused", width);
            press(&mut h, key);
            assert!(on_page(&h), "{key:?} at {width}");
            for text in ["SUMMARY", "REVIEWER", "NEXT STEP", "FACTS", "OTHER ACTIONS", "◆ your review"] {
                h.get_by_label(text);
            }
            press(&mut h, egui::Key::Escape);
            assert!(!on_page(&h));
            let home = &h.state().state.home;
            assert_eq!((home.selected.as_deref(), home.expanded.as_deref()), (Some(KEY), None), "as it was");
        }
    }
    // From the pane: its card is still open there on the way back.
    let (mut h, _tx, _) = open("focused", WIDE, true);
    h.state_mut().state.home.selected = Some("repo:docs-index".into());
    h.run_steps(2);
    h.get_by_label(FULL_PAGE).click();
    h.run_steps(3);
    assert!(on_page(&h));
    assert!(h.query_by_label(FULL_PAGE).is_none() && h.query_by_label("Close · Esc").is_none());
    h.get_by_label(BACK).click();
    h.run_steps(3);
    assert!(!on_page(&h));
    let home = &h.state().state.home;
    assert_eq!((home.selected.as_deref(), home.expanded.as_deref()), (Some(KEY), Some(KEY)));
    h.get_by_label(FULL_PAGE);
}

#[test]
fn the_places_to_look_at_are_beside_the_summary_when_there_is_room() {
    for (width, beside) in [(WIDE, true), (1100.0, false)] {
        let (mut h, _tx, _) = closed("focused", width);
        press(&mut h, egui::Key::V);
        h.run_steps(3);
        let (summary, path) = (h.get_by_label("SUMMARY").rect(), h.get_by_label("src/retry.py:3-4").rect());
        let (reviewer, next) = (h.get_by_label("REVIEWER").rect(), h.get_by_label("NEXT STEP").rect());
        let question = h.get_by_label_contains("Is 5 attempts enough").rect();
        assert_eq!(path.min.x > summary.max.x + 200.0, beside, "{width}");
        assert_eq!(path.min.y > reviewer.max.y, !beside, "{width}");
        assert!(question.min.y > path.max.y && next.min.y > question.max.y, "{width}");
        assert_eq!(has(&h, "WHERE TO LOOK"), beside);
        assert!(question.max.x <= width);
    }
    // Nothing to point at: one column.
    let (mut h, _tx, _) = closed("auto-ok", WIDE);
    press(&mut h, egui::Key::V);
    assert!(on_page(&h) && !has(&h, "WHERE TO LOOK"));
}

#[test]
fn keys_on_the_page_act_on_its_line_and_never_on_the_list() {
    let (mut h, _tx, calls) = closed("auto-ok", WIDE);
    press(&mut h, egui::Key::V);
    // What moves, folds or filters the list does nothing.
    for key in [egui::Key::J, egui::Key::ArrowDown, egui::Key::Tab, egui::Key::Num4, egui::Key::F, egui::Key::I] {
        press(&mut h, key);
    }
    press(&mut h, egui::Key::Enter);
    let s = &h.state().state;
    assert_eq!((s.home.selected.as_deref(), s.home.focus_mode, s.saved.home_fold), (Some(KEY), false, false));
    assert!(on_page(&h));
    // A form opens on the page; Esc closes it, then the page.
    press(&mut h, egui::Key::Z);
    assert_eq!(h.state().state.home.parking.as_deref(), Some(KEY));
    press(&mut h, egui::Key::Escape);
    assert!(on_page(&h) && h.state().state.home.parking.is_none());
    h.key_press_modifiers(egui::Modifiers::SHIFT, egui::Key::X);
    h.run_steps(3);
    assert_eq!(h.state().state.home.closing.as_deref(), Some(KEY));
    press(&mut h, egui::Key::Escape);
    assert!(on_page(&h) && h.state().state.home.closing.is_none());
    // Seen by its key, Approve by its button, each with the Undo here.
    h.key_press_modifiers(egui::Modifiers::SHIFT, egui::Key::S);
    h.run_steps(3);
    assert_eq!(calls_of(&calls, "owner_seen"), [json!({"key": KEY, "sha": HEAD, "source": "home"})]);
    h.get_by_label("Undo  (Ctrl+Z)");
    let (mut h, _tx, calls) = closed("focused", WIDE);
    press(&mut h, egui::Key::Enter);
    h.get_by_label("Approve · ⇧A").click();
    h.run_steps(3);
    let [sent] = calls_of(&calls, "owner_approve").try_into().unwrap();
    assert_eq!((&sent["key"], &sent["sha"]), (&json!(KEY), &json!(HEAD)));
    assert!(on_page(&h));
}

/// The selected line may leave the list (a fold, another zone) while its
/// page is open: the keys still act on it, not on the list's first line.
#[test]
fn the_page_follows_its_line_and_closes_when_it_is_gone() {
    let (mut h, tx, calls) = closed("auto-ok", WIDE);
    h.state_mut().state.saved.home_fold = true;
    press(&mut h, egui::Key::V);
    moved_on(&tx);
    h.run_steps(3);
    assert!(on_page(&h), "in flight now, folded away in the list");
    h.key_press_modifiers(egui::Modifiers::SHIFT, egui::Key::A);
    h.run_steps(3);
    assert!(calls_of(&calls, "owner_approve").iter().all(|p| p["key"] == KEY));
    h.state_mut().state.status_rows.remove(KEY);
    h.state_mut().state.inbox_gen += 1;
    h.run_steps(3);
    assert!(!on_page(&h));
    assert!(h.state().state.toasts.iter().any(|t| t.text.contains("left Home")));
}

#[test]
fn a_path_opens_the_diff_and_home_comes_back_to_the_page() {
    let (mut h, _tx, _) = closed("focused", WIDE);
    press(&mut h, egui::Key::V);
    h.run_steps(3);
    h.get_by_label("src/retry.py:3-4").click();
    h.run_steps(3);
    assert!(h.state().state.view == View::Worktrees && h.state().state.diff_open);
    h.state_mut().state.go_home();
    h.run_steps(3);
    assert!(on_page(&h));
}

#[test]
fn a_brief_keeps_its_keys_and_a_line_without_a_review_expands() {
    // Behind the review: `v` is the brief's, Enter the page's.
    let brief_item = brief_item("d1", "export-retries", "round", true);
    let (mut h, tx, _) = closed("focused", WIDE);
    tx.send(event("decision.created", json!({"decision": brief("d1", "export-retries", true)}))).unwrap();
    tx.send(event("actionable.created", json!({"item": brief_item}))).unwrap();
    let mut row = serde_json::to_value(&h.state().state.status_rows[KEY]).unwrap();
    row["needs_you"]["count"] = json!(2);
    row["needs_you"]["items"].as_array_mut().unwrap().push(json!({
        "id": brief_item["id"], "kind": "decision", "level": "round", "state": "decide", "since": 1.0}));
    tx.send(event("status.updated", json!({"row": row}))).unwrap();
    h.run_steps(3);
    let brief = |h: &Harness<'static, App>| h.state().state.decision.as_ref().map(|d| d.id.clone());
    press(&mut h, egui::Key::V);
    assert_eq!(brief(&h).as_deref(), Some("d1"));
    press(&mut h, egui::Key::Escape);
    press(&mut h, egui::Key::Enter);
    assert!(on_page(&h) && brief(&h).is_none());
    // From the page too, and back to it.
    press(&mut h, egui::Key::V);
    assert_eq!(brief(&h).as_deref(), Some("d1"));
    press(&mut h, egui::Key::Escape);
    assert!(on_page(&h) && brief(&h).is_none());
    press(&mut h, egui::Key::Escape);
    h.state_mut().state.home.expanded = Some(KEY.into());
    h.run_steps(3);
    h.get_by_label("Open full page · Enter");
    // No review card: Enter expands, `v` finds no brief.
    h.state_mut().state.home.selected = Some("repo:search-filters".into());
    press(&mut h, egui::Key::Enter);
    assert_eq!(h.state().state.home.expanded.as_deref(), Some("repo:search-filters"));
    assert!(!on_page(&h) && !has(&h, "Open full page"));
    press(&mut h, egui::Key::V);
    assert!(!on_page(&h));
}

#[test]
fn enter_opens_the_page_from_focus_mode_too() {
    let (mut h, _tx, _) = closed("focused", WIDE);
    press(&mut h, egui::Key::F);
    press(&mut h, egui::Key::Enter);
    assert!(on_page(&h));
    press(&mut h, egui::Key::Escape);
    assert!(h.state().state.home.focus_mode && h.state().state.home.page.is_none());
}

/// `$TMPDIR/lazyagent-desktop-review-page.png` (offscreen; skipped without
/// a GPU unless LAZYAGENT_REQUIRE_GPU).
#[test]
fn review_page_screenshot() {
    let (mut h, _tx, _) = closed("focused", WIDE);
    press(&mut h, egui::Key::V);
    h.run_steps(3);
    match h.render() {
        Ok(image) => image.save(std::env::temp_dir().join("lazyagent-desktop-review-page.png")).unwrap(),
        Err(e) if std::env::var("LAZYAGENT_REQUIRE_GPU").as_deref() == Ok("1") => panic!("{e}"),
        Err(e) => eprintln!("skipped: {e}"),
    }
}

/// Whatever the agents write: nothing runs over the next column or the edge.
#[test]
fn long_words_wrap_in_their_column() {
    let (mut h, tx, _) = closed("focused", WIDE);
    let long = "src/exports/a_very_long_directory_name_that_does_not_end/".repeat(6);
    let mut full = serde_json::to_value(&h.state().state.status_rows[KEY]).unwrap();
    full["summary"]["text"] = json!(format!("{long} and `{long}`\n- {long}"));
    full["risk_review"]["verdict"]["reason"] = json!(long.clone());
    let path = long.clone();
    fake_engine(&h, move |m, p| {
        (m == "rules_explain").then(|| {
            json!({"key": p["key"], "rule": null, "risk_review": {"state": "verdict", "text": "", "record": {
                "id": "v-FOCUSED", "verdict": "FOCUSED", "sha": HEAD, "reason": path.clone(), "missing": [],
                "overrides": [], "gates": [], "ceiling": "FOCUSED", "pr": 41, "questions": [
                    {"id": "Q1", "file_line": format!("{path}:4"), "text": path.clone(), "author_clearable": false}],
                "critical_paths": [{"path": path.clone(), "lines": "3-4", "gate": path.clone(), "check": path.clone()}]}}})
        })
    });
    h.state_mut().state.risks.clear();
    tx.send(event("status.updated", json!({"row": full}))).unwrap();
    press(&mut h, egui::Key::V);
    h.run_steps(6);
    let split = h.get_by_label("WHERE TO LOOK").rect().min.x;
    let texts: Vec<egui::Rect> = h.query_all_by_label_contains(&long).map(|n| n.rect()).collect();
    assert!(texts.iter().any(|r| r.min.x > split) && texts.iter().any(|r| r.min.x < split), "both columns");
    for r in texts {
        assert!(r.max.x <= if r.min.x < split { split } else { WIDE }, "{r:?} runs over ({split})");
    }
}

// --- The detail pane's width ---------------------------------------------------

/// The pane's width as last drawn.
fn pane_width(h: &Harness<'static, App>) -> f32 {
    h.state().state.home.pane_drawn.expect("the pane is drawn").1
}

fn drag_pane(h: &mut Harness<'static, App>, window: f32, by: f32) {
    let from = egui::pos2(window - 8.0 - pane_width(h), 500.0);
    h.drag_at(from);
    h.run_steps(2);
    h.hover_at(from + egui::vec2(by, 0.0));
    h.run_steps(2);
    h.drop_at(from + egui::vec2(by, 0.0));
    h.run_steps(3);
}

#[test]
fn the_pane_can_take_most_of_a_wide_window_and_leaves_the_list_room() {
    use crate::home_view::pane_most;
    assert_eq!(pane_most(2000.0, 1700.0), 1200.0, "60 % of the window");
    assert_eq!(pane_most(1720.0, 1200.0), 840.0, "a wide sidebar: the list keeps its room");
    assert_eq!(pane_most(400.0, 300.0), 320.0, "never under the least");
}

#[test]
fn a_dragged_pane_keeps_its_width_and_a_smaller_window_only_borrows_from_it() {
    let (mut h, _tx, _) = open("focused", WIDE, true);
    let start = pane_width(&h);
    assert_eq!((start, h.state().state.saved.home_pane_width), (crate::home_view::PANE_WIDTH, None));
    drag_pane(&mut h, WIDE, -400.0);
    let wide = pane_width(&h);
    assert!((wide - start - 400.0).abs() < 12.0, "{start} → {wide}");
    assert_eq!(h.state().state.saved.home_pane_width, Some(wide));
    // The wider pane holds wider cards, and the content does not push it on.
    h.run_steps(10);
    assert_eq!(pane_width(&h), wide);
    // Past its most: 60 % of the window.
    drag_pane(&mut h, WIDE, -800.0);
    let most = pane_width(&h);
    assert_eq!(most, (WIDE * 0.6).floor());
    // A smaller window clamps it and does not forget it; back, it is back.
    h.set_size(egui::vec2(1540.0, 960.0));
    h.run_steps(4);
    assert!(pane_width(&h) < most);
    assert_eq!(h.state().state.saved.home_pane_width, Some(most));
    h.set_size(egui::vec2(WIDE, 960.0));
    h.run_steps(4);
    assert_eq!(pane_width(&h), most);
    // Written, and read again by the next start.
    let path = crate::persist::path("/r/repo", &h.state().state.conn.env);
    h.state_mut().state.flush_saved();
    assert_eq!(crate::persist::load(&path).home_pane_width, Some(most));
}

#[test]
fn the_kept_width_is_restored_within_the_window() {
    for (kept, shown) in [(700.0, 700.0), (5000.0, (WIDE * 0.6).floor()), (10.0, 320.0)] {
        let (mut app, tx) = engine_home(&super::review_card::caps());
        app.state.saved.home_pane_width = Some(kept);
        let mut h = headless().with_size([WIDE, 960.0]).build_ui_state(|ui, app: &mut App| app.draw(ui), app);
        super::review_card::draft(&tx, "focused");
        h.run_steps(6);
        assert_eq!(pane_width(&h), shown, "{kept}");
        assert_eq!(h.state().state.saved.home_pane_width, Some(kept), "only a drag changes it");
    }
}

// --- The UI's zoom -------------------------------------------------------------

/// As winit reports them: Ctrl is `command` too.
const ZOOM: egui::Modifiers = egui::Modifiers { ctrl: true, command: true, shift: true, ..egui::Modifiers::NONE };

fn zoomed(h: &mut Harness<'static, App>, modifiers: egui::Modifiers, key: egui::Key) -> (f32, f32) {
    h.key_press_modifiers(modifiers, key);
    h.run_steps(3);
    (h.ctx.zoom_factor(), h.state().state.font_size)
}

#[test]
fn ctrl_shift_zooms_the_ui_and_ctrl_alone_the_terminals_font() {
    use egui::Key::{Equals, Minus, Num0, Plus};
    let (mut h, _tx, _) = closed("focused", WIDE);
    let font = h.state().state.font_size;
    let ctrl = egui::Modifiers::CTRL;
    // Shift+= is "+" on most keyboards.
    assert_eq!(zoomed(&mut h, ZOOM, Equals), (1.1, font));
    assert_eq!(zoomed(&mut h, ZOOM, Plus), (1.2, font));
    assert_eq!(h.state().state.saved.ui_zoom, Some(1.2));
    assert_eq!(zoomed(&mut h, ctrl, Equals), (1.2, font + 1.0));
    assert_eq!(zoomed(&mut h, ctrl, Plus), (1.2, font + 2.0));
    assert_eq!(zoomed(&mut h, ctrl, Minus), (1.2, font + 1.0));
    assert_eq!(zoomed(&mut h, ctrl, Num0), (1.2, font));
    assert_eq!(zoomed(&mut h, ZOOM, Minus), (1.1, font));
    // Within its range, by tenths, from either end.
    for _ in 0..12 {
        zoomed(&mut h, ZOOM, Equals);
    }
    assert_eq!(h.ctx.zoom_factor(), 2.0);
    for _ in 0..15 {
        zoomed(&mut h, ZOOM, Minus);
    }
    assert_eq!(h.ctx.zoom_factor(), 0.75);
    assert_eq!(zoomed(&mut h, ZOOM, Equals), (0.8, font));
    // Kept, and written.
    let path = crate::persist::path("/r/repo", &h.state().state.conn.env);
    h.state_mut().state.flush_saved();
    assert_eq!(crate::persist::load(&path).ui_zoom, Some(0.8));
    // Where Shift+0 types "=", the key is still 0's.
    let (physical_key, modifiers) = (Some(Num0), ZOOM);
    h.event(egui::Event::Key { key: Equals, physical_key, pressed: true, repeat: false, modifiers });
    h.run_steps(3);
    assert_eq!((h.ctx.zoom_factor(), h.state().state.saved.ui_zoom), (1.0, None));
}

#[test]
fn the_kept_zoom_applies_at_the_start_within_its_range() {
    for (kept, factor) in [(None, 1.0), (Some(1.3), 1.3), (Some(9.0), 2.0), (Some(0.1), 0.75)] {
        let (mut app, _tx) = engine_home(&super::review_card::caps());
        app.state.saved.ui_zoom = kept;
        let mut h = harness(app);
        h.run_steps(3);
        assert_eq!(h.ctx.zoom_factor(), factor, "{kept:?}");
    }
}

/// The terminal has the keyboard: the zoom keys never reach its program.
#[test]
fn the_zoom_keys_do_not_type_in_a_terminal() {
    let (app, _tx) = app(vec![worktree("/r/repo", "main", vec![agent("a1", "Agent", "running", "s1")])]);
    let mut h = harness(app);
    h.run_steps(3);
    assert!(h.state().state.terminal_focused);
    assert_eq!(zoomed(&mut h, ZOOM, egui::Key::Equals).0, 1.1);
    assert_eq!(zoomed(&mut h, ZOOM, egui::Key::Minus).0, 1.0);
    let pane = h.state().state.panes.get("s1").cloned().unwrap();
    assert!(pane.inner.lock().unwrap().held.is_empty());
}
