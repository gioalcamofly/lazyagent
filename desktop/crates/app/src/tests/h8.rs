//! Proposal 0015's closing polish (H8) in the desktop: New part for pseudo
//! projects too, a project's or a part's orchestrator terminal from its
//! card (a subagent part says it has none), the projects' stored colours,
//! the base_sync auto-delegation kind while the hierarchy is on, and a
//! card's actions that never move its rows under the pointer.

use super::h3::{cards, tree};
use super::*;
use crate::theme::{PROJECT_PALETTE_DARK, PROJECT_PALETTE_LIGHT, Theme, ThemeKind};

fn select_header(h: &mut Harness<'static, App>, key: &str) {
    h.state_mut().state.selected = Some(key.into());
    h.state_mut().state.focus_request = Some(crate::app::Focus::Sidebar);
    h.run_steps(3);
}

#[test]
fn a_pseudo_project_offers_new_part_too() {
    let (mut h, _) = cards(true, Some(tree()), false);
    select_header(&mut h, "orch:bugs");
    h.get_by_label("New part").click();
    h.run_steps(3);
    assert_eq!(h.state().state.new_orch.as_ref().unwrap().parent.as_deref(), Some("bugs"));
    h.get_by_label("New part of bugs");
    h.state_mut().state.new_orch = None;
    // ⇧N with the pseudo project's header selected: a part of it as well.
    h.key_press_modifiers(egui::Modifiers::CTRL, egui::Key::K);
    h.run_steps(2);
    select_header(&mut h, "orch:bugs");
    h.key_press_modifiers(egui::Modifiers::SHIFT, egui::Key::N);
    h.run_steps(3);
    assert_eq!(h.state().state.new_orch.as_ref().unwrap().parent.as_deref(), Some("bugs"));
}

#[test]
fn talk_opens_the_projects_orchestrator_terminal() {
    let (mut h, _) = cards(true, Some(tree()), false);
    select_header(&mut h, "orch:billing");
    h.get_by_label("Talk").click();
    h.run_steps(3);
    let s = &h.state().state;
    assert_eq!(s.selected.as_deref(), Some("orch:billing"));
    assert_eq!(s.focus, crate::app::Focus::Agent, "its terminal has the keyboard");
    assert!(s.panes.contains_key("so-billing"), "attached to billing's session");
    assert!(h.query_by_label_contains("arrives once").is_none(), "no placeholder");
    assert!(h.query_by_label_contains("shows here once").is_none(), "no placeholder");
    // The header names it and its facts.
    h.get_by_label_contains("project · project · base billing-rework");
}

#[test]
fn a_session_that_starts_later_shows_up_and_one_that_is_not_running_says_so() {
    let (mut h, _) = cards(true, Some(tree()), false);
    select_header(&mut h, "orch:bugs");
    h.get_by_label("Its session is not running");
    let agents = h.state().state.store.agent_count();
    // The engine starts bugs' session: agent.spawned under __orch__:bugs.
    let Msg::Event(ev) = event(
        "agent.spawned",
        json!({"worktree_path": "__orch__:bugs", "agent_id": "", "session_id": "so-bugs", "label": "bugs",
               "session_name": "", "kind": "orchestrator"}),
    ) else {
        unreachable!()
    };
    assert!(h.state_mut().state.store.apply(&ev));
    h.run_steps(3);
    assert!(h.query_by_label("Its session is not running").is_none());
    assert!(h.state().state.panes.contains_key("so-bugs"));
    // The worktrees' and main's agents are not touched.
    assert_eq!(h.state().state.store.agent_count(), agents);
}

#[test]
fn a_part_run_as_a_subagent_says_it_has_no_terminal() {
    let mut list = tree();
    list["root"]["children"][0]["children"][0]["mode"] = json!("subagent");
    let (mut h, _) = cards(true, Some(list), false);
    select_header(&mut h, "orch:billing.api");
    h.get_by_label("This part runs as a subagent: it has no session of its own.");
    h.get_by_label("Open billing's terminal").click();
    h.run_steps(3);
    assert_eq!(h.state().state.selected.as_deref(), Some("orch:billing"));
    assert!(h.state().state.panes.contains_key("so-billing"));
}

#[test]
fn projects_take_their_stored_colours_light_and_dark() {
    let list: lazyagent_proto::types::OrchestratorList = serde_json::from_value(tree()).unwrap();
    let mut t = Theme::of(ThemeKind::Dark);
    t.projects = crate::sidebar_cards::project_colors(&list);
    assert_eq!(t.project_color("billing"), PROJECT_PALETTE_DARK[0]);
    assert_eq!(t.project_color("bugs"), PROJECT_PALETTE_DARK[1]);
    let light = t.with_kind(ThemeKind::Light);
    assert_eq!(light.project_color("bugs"), PROJECT_PALETTE_LIGHT[1]);
    // No stored colour: the id's hue, as before.
    assert_eq!(t.project_color("atlas"), Theme::of(ThemeKind::Dark).project_color("atlas"));
    // The palettes have distinct entries, and stay readable on their
    // background (contrast against bg at least 3:1, as text in a band).
    for (palette, bg) in [(PROJECT_PALETTE_DARK, Theme::DARK.bg), (PROJECT_PALETTE_LIGHT, Theme::LIGHT.bg)] {
        for (i, a) in palette.iter().enumerate() {
            assert!(palette[i + 1..].iter().all(|b| b != a), "{i} is unique");
            assert!(contrast(*a, bg) >= 3.0, "{a:?} on {bg:?}: {}", contrast(*a, bg));
        }
    }
}

fn contrast(a: egui::Color32, b: egui::Color32) -> f32 {
    let lum = |c: egui::Color32| {
        let ch = |v: u8| {
            let v = v as f32 / 255.0;
            if v <= 0.03928 { v / 12.92 } else { ((v + 0.055) / 1.055).powf(2.4) }
        };
        0.2126 * ch(c.r()) + 0.7152 * ch(c.g()) + 0.0722 * ch(c.b())
    };
    let (x, y) = (lum(a), lum(b));
    (x.max(y) + 0.05) / (x.min(y) + 0.05)
}

#[test]
fn base_sync_is_offered_only_with_the_hierarchy_on() {
    for on in [false, true] {
        let (app, _tx) = engine_home(&["status", "actionables", "gestures", "first_responder", "actions"]);
        let mut h = harness(app);
        let calls = fake_engine(&h, |m, _| match m {
            "inbox_config_get" => Some(json!({"repo": "repo", "auto_delegate": [], "auto_delegate_target": "owner"})),
            _ => None,
        });
        if on {
            h.state_mut().state.set_hierarchy(serde_json::from_value(tree()).unwrap());
        }
        h.run_steps(2);
        h.get_by_label("Auto-delegation ▾").click();
        h.run_steps(3);
        let label = crate::home_view::BASE_SYNC.1;
        assert_eq!(h.query_by_label(label).is_some(), on, "hierarchy {on}");
        if on {
            h.get_by_label(label).click();
            h.run_steps(2);
            assert_eq!(
                calls_of(&calls, "inbox_config_set"),
                [json!({"repo": "repo", "auto_delegate": ["base_sync"], "auto_delegate_target": "owner"})]
            );
        }
    }
}

#[test]
fn hovering_a_card_shows_its_actions_without_moving_its_rows() {
    let (mut h, _) = cards(true, Some(tree()), false);
    // Away from the cards first: no actions anywhere.
    h.hover_at(egui::pos2(700.0, 700.0));
    h.run_steps(3);
    assert!(h.query_by_label("Talk").is_none());
    // The sidebar's line of each (the leftmost: the centre may name one too).
    let at = |h: &Harness<'static, App>, r: &str| {
        h.get_all_by_label(r).map(|n| n.rect()).min_by(|a, b| a.min.x.total_cmp(&b.min.x)).unwrap()
    };
    let rows = ["repo-billing-rework", "repo-billing-docs", "repo-api-invoices"];
    let before: Vec<egui::Rect> = rows.iter().map(|r| at(&h, r)).collect();
    // The pointer enters billing's card on a row, as a drag would start.
    h.hover_at(before[1].center());
    h.run_steps(3);
    h.get_by_label("Talk");
    h.get_by_label("New part");
    let after: Vec<egui::Rect> = rows.iter().map(|r| at(&h, r)).collect();
    assert_eq!(before, after, "the rows stay where they were");
    // A drag that starts there drags that row.
    let from = after[1].center();
    h.drag_at(from);
    h.run_steps(1);
    h.hover_at(from + egui::vec2(0.0, 40.0));
    h.run_steps(1);
    let payload = egui::DragAndDrop::payload::<crate::move_dialog::DragItem>(&h.ctx);
    assert_eq!(payload.as_deref(), Some(&crate::move_dialog::DragItem::Worktree("/r/repo-billing-docs".into())));
}
