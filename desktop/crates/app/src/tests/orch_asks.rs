//! An orchestrator asks the user (proposal 0015): its own briefs and its
//! session's dialogs are lines on Home, under its project, and open its
//! terminal.

use super::h3::{tree, worktrees};
use super::*;
use crate::home::Zone;

fn harness() -> (Harness<'static, App>, Calls, mpsc::Sender<Msg>) {
    let (mut app, tx) = app(worktrees());
    let caps = ["status", "actionables", "hierarchy", "decisions", "decision_view"];
    app.state.capabilities = Some(caps.iter().map(|c| c.to_string()).collect());
    app.state.inbox_loaded = 3;
    app.state.set_hierarchy(serde_json::from_value(tree()).unwrap());
    let mut h = Harness::builder().with_size([1100.0, 1200.0]).build_ui_state(|ui, app: &mut App| app.draw(ui), app);
    let calls = fake_engine(&h, |m, _| (m == "orchestrator_list").then(tree));
    h.state_mut().state.view = crate::app::View::Home;
    h.run_steps(3);
    // billing's session runs (the tree's agents).
    h.state_mut().state.set_hierarchy(serde_json::from_value(tree()).unwrap());
    h.run_steps(1);
    (h, calls, tx)
}

fn owner(id: &str, title: &str) -> serde_json::Value {
    let (level, path) = match id.split('.').collect::<Vec<_>>()[..] {
        ["main"] => ("main", vec![]),
        [p] => ("project", vec![p]),
        ref all => ("part", all.to_vec()),
    };
    json!({"id": id, "level": level, "title": title, "path": path})
}

fn place(id: &str) -> String {
    if id == "main" { crate::store::ORCHESTRATOR_KEY.into() } else { format!("__orch__:{id}") }
}

/// `id`'s own brief `did`: the record and its item, as the engine sends them.
fn asks(tx: &mpsc::Sender<Msg>, did: &str, id: &str, title: &str, question: &str) {
    let mut d = brief(did, "x", true);
    (d["key"], d["worktree_path"], d["agent"]) = (json!(format!("orch:{id}")), json!(place(id)), json!(""));
    (d["source"], d["orch"], d["evidence_path"]) = (json!("orchestrator"), json!(id), json!("/r/repo"));
    d["brief"]["question"] = json!(question);
    tx.send(event("decision.created", json!({"decision": d}))).unwrap();
    let mut item = brief_item(did, "x", "deep", true);
    (item["work_item"], item["worktree_path"], item["agent_id"]) = (json!(null), json!(place(id)), json!(""));
    (item["label"], item["owner"]) = (json!(question), owner(id, title));
    tx.send(event("actionable.created", json!({"item": item}))).unwrap();
}

#[test]
fn each_brief_is_a_line_under_its_project() {
    let (mut h, _, tx) = harness();
    asks(&tx, "d1", "billing", "Billing", "Bill by seat or by usage?");
    asks(&tx, "d2", "billing", "Billing", "Ship before the freeze?");
    asks(&tx, "d3", "billing.api", "API", "Keep v1?");
    asks(&tx, "d4", "main", "main", "Which project first?");
    h.run_steps(4);
    let s = &h.state().state;
    let line = |id: &str| s.home.lines.get(&format!("loose:Decision:{id}")).unwrap_or_else(|| panic!("no line {id}"));
    assert_eq!((line("d1").name.as_str(), line("d1").state.as_str()), ("Billing", "Bill by seat or by usage?"));
    assert_eq!((line("d2").zone, line("d2").more), (Zone::Deep, 0));
    assert_eq!((line("d3").name.as_str(), line("d4").name.as_str()), ("API", "orchestrator"));
    // The filter chip, the group and the card's count go by the owner and
    // the session's key.
    let group = |id: &str| crate::home::group_of(line(id)).map(|g| g.id().to_string());
    assert_eq!((group("d1"), group("d3"), group("d4")), (Some("billing".into()), Some("billing".into()), None));
    assert_eq!(line("d1").place.as_deref(), Some("__orch__:billing"));
    assert_eq!(line("d1").brief.as_ref().map(|b| b.id.as_str()), Some("d1"));
}

#[test]
fn the_brief_opens_names_who_asks_and_is_answered() {
    let (mut h, calls, tx) = harness();
    asks(&tx, "d1", "billing", "Billing", "Bill by seat or by usage?");
    h.run_steps(4);
    let line = h.state().state.home.lines["loose:Decision:d1"].clone();
    assert!(h.state_mut().state.open_line_decision(&line));
    h.run_steps(3);
    h.get_by_label_contains("brief by orchestrator billing");
    // Its session runs: Explain and a new brief go to it.
    h.get_by_label("orchestrator billing");
    h.get_by_label_contains("Request a new brief");
    h.state_mut().state.answer_decision();
    h.run_steps(2);
    assert_eq!(calls_of(&calls, "decision_answer"), [json!({"id": "d1", "choice": "A", "comment": ""})]);
}

#[test]
fn its_terminal_opens_on_its_page() {
    let (mut h, _, tx) = harness();
    let mut item = brief_item("x", "x", "now", true);
    (item["id"], item["kind"], item["decision_id"]) =
        (json!("Question:__orch__:billing/"), json!("question"), json!(null));
    (item["work_item"], item["worktree_path"], item["agent_id"]) = (json!(null), json!("__orch__:billing"), json!(""));
    (item["label"], item["state"], item["owner"]) =
        (json!("Orchestrator billing"), json!("answer: Which env?"), owner("billing", "Billing"));
    tx.send(event("actionable.created", json!({"item": item}))).unwrap();
    h.run_steps(4);
    let line = h.state().state.home.lines["loose:__orch__:billing"].clone();
    assert_eq!((line.name.as_str(), line.state.as_str(), line.zone), ("Billing", "answer: Which env?", Zone::Now));
    h.state_mut().state.open_line(&line);
    h.run_steps(2);
    assert_eq!(h.state().state.selected.as_deref(), Some("orch:billing"));
}

#[test]
fn each_brief_flags_its_orchestrators_card() {
    let (mut h, _, tx) = harness();
    let flags = |h: &Harness<'static, App>, id: &str| {
        let cards = crate::sidebar_cards::build(&h.state().state);
        let card = cards.into_iter().find(|c| c.id == id).unwrap();
        (card.counts.needs_you, card.parts.first().map(|p| p.counts.needs_you))
    };
    let before = ["main", "billing", "bugs"].map(|id| flags(&h, id));
    asks(&tx, "d1", "billing", "Billing", "Bill by seat or by usage?");
    asks(&tx, "d2", "billing", "Billing", "Ship before the freeze?");
    asks(&tx, "d3", "billing.api", "API", "Keep v1?");
    asks(&tx, "d4", "main", "main", "Which project first?");
    h.run_steps(4);
    // A card counts its parts' too; the part's own shows on its row.
    assert_eq!(flags(&h, "billing"), (before[1].0 + 3, before[1].1.map(|n| n + 1)));
    assert_eq!(flags(&h, "main").0, before[0].0 + 1);
    assert_eq!(flags(&h, "bugs"), before[2]);
}
