//! No side panel lies over its neighbour, or grows, because of what it
//! holds: long titles, branches, checks, agents and notes are wrapped or
//! elided in the width the panel has.

use super::*;
use crate::app::View;

const LONG_TITLE: &str = "Retry the export with a backoff when the storage answers too many requests, and say so in the \
     job's log and on the page that lists the exports";
const LONG_CHECK: &str =
    "integration / postgres-16 / python-3.14 / exports-and-reports-with-storage-emulator (shard 3 of 12, ubuntu-24.04)";
const LONG_BRANCH: &str =
    "feature/retry-the-export-with-an-exponential-backoff-when-the-storage-answers-too-many-requests";
const LONG_PATH: &str = "/r/repo-retry-the-export-with-an-exponential-backoff-when-the-storage-answers";
const LONG_AGENT: &str = "Implementer of the retries with an exponential backoff for every export of the storage";

/// The harness leaves this much around the app.
const MARGIN: f32 = 8.0;
/// Where the sidebar ends, at its default width.
const SIDEBAR_END: f32 = MARGIN + 290.0;

/// The worktree view with long names everywhere, no engine.
fn long_names(width: f32) -> (Harness<'static, App>, mpsc::Sender<Msg>) {
    let (mut app, tx) = app(vec![worktree(LONG_PATH, LONG_BRANCH, vec![agent("a1", LONG_AGENT, "running", "s1")])]);
    app.state.selected = Some(LONG_PATH.into());
    let mut h = headless().with_size([width, 760.0]).build_ui_state(|ui, app: &mut App| app.draw(ui), app);
    h.run_steps(3);
    (h, tx)
}

/// An overflow feeds back into a panel's stored width frame by frame.
fn settle(h: &mut Harness<'static, App>) {
    h.run_steps(12);
}

/// Every widget with this label (a truncated one keeps its full label).
fn rects(h: &Harness<'static, App>, label: &str) -> Vec<egui::Rect> {
    let found: Vec<_> = h.query_all_by_label(label).map(|n| n.rect()).collect();
    assert!(!found.is_empty(), "no {label:?}");
    found
}

/// The one rightmost with this label.
fn right_one(h: &Harness<'static, App>, label: &str) -> egui::Rect {
    rects(h, label).into_iter().max_by(|a, b| a.min.x.total_cmp(&b.min.x)).unwrap()
}

/// A right panel, from its title: `width` wide, nothing it holds is past
/// the window's edge, and the header's last button ends before it.
fn check_right_panel(h: &Harness<'static, App>, title: &str, holds: &[&str], end: f32, width: f32, what: &str) {
    let left = right_one(h, title).min.x;
    let button = right_one(h, "Shell ▸").max.x;
    assert!(button < left, "Shell ends at {button}, over {title:?} at {left} ({what})");
    assert!(end - left <= width, "{title:?} grew: {left} to {end} ({what})");
    for label in holds {
        let r = right_one(h, label);
        assert!(r.min.x >= left - 1.0 && r.max.x <= end, "{label:?} {r:?} is outside {left}..{end} ({what})");
    }
}

fn long_pr() -> serde_json::Value {
    let mut pr = pr_json();
    pr["title"] = json!(LONG_TITLE);
    pr["checks"][0]["name"] = json!(LONG_CHECK);
    pr["checks"][1]["name"] = json!(format!("{LONG_CHECK} again"));
    pr
}

#[test]
fn the_pr_panel_never_lies_over_the_worktree() {
    for width in [900.0, 1100.0, 1400.0] {
        let (mut h, tx) = long_names(width);
        h.state_mut().state.pr_panel = true;
        tx.send(event("pr_info.updated", json!({"path": LONG_PATH, "pr_info": long_pr()}))).unwrap();
        settle(&mut h);
        let (title, linked) = (format!("#7 {LONG_TITLE}"), format!("{LONG_CHECK} again"));
        let what = format!("{width} wide");
        check_right_panel(&h, "Pull request", &[&title, LONG_CHECK, &linked, "↻"], width - MARGIN, 320.0, &what);
        // No PR: its branch.
        h.state_mut().state.store.pr_info.insert(LONG_PATH.into(), None);
        settle(&mut h);
        check_right_panel(
            &h,
            "Pull request",
            &[&format!("No PR for {LONG_BRANCH}"), "↻"],
            width - MARGIN,
            320.0,
            &what,
        );
    }
}

/// The notes panel at its default width and at its narrowest, with a
/// conflict or a change meanwhile, and earlier notes.
#[test]
fn the_notes_panel_never_lies_over_the_worktree() {
    let line = format!("- {LONG_TITLE} {LONG_BRANCH}{LONG_BRANCH}\n");
    for (width, conflict) in [(900.0, false), (900.0, true), (1100.0, false), (1400.0, true)] {
        let (mut h, _tx) = long_names(width);
        let mut doc = crate::notes_view::NotesDoc::default();
        doc.loaded(notes_json(1, &line, Some("agent"), 100));
        doc.draft.push_str("- mine\n");
        if conflict {
            doc.save_failed(&lazyagent_proto::ClientError::Rpc(lazyagent_proto::RpcError {
                code: "CONFLICT".into(),
                message: "notes changed (rev 5): read them again".into(),
                data: Some(json!({"rev": 5, "text": line})),
            }));
        } else {
            doc.loaded(notes_json(3, "theirs", Some("orchestrator"), 100));
        }
        let now = crate::app::unix_now();
        let earlier = crate::notes_view::Earlier {
            items: vec![
                serde_json::from_value(json!({
                    "notes_id": "o1", "state": "orphan", "worktree_path": LONG_PATH, "agent_id": "a2",
                    "kind": "agent", "size": 300, "empty": false, "by": "agent", "updated_at": now - 90.0,
                    "ended_at": now - 60.0, "expires_at": now + 86_400.0}))
                .unwrap(),
            ],
            loaded: true,
            viewing: Some(("o1".into(), Some(line.clone()))),
            ..Default::default()
        };
        let s = &mut h.state_mut().state;
        s.notes.insert((LONG_PATH.into(), "a1".into()), doc);
        s.earlier.insert(LONG_PATH.into(), earlier);
        s.notes_open = true;
        settle(&mut h);
        let mut holds = vec!["Save", "Revert", "unsaved", "Adopt into this agent", "Hide", "Delete"];
        holds.push(if conflict { "Overwrite with mine" } else { "Keep editing (save will conflict)" });
        let what = format!("{width} wide, conflict: {conflict}");
        check_right_panel(&h, "Session notes", &holds, width - MARGIN, 380.0, &what);
        // Dragged to its narrowest: the same.
        let edge = egui::pos2(width - MARGIN - 380.0, 400.0);
        h.hover_at(edge);
        h.run_steps(2);
        h.drag_at(edge);
        h.run_steps(2);
        h.hover_at(egui::pos2(width - 20.0, 400.0));
        h.run_steps(2);
        // Released there (kittest's drop_at also removes the cursor, and the
        // panel then keeps its old width).
        h.event(egui::Event::PointerButton {
            pos: egui::pos2(width - 20.0, 400.0),
            button: egui::PointerButton::Primary,
            pressed: false,
            modifiers: egui::Modifiers::NONE,
        });
        settle(&mut h);
        check_right_panel(&h, "Session notes", &holds, width - MARGIN, 260.0, &format!("{what}, narrowest"));
    }
}

#[test]
fn the_pr_and_notes_panels_stay_side_by_side() {
    let (mut h, tx) = long_names(1200.0);
    let mut doc = crate::notes_view::NotesDoc::default();
    doc.loaded(notes_json(1, LONG_TITLE, Some("agent"), 8192));
    h.state_mut().state.notes.insert((LONG_PATH.into(), "a1".into()), doc);
    h.state_mut().state.pr_panel = true;
    h.state_mut().state.notes_open = true;
    tx.send(event("pr_info.updated", json!({"path": LONG_PATH, "pr_info": long_pr()}))).unwrap();
    settle(&mut h);
    // What is left for the worktree is narrower than its header's buttons:
    // its tab (the sidebar has the same label) still starts after the sidebar.
    for r in rects(&h, LONG_AGENT) {
        assert!(r.min.x < 60.0 || r.min.x >= SIDEBAR_END, "the tab {r:?} starts under the sidebar");
    }
    let pr = right_one(&h, "Pull request").min.x;
    check_right_panel(&h, "Pull request", &[LONG_CHECK, "↻"], 1200.0 - MARGIN, 320.0, "both");
    check_right_panel(&h, "Session notes", &["Save", "Revert"], pr, 400.0, "both");
}

/// The terminal takes the column's width, whatever its tabs take: a wider
/// row of tabs once carried it under the panel, over the panel's edge.
#[test]
fn many_tabs_never_push_the_terminal_under_the_panel() {
    let agents = (1..=4).map(|i| agent(&format!("a{i}"), LONG_AGENT, "running", &format!("s{i}"))).collect();
    let (mut app, _tx) = app(vec![worktree(LONG_PATH, LONG_BRANCH, agents)]);
    app.state.selected = Some(LONG_PATH.into());
    app.state.pr_panel = true;
    let mut h = headless().with_size([1000.0, 760.0]).build_ui_state(|ui, app: &mut App| app.draw(ui), app);
    settle(&mut h);
    let edge = right_one(&h, "Pull request").min.x - 11.0;
    // Just inside the panel's edge the pointer resizes it; on its contents
    // it is not the terminal's.
    for (dx, icon) in [(0.0, egui::CursorIcon::ResizeHorizontal), (40.0, egui::CursorIcon::Default)] {
        h.hover_at(egui::pos2(edge + dx, 500.0));
        h.run_steps(2);
        assert_eq!(h.output().platform_output.cursor_icon, icon, "{dx} from the panel's edge");
    }
}

/// The sidebar's list: long worktree, branch and agent names.
#[test]
fn the_sidebar_keeps_its_width_with_long_names() {
    for width in [800.0, 1400.0] {
        let (h, _tx) = {
            let (mut h, tx) = long_names(width);
            settle(&mut h);
            (h, tx)
        };
        let collapse = right_one(&h, "«").max.x;
        assert!(collapse <= SIDEBAR_END, "the sidebar grew: « ends at {collapse} ({width} wide)");
        let name = LONG_PATH.trim_start_matches("/r/");
        for label in [name, LONG_AGENT] {
            let r = rects(&h, label).into_iter().min_by(|a, b| a.min.x.total_cmp(&b.min.x)).unwrap();
            assert!(r.max.x <= SIDEBAR_END, "{label:?} {r:?} runs out of the sidebar ({width} wide)");
        }
        // The header beside it starts after it.
        let title = right_one(&h, name).min.x;
        assert!(title >= SIDEBAR_END, "the header starts at {title}, under the sidebar ({width} wide)");
    }
}

/// The sidebar's cards: long titles, parts and worktrees.
#[test]
fn the_card_sidebar_keeps_its_width_with_long_names() {
    use super::h3::{cards, tree};
    let mut list = tree();
    let part = &mut list["root"]["children"][0]["children"][0];
    part["title"] = json!(LONG_TITLE);
    let (mut h, _) = cards(true, Some(list));
    let long = worktree(LONG_PATH, LONG_BRANCH, vec![agent("a1", LONG_AGENT, "running", "s1")]);
    h.state_mut().state.store.worktrees.push(serde_json::from_value(long).unwrap());
    settle(&mut h);
    let collapse = right_one(&h, "«").max.x;
    assert!(collapse <= SIDEBAR_END, "the sidebar grew: « ends at {collapse}");
    for label in [LONG_TITLE, LONG_PATH.trim_start_matches("/r/")] {
        for r in rects(&h, label) {
            assert!(r.max.x <= SIDEBAR_END, "{label:?} {r:?} runs out of the sidebar");
        }
    }
    for label in ["running", "red CI or conflict"] {
        for r in h.query_all_by_label_contains(label).map(|n| n.rect()) {
            assert!(r.max.x <= SIDEBAR_END, "{label:?} {r:?} runs out of the sidebar");
        }
    }
}

/// The Diff view's file list beside the code, and the Diff view beside the
/// PR panel: long paths and long code lines.
#[test]
fn the_diff_file_list_never_lies_over_the_code() {
    for (width, nowrap) in [(1000.0, false), (1000.0, true), (1400.0, false), (1400.0, true)] {
        let (mut h, _tx) = long_names(width);
        let text = sample_diff(3, 8)
            .replace("src/f1.rs", &format!("src/{LONG_BRANCH}.rs"))
            .replace("compute_better(", &format!("compute_better(/* {LONG_TITLE} {LONG_TITLE} */ "));
        let s = &mut h.state_mut().state;
        s.saved.diff_nowrap = nowrap;
        s.diff = Some(crate::diff_view::DiffState::loaded(LONG_PATH, LONG_BRANCH, crate::diff::parse(&text)));
        s.diff_open = true;
        s.store.pr_info.insert(LONG_PATH.into(), Some(serde_json::from_value(long_pr()).unwrap()));
        s.pr_panel = true;
        settle(&mut h);
        let what = format!("{width} wide, nowrap: {nowrap}");
        let code = h.state().state.diff.as_ref().unwrap().rows_rect;
        for r in rects(&h, &format!("src/{LONG_BRANCH}.rs")).into_iter().chain(rects(&h, "◂")) {
            assert!(r.max.x <= code.min.x, "{r:?} of the file list is over the code {code:?} ({what})");
        }
        let hide = right_one(&h, "◂").max.x;
        assert!(hide <= SIDEBAR_END + MARGIN + 260.0, "the file list grew: {hide} ({what})");
        let pr = right_one(&h, "Pull request").min.x;
        assert!(code.max.x < pr, "the code {code:?} is under the PR panel at {pr} ({what})");
        let back = right_one(&h, "Back (Ctrl+D)");
        assert!(back.max.x < pr, "Back {back:?} is under the PR panel at {pr} ({what})");
    }
}

/// The "How lazyagent works" page's contents list (its titles are fixed).
#[test]
fn the_guide_contents_never_lie_over_the_page() {
    let (mut h, _tx) = long_names(700.0);
    h.state_mut().state.view = View::Guide;
    settle(&mut h);
    let sections: Vec<String> = h.state_mut().state.guide.concepts().sections.iter().map(|s| s.title.clone()).collect();
    // Each title twice: in the list, and over its section of the page.
    for title in &sections {
        let found = rects(&h, title);
        let nav = found.iter().map(|r| r.max.x).fold(f32::MAX, f32::min);
        let page = found.iter().map(|r| r.min.x).fold(0.0, f32::max);
        assert!(found.len() < 2 || nav < page, "{title:?}: the list ends at {nav}, the page starts at {page}");
    }
    assert!(!sections.is_empty());
}
