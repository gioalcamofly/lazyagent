//! The card sidebar (proposal 0015, H3): one card per orchestrator, parts
//! inside their project's card, icons that name themselves, counts, fold,
//! keys, and the create-orchestrator dialog. Screenshots, dark and light,
//! are checked against docs/design/desktop-screenshots/h3-*.png
//! (`LAZYAGENT_UPDATE_SCREENSHOTS=1 cargo test h3` writes them).

use super::how::{PIXEL_TOLERANCE, STALE_PIXELS, UPDATE, changed_pixels, crop, png, render};
use super::*;
use crate::sidebar_cards::{self, Badge};
use crate::store::ORCHESTRATOR_KEY;
use egui_kittest::kittest::NodeT;

fn counts(worktrees: u32, running: u32, you: u32) -> serde_json::Value {
    json!({"worktrees": worktrees, "running_agents": running, "open_briefs": 0,
           "balls": {"you": you, "stalled": 0, "agent": running, "others": 0},
           "ball": if you > 0 { json!("you") } else { json!(null) }})
}

pub(super) fn node(
    id: &str,
    level: &str,
    parent: Option<&str>,
    title: &str,
    kind: &str,
    children: Vec<serde_json::Value>,
) -> serde_json::Value {
    let path: Vec<&str> = match parent {
        None => vec![],
        Some("main") => vec![id],
        Some(p) => vec![p, id.rsplit('.').next().unwrap()],
    };
    json!({"id": id, "level": level, "parent": parent, "title": title, "kind": kind,
           "epic": if kind == "project" { json!("EPIC-12") } else { json!(null) },
           "base_branch": if kind == "project" { json!("billing-rework") } else { json!(null) },
           "folder": null, "model": null, "created_by": "user", "created_at": 1.0, "state": "active",
           "ref": format!("orch:{id}"), "path": path, "counts": counts(1, 0, 0), "total": counts(3, 1, 1),
           "children": children})
}

/// main; billing (a real project with its integration worktree, a
/// worktree waiting for the user, and the part billing.api with a done
/// and a red worktree); bugs (pseudo, one running fix).
pub(super) fn tree() -> serde_json::Value {
    let part = node("billing.api", "part", Some("billing"), "billing.api", "pseudo", vec![]);
    let mut billing = node("billing", "project", Some("main"), "billing", "project", vec![part]);
    let mut bugs = node("bugs", "project", Some("main"), "bugs", "pseudo", vec![]);
    // Their stored colours (H8), and billing's running session: its terminal.
    (billing["color"], bugs["color"]) = (json!(0), json!(1));
    billing["agents"] = json!([{"agent_id": "", "label": "billing", "session_name": "", "status": "waiting",
                                "confidence": "high", "detail": "", "session_id": "so-billing",
                                "kind": "orchestrator"}]);
    json!({"enabled": true, "limits": {"max_projects": 6, "max_parts_per_project": 2},
           "root": node("main", "main", None, "Main", "pseudo", vec![billing, bugs])})
}

fn owner(id: &str) -> serde_json::Value {
    let level = if id == "main" {
        "main"
    } else if id.contains('.') {
        "part"
    } else {
        "project"
    };
    let path: Vec<&str> = if id == "main" { vec![] } else { id.split('.').collect() };
    json!({"id": id, "level": level, "title": id, "path": path})
}

pub(super) fn worktrees() -> Vec<serde_json::Value> {
    let mut docs = worktree("/r/repo-billing-docs", "billing-docs", vec![agent("a5", "", "waiting_for_user", "s5")]);
    docs["git_status"] = json!({"dirty_count": 0, "ahead": 0, "behind": 0});
    vec![
        worktree("/r/repo", "main", vec![]),
        worktree("/r/repo-login-ttl", "login-ttl", vec![]),
        worktree("/r/repo-billing-rework", "billing-rework", vec![agent("w1", "worker", "running", "s1")]),
        docs,
        worktree("/r/repo-api-invoices", "api-invoices", vec![agent("a2", "", "completed", "s2")]),
        worktree("/r/repo-api-refunds", "api-refunds", vec![]),
        worktree("/r/repo-fix-csv", "fix-csv", vec![agent("a7", "", "running", "s7")]),
    ]
}

pub(super) fn rows(tx: &mpsc::Sender<Msg>) {
    let send = |name: &str, own: &str, f: &dyn Fn(&mut serde_json::Value)| {
        let mut r = status_row(name, "in_flight", None, "agent", "working", 60.0);
        r["owner"] = owner(own);
        f(&mut r);
        tx.send(event("status.updated", json!({"row": r}))).unwrap();
    };
    send("login-ttl", "main", &|_| {});
    send("billing-rework", "billing", &|_| {});
    send("billing-docs", "billing", &|r| {
        (r["zone"], r["level"], r["ball"]) = (json!("inbox"), json!("round"), json!("you"));
    });
    send("api-invoices", "billing.api", &|r| {
        r["pr"] = json!({"number": 41, "state": "MERGED", "review": "APPROVED", "draft": false, "ci": "green",
                         "mergeable": "UNKNOWN"});
    });
    send("api-refunds", "billing.api", &|r| {
        r["pr"] = json!({"number": 43, "state": "OPEN", "review": "", "draft": false, "ci": "red",
                         "mergeable": "MERGEABLE"});
    });
    // bugs' last change is older: billing's card comes first.
    send("fix-csv", "bugs", &|r| r["changed_at"] = json!(crate::app::unix_now() - 3600.0));
}

fn caps(create: bool) -> Vec<&'static str> {
    let mut c = vec!["status", "actionables", "hierarchy"];
    if create {
        c.push(crate::orch_dialog::METHOD);
    }
    c
}

pub(super) fn cards(create: bool, list: Option<serde_json::Value>, gpu: bool) -> (Harness<'static, App>, Calls) {
    let (mut app, tx) = app(worktrees());
    app.state.capabilities = Some(caps(create).iter().map(|c| c.to_string()).collect());
    app.state.inbox_loaded = 3;
    let answer = list.clone().unwrap_or_else(|| json!({"enabled": false, "root": null}));
    if let Some(l) = list {
        app.state.set_hierarchy(serde_json::from_value(l).unwrap());
    }
    let builder = Harness::builder().with_size([1100.0, 760.0]);
    let builder = if gpu { builder.wgpu() } else { builder };
    let mut h = builder.build_ui_state(|ui, app: &mut App| app.draw(ui), app);
    let calls = fake_engine(&h, move |m, _| (m == "orchestrator_list").then(|| answer.clone()));
    rows(&tx);
    h.run_steps(4);
    (h, calls)
}

#[test]
fn off_or_main_only_keeps_the_single_list() {
    // Off: the list as it was, and no way to a project.
    let (h, _) = cards(true, None, false);
    h.get_by_label("◆ Orchestrator");
    assert!(h.query_by_label("Orchestrators").is_none());
    assert!(h.query_by_label("+ New project…").is_none());
    assert!(!h.state().state.cards_on());
    let off = json!({"enabled": false, "root": null});
    let (h, _) = cards(true, Some(off), false);
    assert!(h.query_by_label("Orchestrators").is_none());
    // On, main only: still the list, with the first project's link.
    let mut only_main = tree();
    only_main["root"]["children"] = json!([]);
    let (h, _) = cards(true, Some(only_main), false);
    h.get_by_label("◆ Orchestrator");
    h.get_by_label("+ New project…");
    assert!(h.query_by_label("Orchestrators").is_none());
}

#[test]
fn a_card_per_orchestrator_with_parts_inside_and_named_icons() {
    let (h, _) = cards(true, Some(tree()), false);
    let s = &h.state().state;
    assert!(s.cards_on());
    h.get_by_label("Orchestrators");
    let cards = sidebar_cards::build(s);
    let ids: Vec<&str> = cards.iter().map(|c| c.id.as_str()).collect();
    assert_eq!(ids[0], "main", "main first");
    assert_eq!(ids.len(), 3);
    let billing = cards.iter().find(|c| c.id == "billing").unwrap();
    // The integration worktree first, the project's own, then the part's.
    let own: Vec<&str> = billing.worktrees.iter().map(|w| w.path.as_str()).collect();
    assert_eq!(own, ["/r/repo-billing-rework", "/r/repo-billing-docs"]);
    assert!(billing.worktrees[0].integration);
    let part = &billing.parts[0];
    assert_eq!(part.id, "billing.api");
    let badges: Vec<Badge> = part.worktrees.iter().map(|w| w.badge).collect();
    assert_eq!(badges, [Badge::Done, Badge::Red]);
    // The whole subtree's counts on the card.
    assert_eq!((billing.counts.needs_you, billing.counts.red, billing.counts.running), (1, 1, 1));
    let main = &cards[0];
    let main_own: Vec<&str> = main.worktrees.iter().map(|w| w.path.as_str()).collect();
    assert_eq!(main_own, ["/r/repo", "/r/repo-login-ttl"], "no owner row: main's");
    // Every state as an icon with its name.
    for name in [
        "main orchestrator",
        "integration worktree",
        "part",
        "done",
        "red CI or conflict",
        "waiting for you",
        "1 waiting for you",
        "1 red CI or conflict",
    ] {
        assert!(h.query_all_by_label(name).count() >= 1, "{name}");
    }
    assert!(h.query_all_by_label("project").count() >= 2);
    assert!(h.query_all_by_label("1 running").count() >= 2, "billing and bugs");
    h.get_by_label("2 projects · 7 worktrees");
    h.get_by_label("epic · base billing-rework");
    h.get_by_label("pseudo · PR → default");
    // Its project colour is the H5a one.
    let t = crate::theme::Theme::DARK;
    assert_ne!(t.project_color("billing"), t.project_color("bugs"));
}

#[test]
fn tab_and_arrows_walk_the_cards_and_fold() {
    let (mut h, _) = cards(true, Some(tree()), false);
    let sel = |h: &Harness<'static, App>| h.state().state.selected.clone().unwrap();
    let press = |h: &mut Harness<'static, App>, mods: egui::Modifiers, key: egui::Key| {
        h.key_press_modifiers(mods, key);
        h.run_steps(2);
    };
    press(&mut h, egui::Modifiers::CTRL, egui::Key::K);
    h.state_mut().state.selected = Some(ORCHESTRATOR_KEY.into());
    let order = sidebar_cards::nav_rows(&sidebar_cards::build(&h.state().state));
    assert_eq!(order[0], ORCHESTRATOR_KEY);
    // ↓ / j row by row through every card; ↑ / k back.
    for (i, key) in [egui::Key::ArrowDown, egui::Key::J, egui::Key::ArrowDown, egui::Key::ArrowDown].iter().enumerate()
    {
        press(&mut h, egui::Modifiers::NONE, *key);
        assert_eq!(sel(&h), order[i + 1], "step {}", i + 1);
    }
    assert_eq!(sel(&h), "/r/repo-billing-rework", "into billing's card, past its header");
    press(&mut h, egui::Modifiers::NONE, egui::Key::ArrowUp);
    assert_eq!(sel(&h), "orch:billing");
    // Tab: the next card's header; ⇧Tab back; wraps.
    press(&mut h, egui::Modifiers::NONE, egui::Key::Tab);
    assert_eq!(sel(&h), "orch:bugs");
    press(&mut h, egui::Modifiers::NONE, egui::Key::Tab);
    assert_eq!(sel(&h), ORCHESTRATOR_KEY, "wraps to main");
    press(&mut h, egui::Modifiers::SHIFT, egui::Key::Tab);
    assert_eq!(sel(&h), "orch:bugs");
    assert_eq!(h.state().state.focus, crate::app::Focus::Sidebar, "Tab stays in the sidebar");
    // ← folds the card (kept per repo) and selects its header; ↓ skips it.
    press(&mut h, egui::Modifiers::SHIFT, egui::Key::Tab);
    press(&mut h, egui::Modifiers::NONE, egui::Key::ArrowDown);
    assert_eq!(sel(&h), "/r/repo-billing-rework");
    press(&mut h, egui::Modifiers::NONE, egui::Key::ArrowLeft);
    assert_eq!(sel(&h), "orch:billing");
    assert!(h.state().state.saved.sidebar_folded.contains("billing"));
    assert!(h.query_by_label("repo-billing-docs").is_none(), "folded: header and counts only");
    h.get_by_label("1 waiting for you");
    press(&mut h, egui::Modifiers::NONE, egui::Key::ArrowDown);
    assert_eq!(sel(&h), "orch:bugs");
    // → unfolds.
    press(&mut h, egui::Modifiers::NONE, egui::Key::ArrowUp);
    press(&mut h, egui::Modifiers::NONE, egui::Key::ArrowRight);
    assert!(!h.state().state.saved.sidebar_folded.contains("billing"));
    h.get_by_label("repo-billing-docs");
    // Enter on a project opens its orchestrator's terminal under its page's
    // header (H8); on a worktree, the worktree's.
    press(&mut h, egui::Modifiers::NONE, egui::Key::Enter);
    assert_eq!(h.state().state.focus, crate::app::Focus::Agent, "billing's terminal has the keyboard");
    assert!(h.state().state.panes.contains_key("so-billing"));
    press(&mut h, egui::Modifiers::CTRL, egui::Key::K);
    press(&mut h, egui::Modifiers::NONE, egui::Key::ArrowDown);
    assert_eq!(sel(&h), "/r/repo-billing-rework");
    press(&mut h, egui::Modifiers::NONE, egui::Key::Enter);
    assert_eq!(h.state().state.view, crate::app::View::Worktrees);
    assert_ne!(h.state().state.focus, crate::app::Focus::Sidebar, "the terminal has it");
}

#[test]
fn a_click_on_the_fold_button_folds_and_hover_shows_actions() {
    let (mut h, _) = cards(true, Some(tree()), false);
    h.get_by_label("fold bugs").click();
    h.run_steps(3);
    assert!(h.state().state.saved.sidebar_folded.contains("bugs"));
    h.get_by_label("unfold bugs").click();
    h.run_steps(3);
    assert!(!h.state().state.saved.sidebar_folded.contains("bugs"));
    // A project's header selects it: its actions show.
    h.get_by_label("billing").click();
    h.run_steps(3);
    assert_eq!(h.state().state.selected.as_deref(), Some("orch:billing"));
    h.get_by_label("New part");
    h.get_by_label("Talk");
}

#[test]
fn the_create_dialog_is_not_available_without_the_method() {
    let (mut h, calls) = cards(false, Some(tree()), false);
    // Outside a terminal (the selected worktree's has the keyboard).
    h.key_press_modifiers(egui::Modifiers::CTRL, egui::Key::K);
    h.run_steps(2);
    h.key_press_modifiers(egui::Modifiers::SHIFT, egui::Key::N);
    h.run_steps(3);
    assert!(h.state().state.new_orch.is_some());
    h.get_by_label("New project orchestrator");
    h.get_by_label_contains("Not available: this engine cannot create orchestrators yet");
    assert!(h.get_all_by_label("Create").next().unwrap().accesskit_node().is_disabled(), "nothing to send");
    h.key_press(egui::Key::Enter);
    h.run_steps(2);
    assert!(calls_of(&calls, crate::orch_dialog::METHOD).is_empty());
    h.get_by_label("Cancel").click();
    h.run_steps(2);
    assert!(h.state().state.new_orch.is_none());
}

#[test]
fn the_create_dialog_sends_orchestrator_create() {
    let (mut h, calls) = cards(true, Some(tree()), false);
    h.get_by_label("+ New project…").click();
    h.run_steps(3);
    h.get_by_label("2 of 6 projects used");
    assert!(h.get_all_by_label("Create").next().unwrap().accesskit_node().is_disabled(), "a title first");
    {
        let d = h.state_mut().state.new_orch.as_mut().unwrap();
        d.title = "billing rework".into();
        d.base = "billing-rework".into();
        d.small_changes = "pr";
    }
    h.run_steps(2);
    h.get_by_label("Create").click();
    h.run_steps(4);
    let sent = calls_of(&calls, crate::orch_dialog::METHOD);
    assert_eq!(sent.len(), 1, "{sent:?}");
    assert_eq!(sent[0]["level"], "project");
    assert_eq!(sent[0]["kind"], "project");
    assert_eq!(sent[0]["title"], "billing rework");
    assert_eq!(sent[0]["base_branch"], "billing-rework");
    assert_eq!(sent[0]["small_changes"], "pr");
    assert_eq!(sent[0]["integration_worktree"], true);
    assert!(h.state().state.new_orch.is_none(), "closed on success");
    assert!(!calls_of(&calls, "orchestrator_list").is_empty(), "the tree again");
    // ⇧N with a real project selected: a part of it.
    h.state_mut().state.selected = Some("orch:billing".into());
    h.key_press_modifiers(egui::Modifiers::SHIFT, egui::Key::N);
    h.run_steps(3);
    assert_eq!(h.state().state.new_orch.as_ref().unwrap().parent.as_deref(), Some("billing"));
    h.get_by_label("New part of billing");
    h.get_by_label("Scope");
}

#[test]
fn a_refused_create_stays_in_the_dialog_as_an_error() {
    let (mut h, _) = cards(true, Some(tree()), false);
    // An engine that refuses parts (a later phase) and reports what it ignores.
    *h.state().state.conn.fake.lock().unwrap() = Some(Box::new(|method, params| match method {
        "orchestrator_create" if params["level"] == "part" => {
            Some(Err(lazyagent_proto::ClientError::Rpc(lazyagent_proto::RpcError {
                code: "invalid_params".into(),
                message: "Part orchestrators come in a later phase: create a project".into(),
                data: None,
            })))
        }
        "orchestrator_create" => Some(Ok(json!({"ignored": ["limits"]}))),
        _ => Some(Ok(json!({}))),
    }));
    h.state_mut().state.open_new_orch(Some("billing".into()));
    h.state_mut().state.new_orch.as_mut().unwrap().title = "API".into();
    h.run_steps(2);
    h.get_by_label("Create").click();
    h.run_steps(4);
    let d = h.state().state.new_orch.clone().expect("still open");
    assert!(!d.busy, "Create again is possible");
    h.get_by_label_contains("Could not create it: ");
    h.get_by_label_contains("later phase");
    // A project goes through; the toast names what is not applied yet.
    h.state_mut().state.new_orch = None;
    h.state_mut().state.open_new_orch(None);
    let d = h.state_mut().state.new_orch.as_mut().unwrap();
    (d.title, d.base) = ("payments".into(), "payments".into());
    h.run_steps(2);
    h.get_by_label("Create").click();
    h.run_steps(4);
    assert!(h.state().state.new_orch.is_none());
    assert!(h.state().state.toasts.iter().any(|t| t.text == "Orchestrator created; not applied yet: limits"));
}

// --- Screenshots ---------------------------------------------------------------

pub(super) fn shots_dir() -> std::path::PathBuf {
    std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../docs/design/desktop-screenshots")
}

fn check(name: &str, img: &image::RgbaImage, stale: &mut Vec<String>) {
    let path = shots_dir().join(format!("h3-{name}.png"));
    let bytes = png(img);
    if std::env::var(UPDATE).as_deref() == Ok("1") {
        std::fs::write(&path, &bytes).unwrap();
        println!("wrote {} ({} KB)", path.display(), bytes.len() / 1024);
        return;
    }
    let committed = image::open(&path).map(|i| i.to_rgba8());
    let changed = committed.as_ref().map(|c| changed_pixels(c, img)).unwrap_or(usize::MAX);
    if changed > STALE_PIXELS {
        let fresh = std::env::temp_dir().join(format!("lazyagent-h3-{name}.png"));
        std::fs::write(&fresh, &bytes).unwrap();
        stale.push(format!("{name}: {changed} pixels changed (tolerance {PIXEL_TOLERANCE}; new: {})", fresh.display()));
    }
}

/// The sidebar, from its title to the "+ New project…" link.
fn sidebar_rect(h: &Harness<'static, App>) -> egui::Rect {
    let top = h.get_by_label("Orchestrators").rect().min.y - 8.0;
    let bottom = h.get_by_label("+ New project…").rect().max.y + 8.0;
    egui::Rect::from_min_max(egui::pos2(0.0, top), egui::pos2(300.0, bottom))
}

#[test]
fn h3_screenshots_per_card_state_dark_and_light() {
    let mut stale = vec![];
    let (mut h, _) = cards(true, Some(tree()), true);
    let ctx = h.ctx.clone();
    for theme in ["dark", "light"] {
        if theme == "light" {
            h.state_mut().state.toggle_theme(&ctx);
        }
        // Unfolded, the keyboard in billing's card: its actions show.
        h.state_mut().state.saved.sidebar_folded.clear();
        h.state_mut().state.selected = Some("/r/repo-billing-docs".into());
        h.state_mut().state.focus_request = Some(crate::app::Focus::Sidebar);
        let Some(img) = render(&mut h) else { return };
        check(&format!("cards-{theme}"), &crop(&img, sidebar_rect(&h)), &mut stale);
        // billing and main folded: headers with their counts.
        h.state_mut().state.saved.sidebar_folded.extend(["billing".to_string(), "main".to_string()]);
        h.state_mut().state.selected = Some("orch:bugs".into());
        let img = render(&mut h).unwrap();
        check(&format!("folded-{theme}"), &crop(&img, sidebar_rect(&h)), &mut stale);
        // The create dialog.
        h.state_mut().state.open_new_orch(None);
        let img = render(&mut h).unwrap();
        let title = h.get_by_label("New project orchestrator").rect();
        let cancel = h.get_by_label("Cancel").rect();
        let rect = egui::Rect::from_min_max(
            egui::pos2(title.min.x - 20.0, title.min.y - 20.0),
            egui::pos2(title.min.x + 560.0, cancel.max.y + 20.0),
        );
        check(&format!("dialog-{theme}"), &crop(&img, rect), &mut stale);
        h.state_mut().state.new_orch = None;
        h.run_steps(2);
    }
    assert!(
        stale.is_empty(),
        "H3's screenshots are stale: run `{UPDATE}=1 cargo test h3` and commit docs/design/desktop-screenshots/\n{}",
        stale.join("\n")
    );
}
