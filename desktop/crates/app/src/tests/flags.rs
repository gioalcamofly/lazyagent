//! What raises the sidebar's 🚩: the same as Home's inbox (one per work
//! item that is the user's), and an agent blocked on a question or an
//! approval whose row does not show it yet. Never an idle agent.

use super::h3::{rows, tree, worktrees};
use super::*;
use crate::sidebar_cards::{self, Badge, Card, WtLine};

const DOCS: &str = "/r/repo-billing-docs";

fn owner(id: &str) -> serde_json::Value {
    let path: Vec<&str> = if id == "main" { vec![] } else { id.split('.').collect() };
    let level = ["main", "project", "part"][path.len()];
    json!({"id": id, "level": level, "title": id, "path": path})
}

/// billing-docs' row: `zone`, `ball`, and its agents' statuses as the
/// engine last saw them.
fn docs_row(zone: &str, ball: &str, agents: &[(&str, &str)]) -> serde_json::Value {
    let level = (zone == "inbox").then_some("round");
    let mut r = status_row("billing-docs", zone, level, ball, "state", 5.0);
    r["owner"] = owner("billing");
    r["agents"] =
        agents.iter().map(|(id, st)| json!({"id": id, "status": st, "since": 1.0})).collect::<Vec<_>>().into();
    r
}

fn world() -> (Harness<'static, App>, mpsc::Sender<Msg>) {
    let (mut app, tx) = app(worktrees());
    app.state.capabilities = Some(["status", "actionables", "hierarchy"].map(String::from).to_vec());
    app.state.inbox_loaded = 3;
    app.state.set_hierarchy(serde_json::from_value(tree()).unwrap());
    let mut h = harness(app);
    fake_engine(&h, |m, _| (m == "orchestrator_list").then(tree));
    rows(&tx);
    h.run_steps(4);
    (h, tx)
}

fn send_row(h: &mut Harness<'static, App>, tx: &mpsc::Sender<Msg>, row: serde_json::Value) {
    tx.send(event("status.updated", json!({"row": row}))).unwrap();
    h.run_steps(3);
}

fn send_status(h: &mut Harness<'static, App>, tx: &mpsc::Sender<Msg>, path: &str, id: &str, status: &str) {
    let data = json!({"worktree_path": path, "agent_id": id, "status": status, "confidence": "high", "detail": ""});
    tx.send(event("agent.updated", data)).unwrap();
    h.run_steps(3);
}

fn card(h: &Harness<'static, App>, id: &str) -> Card {
    sidebar_cards::build(&h.state().state).into_iter().find(|c| c.id == id).unwrap()
}

fn docs(h: &Harness<'static, App>) -> WtLine {
    card(h, "billing").worktrees.into_iter().find(|w| w.path == DOCS).unwrap()
}

/// The flags of billing-docs and of its project's card.
fn flags(h: &Harness<'static, App>) -> (u32, u32) {
    (docs(h).counts.needs_you, card(h, "billing").counts.needs_you)
}

/// Home's inbox cards of a top-level project.
fn on_home(h: &Harness<'static, App>, id: &str) -> u32 {
    let home = &h.state().state.home;
    let of = |l: &&crate::home::Line| crate::home::group_of(l).is_some_and(|g| g.id() == id);
    home.inbox_lines().into_iter().filter(|l| l.ghost.is_none()).filter(of).count() as u32
}

#[test]
fn an_idle_agent_raises_no_flag() {
    let (mut h, tx) = world();
    send_status(&mut h, &tx, DOCS, "a5", "waiting");
    send_row(&mut h, &tx, docs_row("in_flight", "agent", &[("a5", "waiting")]));
    assert_eq!(flags(&h), (0, 0));
    assert_eq!(docs(&h).badge, Badge::Idle);
    assert!(h.query_by_label("1 waiting for you").is_none());
}

#[test]
fn an_answered_question_takes_its_flag_with_it() {
    let (mut h, tx) = world();
    send_row(&mut h, &tx, docs_row("inbox", "you", &[("a5", "waiting_for_user")]));
    assert_eq!(flags(&h), (1, 1));
    send_status(&mut h, &tx, DOCS, "a5", "running");
    send_row(&mut h, &tx, docs_row("in_flight", "agent", &[("a5", "running")]));
    assert_eq!((flags(&h), docs(&h).badge), ((0, 0), Badge::Running));
    // The turn ends: idle at its prompt, and the flag does not come back.
    send_status(&mut h, &tx, DOCS, "a5", "waiting");
    send_row(&mut h, &tx, docs_row("in_flight", "agent", &[("a5", "waiting")]));
    assert_eq!((flags(&h), docs(&h).badge), ((0, 0), Badge::Idle));
}

#[test]
fn a_dismissed_parked_or_held_item_has_no_flag_though_its_agent_still_asks() {
    let (mut h, tx) = world();
    let asks = [("a5", "waiting_for_user")];
    send_status(&mut h, &tx, DOCS, "a5", "waiting_for_user");
    // Dismissed: the row lists the agent's question, and is not the user's.
    send_row(&mut h, &tx, docs_row("in_flight", "agent", &asks));
    assert_eq!(flags(&h), (0, 0), "dismissed");
    // A parked row keeps the ball it would have.
    send_row(&mut h, &tx, docs_row("parked", "you", &asks));
    assert_eq!(flags(&h), (0, 0), "parked");
    // Held or passed before the row saw the question.
    let mut held = docs_row("in_flight", "agent", &[("a5", "running")]);
    held["hold"] = json!({"key": "repo:billing-docs", "holder": "orch:billing", "at": 1.0, "until": 9e12,
                          "by": "orch:billing", "note": "checking", "auto": false});
    send_row(&mut h, &tx, held);
    assert_eq!(flags(&h), (0, 0), "held");
    let mut routed = docs_row("in_flight", "agent", &[("a5", "running")]);
    routed["holder"] = json!("orchestrator");
    send_row(&mut h, &tx, routed);
    assert_eq!(flags(&h), (0, 0), "routed to an orchestrator");
}

#[test]
fn a_real_question_or_approval_shows_before_its_row_does() {
    let (mut h, tx) = world();
    send_row(&mut h, &tx, docs_row("in_flight", "agent", &[("a5", "running")]));
    for status in ["waiting_for_user", "waiting_for_approval"] {
        send_status(&mut h, &tx, DOCS, "a5", status);
        assert_eq!((flags(&h), docs(&h).badge), ((1, 1), Badge::NeedsYou), "{status}");
    }
    // The row caught up: still one.
    send_row(&mut h, &tx, docs_row("inbox", "you", &[("a5", "waiting_for_approval")]));
    assert_eq!(flags(&h), (1, 1));
}

#[test]
fn a_card_counts_its_home_cards_one_per_work_item() {
    let (mut h, tx) = world();
    // Two agents ask on one work item: one card on Home, one flag.
    h.state_mut()
        .state
        .store
        .worktrees
        .iter_mut()
        .find(|w| w.path == DOCS)
        .unwrap()
        .agents
        .push(serde_json::from_value(agent("a6", "", "waiting_for_approval", "s6")).unwrap());
    let two = [("a5", "waiting_for_user"), ("a6", "waiting_for_approval")];
    send_row(&mut h, &tx, docs_row("inbox", "you", &two));
    assert_eq!(flags(&h), (1, 1));
    // Work items with no worktree (a PR, a feeder's item): on no line, in
    // their owner's count.
    for (name, own) in [("api-orphan", "billing.api"), ("bug-orphan", "bugs"), ("odd-orphan", "main")] {
        let mut r = status_row(name, "inbox", Some("deep"), "you", "review", 5.0);
        (r["worktree_path"], r["owner"]) = (serde_json::Value::Null, owner(own));
        send_row(&mut h, &tx, r);
    }
    let billing = card(&h, "billing");
    assert_eq!((billing.counts.needs_you, billing.parts[0].counts.needs_you), (2, 1));
    for id in ["billing", "bugs"] {
        assert_eq!(card(&h, id).counts.needs_you, on_home(&h, id), "{id}");
    }
    assert_eq!(card(&h, "main").counts.needs_you, 1);
}

fn session_item(place: &str) -> serde_json::Value {
    json!({"id": format!("Approval:{place}/"), "kind": "approval", "title": "Needs approval", "label": "Bash: ls",
           "detail": "", "level": "now", "state": "needs approval", "worktree_path": place, "agent_id": "",
           "work_item": null, "pr": null, "job_id": null, "exit_code": null, "priority": "medium",
           "park": null, "since": 1.0, "occurrence": "o1", "blocks_agent": true})
}

#[test]
fn an_orchestrators_session_flags_only_when_it_is_blocked() {
    let (mut h, tx) = world();
    send_row(&mut h, &tx, docs_row("in_flight", "agent", &[("a5", "waiting_for_user")]));
    let main: lazyagent_proto::types::Agent =
        serde_json::from_value(agent("", "Orchestrator", "waiting", "so")).unwrap();
    h.state_mut().state.store.orchestrator = vec![main];
    h.run_steps(2);
    // At their prompts (billing's session is "waiting" in the tree).
    assert_eq!((card(&h, "main").counts.needs_you, card(&h, "billing").counts.needs_you), (0, 0));
    h.get_by_label("orchestrator idle");
    assert!(h.query_by_label("its orchestrator needs approval").is_none());
    // Blocked: named on their cards at once; counted with their Home cards.
    send_status(&mut h, &tx, "__orch__:billing", "", "waiting_for_approval");
    send_status(&mut h, &tx, crate::store::ORCHESTRATOR_KEY, "", "waiting_for_user");
    h.get_by_label("its orchestrator needs approval");
    h.get_by_label("orchestrator asks a question");
    for (place, id) in [("__orch__:billing", "billing"), (crate::store::ORCHESTRATOR_KEY, "main")] {
        let item = serde_json::from_value(session_item(place)).unwrap();
        let s = &mut h.state_mut().state;
        s.actionables.insert(format!("Approval:{place}/"), item);
        s.inbox_gen += 1;
        h.run_steps(3);
        assert_eq!(card(&h, id).counts.needs_you, 1, "{id}");
    }
}

#[test]
fn without_status_rows_the_clients_own_queue_flags_all_but_finished_turns() {
    let (mut app, _tx) = app(vec![
        worktree("/r/repo-idle", "idle", vec![agent("a1", "", "waiting", "s1")]),
        worktree("/r/repo-asks", "asks", vec![agent("a2", "", "waiting_for_user", "s2")]),
    ]);
    app.state.capabilities = Some(vec!["hierarchy".into()]);
    app.state.set_hierarchy(serde_json::from_value(tree()).unwrap());
    let mut h = harness(app);
    h.run_steps(4);
    let main = card(&h, "main");
    let of = |p: &str| main.worktrees.iter().find(|w| w.path == p).unwrap().badge;
    assert_eq!((of("/r/repo-idle"), of("/r/repo-asks")), (Badge::Idle, Badge::NeedsYou));
    assert_eq!(main.counts.needs_you, 1);
}
