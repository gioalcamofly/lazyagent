//! "Retire…" (proposal 0015): the card's and the part row's menu, the
//! dialog with the engine's dry run and the choice of who gets the items,
//! a refusal, and what goes afterwards (the card, the page, Home's chip,
//! also when another client retired it). Screenshots, dark and light, in
//! docs/design/desktop-screenshots/retire-*.png
//! (`LAZYAGENT_UPDATE_SCREENSHOTS=1 cargo test retire` writes them).

use super::h3::{rows, shots_dir, tree, worktrees};
use super::how::{PIXEL_TOLERANCE, STALE_PIXELS, UPDATE, changed_pixels, crop, png, render};
use super::*;
use crate::retire_dialog::METHOD;
use egui_kittest::kittest::NodeT;

fn plan(p: &serde_json::Value) -> serde_json::Value {
    let part = p["id"] == "billing.api";
    let to = p["items_to"].as_str().unwrap().trim_start_matches("orch:");
    json!({
        "id": p["id"], "level": if part { "part" } else { "project" }, "title": p["id"], "outcome": "retired",
        "dry_run": p["dry_run"], "items_to": to,
        "retired": if part { json!(["billing.api"]) } else { json!(["billing.api", "billing"]) },
        "items": [
            {"key": "repo:billing-docs", "from": "billing", "base_mismatch":
                {"pr": 40, "base": "billing-rework", "want": "main", "url": null}},
            {"key": "repo:api-refunds", "from": "billing.api", "base_mismatch": null}],
        "closed_items": 1,
        "rerouted": [{"id": "d1", "key": "repo:billing-docs", "from": "billing", "to": null}],
        "open_briefs": ["d1"], "holds_ended": [{"key": "repo:api-refunds", "holder": "billing"}],
        "passes": [],
        "sessions": [{"id": "billing.api", "running": false, "restorable": 1, "subagent": false},
                     {"id": "billing", "running": true, "restorable": 0, "subagent": false}],
        "workers": [{"key": "repo:billing-docs", "worktree_path": "/r/repo-billing-docs", "agent_id": "a5"}],
        "folder": "/srv/projects/billing", "worker_path": null, "decision_id": null})
}

/// The tree once billing is retired.
fn without_billing() -> serde_json::Value {
    let mut t = tree();
    t["root"]["children"].as_array_mut().unwrap().remove(0);
    t
}

fn harness(offered: bool, gpu: bool) -> (Harness<'static, App>, Calls, mpsc::Sender<Msg>) {
    let (mut app, tx) = app(worktrees());
    let mut caps = vec!["status", "actionables", "hierarchy", "decisions"];
    if offered {
        caps.push(METHOD);
    }
    app.state.capabilities = Some(caps.iter().map(|c| c.to_string()).collect());
    app.state.inbox_loaded = 3;
    app.state.set_hierarchy(serde_json::from_value(tree()).unwrap());
    let builder = Harness::builder().with_size([1100.0, 760.0]);
    let builder = if gpu { builder.wgpu() } else { builder };
    let mut h = builder.build_ui_state(|ui, app: &mut App| app.draw(ui), app);
    let done = std::sync::atomic::AtomicBool::new(false);
    let calls = fake_engine(&h, move |m, p| match m {
        "orchestrator_list" => {
            Some(if done.load(std::sync::atomic::Ordering::Relaxed) { without_billing() } else { tree() })
        }
        "orchestrator_retire" => {
            if p["dry_run"] == false {
                done.store(true, std::sync::atomic::Ordering::Relaxed);
            }
            Some(plan(p))
        }
        _ => None,
    });
    rows(&tx);
    h.run_steps(4);
    (h, calls, tx)
}

fn ids(h: &Harness<'static, App>) -> Vec<String> {
    let mut v: Vec<String> = crate::sidebar_cards::build(&h.state().state).into_iter().map(|c| c.id).collect();
    v.sort();
    v
}

#[test]
fn the_card_menu_opens_the_dialog_with_the_dry_run() {
    let (mut h, calls, _) = harness(true, false);
    h.get_by_label("epic · base billing-rework").click_secondary();
    h.run_steps(3);
    h.get_by_label("Retire…").click();
    h.run_steps(4);
    assert_eq!(calls_of(&calls, METHOD), [json!({"id": "billing", "items_to": "orch:main", "dry_run": true})]);
    h.get_by_label("Retire billing?");
    h.get_by_label("2 open items go to Main: billing-docs, api-refunds");
    h.get_by_label("1 part with it: billing.api");
    h.get_by_label("Its session stops; its notes are kept.");
    h.get_by_label("1 open question routed to it: yours to answer.");
    h.get_by_label("Ends the hold it has: api-refunds");
    h.get_by_label("⚠ 1 open PR on another base than Main's; not retargeted.");
    h.get_by_label("1 agent on its items: not stopped.");
    h.get_by_label("Its folder, branches, worktrees and workers stay. Its id is not used again.");
    // Not itself, nor its part.
    let d = h.state().state.retire_dialog.clone().unwrap();
    let to: Vec<&str> = d.targets.iter().map(|(id, _)| id.as_str()).collect();
    assert_eq!(to, ["main", "bugs"]);
    h.get_by_label("Cancel").click();
    h.run_steps(3);
    assert!(h.state().state.retire_dialog.is_none());
    assert_eq!(calls_of(&calls, METHOD).len(), 1, "nothing retired");
}

#[test]
fn another_place_for_the_items_asks_again_and_retire_sends_it() {
    let (mut h, calls, _) = harness(true, false);
    h.state_mut().state.selected = Some("orch:billing".into());
    h.state_mut().state.home.only = Some("billing".into());
    h.state_mut().state.open_retire("billing");
    h.run_steps(3);
    h.get_by_label("its open items go to").click();
    h.run_steps(3);
    h.get_all_by_label("bugs").last().unwrap().click();
    h.run_steps(4);
    assert_eq!(calls_of(&calls, METHOD).last().unwrap()["items_to"], "orch:bugs");
    h.get_by_label("2 open items go to bugs: billing-docs, api-refunds");
    h.get_by_label("Retire").click();
    h.run_steps(5);
    assert_eq!(
        calls_of(&calls, METHOD).last().unwrap(),
        &json!({"id": "billing", "items_to": "orch:bugs", "dry_run": false})
    );
    let s = &h.state().state;
    assert!(s.retire_dialog.is_none());
    assert!(s.toasts.iter().any(|t| t.text == "Retired billing; 2 open items to bugs"));
    // Its card is gone, and its open page gave its place to main.
    assert_eq!(ids(&h), ["bugs", "main"]);
    assert_eq!(s.selected.as_deref(), Some(crate::store::ORCHESTRATOR_KEY));
    // Its worktrees show in main's card until their rows come.
    let main = &crate::sidebar_cards::build(s)[0];
    assert!(main.worktrees.iter().any(|w| w.path == "/r/repo-billing-docs"));
}

#[test]
fn a_part_goes_to_its_project_by_default() {
    let (mut h, calls, _) = harness(true, false);
    h.get_by_label("billing.api").click_secondary();
    h.run_steps(3);
    h.get_by_label("Retire…").click();
    h.run_steps(3);
    assert_eq!(calls_of(&calls, METHOD), [json!({"id": "billing.api", "items_to": "orch:billing", "dry_run": true})]);
    let d = h.state().state.retire_dialog.clone().unwrap();
    assert_eq!(d.targets.iter().map(|(id, _)| id.as_str()).collect::<Vec<_>>(), ["billing", "main", "bugs"]);
}

#[test]
fn a_refusal_stays_in_the_dialog() {
    let (mut h, _, _) = harness(true, false);
    *h.state().state.conn.fake.lock().unwrap() = Some(Box::new(|method, p| match method {
        "orchestrator_retire" if p["dry_run"] == true => Some(Ok(plan(p))),
        "orchestrator_retire" => Some(Err(lazyagent_proto::ClientError::Rpc(lazyagent_proto::RpcError {
            code: "VALIDATION_ERROR".into(),
            message: "items_to: orchestrator 'bugs' is retired".into(),
            data: None,
        }))),
        _ => Some(Ok(json!({}))),
    }));
    h.state_mut().state.open_retire("billing");
    h.run_steps(3);
    h.get_by_label("Retire").click();
    h.run_steps(4);
    h.get_by_label_contains("Could not retire it: ");
    assert!(!h.state().state.retire_dialog.as_ref().unwrap().busy);
    assert_eq!(ids(&h), ["billing", "bugs", "main"]);
}

#[test]
fn retire_waits_for_the_dry_run() {
    let (mut h, _, _) = harness(true, false);
    h.state_mut().state.open_retire("billing");
    h.run_steps(3);
    // Its answer has not come yet.
    h.state_mut().state.retire_dialog.as_mut().unwrap().plan = None;
    h.run_steps(2);
    h.get_by_label("Reading what it would do…");
    assert!(h.get_by_label("Retire").accesskit_node().is_disabled());
}

#[test]
fn an_engine_without_it_offers_no_retire_and_main_has_none() {
    let (mut h, calls, _) = harness(false, false);
    h.get_by_label("epic · base billing-rework").click_secondary();
    h.run_steps(3);
    h.get_by_label("New part…");
    assert!(h.query_by_label("Retire…").is_none());
    h.state_mut().state.open_retire("billing");
    assert!(h.state().state.retire_dialog.is_none());
    let (mut h, _, _) = harness(true, false);
    h.state_mut().state.open_retire("main");
    assert!(h.state().state.retire_dialog.is_none());
    assert!(calls_of(&calls, METHOD).is_empty());
}

#[test]
fn retired_by_another_client_its_page_and_dialog_close() {
    let (mut h, calls, tx) = harness(true, false);
    h.state_mut().state.selected = Some("orch:billing.api".into());
    h.state_mut().state.open_retire("billing");
    h.run_steps(3);
    // Someone retires it from the CLI: the engine's next tree has no billing.
    h.state().state.conn.request(
        METHOD,
        json!({"id": "billing", "items_to": "orch:main", "dry_run": false}),
        |_, _| {},
    );
    let before = calls_of(&calls, "status_list").len();
    tx.send(event(
        "hierarchy.changed",
        json!({"change": "retired", "id": "billing", "from": "main", "to": "main", "by": "user", "at": 1.0}),
    ))
    .unwrap();
    h.run_steps(5);
    let s = &h.state().state;
    assert_eq!(ids(&h), ["bugs", "main"]);
    assert_eq!(s.selected.as_deref(), Some(crate::store::ORCHESTRATOR_KEY));
    assert!(s.retire_dialog.is_none());
    assert!(calls_of(&calls, "status_list").len() > before, "Home's strip again");
}

#[test]
fn mains_proposal_is_a_line_on_home_that_opens_the_brief() {
    let (mut h, _, tx) = harness(true, false);
    let mut d = brief("d9", "x", true);
    d["key"] = json!("orch:billing");
    d["agent"] = json!("orchestrator");
    d["source"] = json!("retire");
    d["retire"] = json!({"id": "billing", "items_to": "main"});
    d["brief"]["question"] = json!("Retire the project \"billing\" (orch:billing)?");
    tx.send(event("decision.created", json!({"decision": d}))).unwrap();
    let mut item = brief_item("d9", "x", "deep", true);
    item["label"] = d["brief"]["question"].clone();
    for name in ["work_item", "worktree_path", "agent_id"] {
        item[name] = json!(null);
    }
    tx.send(event("actionable.created", json!({"item": item}))).unwrap();
    h.run_steps(4);
    let line = h.state().state.home.lines.values().find(|l| l.key == "loose:Decision:d9").cloned().expect("a line");
    assert_eq!(line.brief.as_ref().map(|b| b.id.as_str()), Some("d9"));
    h.state_mut().state.view = crate::app::View::Home;
    h.state_mut().state.open_decision("d9", &line.key);
    h.run_steps(3);
    h.get_by_label_contains("proposed by the orchestrator");
}

// --- Screenshots ---------------------------------------------------------------

fn check(name: &str, img: &image::RgbaImage, stale: &mut Vec<String>) {
    let path = shots_dir().join(format!("retire-{name}.png"));
    let bytes = png(img);
    if std::env::var(UPDATE).as_deref() == Ok("1") {
        std::fs::write(&path, &bytes).unwrap();
        println!("wrote {} ({} KB)", path.display(), bytes.len() / 1024);
        return;
    }
    let committed = image::open(&path).map(|i| i.to_rgba8());
    let changed = committed.as_ref().map(|c| changed_pixels(c, img)).unwrap_or(usize::MAX);
    if changed > STALE_PIXELS {
        let fresh = std::env::temp_dir().join(format!("lazyagent-retire-{name}.png"));
        std::fs::write(&fresh, &bytes).unwrap();
        stale.push(format!("{name}: {changed} pixels changed (tolerance {PIXEL_TOLERANCE}; new: {})", fresh.display()));
    }
}

#[test]
fn retire_screenshots_dark_and_light() {
    let mut stale = vec![];
    let (mut h, _, _) = harness(true, true);
    let ctx = h.ctx.clone();
    for theme in ["dark", "light"] {
        if theme == "light" {
            h.state_mut().state.toggle_theme(&ctx);
        }
        h.state_mut().state.retire_dialog = None;
        h.state_mut().state.open_retire("billing");
        h.run_steps(3);
        let Some(img) = render(&mut h) else { return };
        let title = h.get_by_label("Retire billing?").rect();
        let cancel = h.get_by_label("Cancel").rect();
        let rect = egui::Rect::from_min_max(
            egui::pos2(title.min.x - 20.0, title.min.y - 20.0),
            egui::pos2(title.min.x + 490.0, cancel.max.y + 20.0),
        );
        check(&format!("dialog-{theme}"), &crop(&img, rect), &mut stale);
    }
    assert!(
        stale.is_empty(),
        "the retire screenshots are stale: run `{UPDATE}=1 cargo test retire` and commit docs/design/desktop-screenshots/\n{}",
        stale.join("\n")
    );
}
