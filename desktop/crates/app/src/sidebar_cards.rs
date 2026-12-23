//! The Worktrees sidebar as cards (proposal 0015, H3): one card per
//! orchestrator (main first, then each project), its parts as labelled
//! blocks inside their project's card. Compact; the state of a line or a
//! card as icons that name themselves (tooltip and screen reader); the
//! project's colour as a band on top of its card; needs-you, red and
//! running counts for the whole card, which folds to its header (kept per
//! repo). Hover or keyboard focus shows a card's actions.
//!
//! 🚩 means what Home's inbox means ([`Flags`]): one per work item that is
//! the user's, however many agents it has. An agent idle at its prompt
//! raises none.
//!
//! Only with the engine's `hierarchy` on and at least one project: else
//! the sidebar is the single list it always was (app.rs).
//!
//! Keys (sidebar focused): ↑ ↓ (j k) between rows, Tab / ⇧Tab between
//! cards, ← fold, → unfold, Enter opens, ⇧N new project (a part when a
//! project is selected), m moves the selected worktree or part (H4).
//!
//! Drag a worktree (or a part) onto another card, or onto a part's row, to
//! move it: the same "Move to…" confirmation as `m` (move_dialog.rs).

use std::collections::{HashMap, HashSet};

use eframe::egui::{self, Align, Color32, Layout, RichText, Sense, Ui, Vec2};
use lazyagent_proto::types::{Agent, OrchestratorList, OrchestratorNode, StatusRow};

use crate::app::{Focus, State};
use crate::home::Zone;
use crate::move_dialog::DragItem;
use crate::store::{self, ORCHESTRATOR_KEY};
use crate::theme::Theme;

/// The band on top of a project's card (points).
pub const TOP_BAND: f32 = 3.0;
/// A card header's line, with or without its action buttons (points).
pub const HEADER_HEIGHT: f32 = 20.0;

/// A selection key for an orchestrator other than main (main keeps the
/// orchestrator key, so its terminal opens as before).
pub fn orch_key(id: &str) -> String {
    if id == "main" { ORCHESTRATOR_KEY.to_string() } else { format!("orch:{id}") }
}

/// The orchestrator id of a selection key, if it is one.
pub fn orch_of_key(key: &str) -> Option<&str> {
    if key == ORCHESTRATOR_KEY { Some("main") } else { key.strip_prefix("orch:") }
}

/// What needs the user, what is red and what runs, for a line or a card.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct Counts {
    pub needs_you: u32,
    pub red: u32,
    pub running: u32,
}

impl Counts {
    fn add(&mut self, o: Counts) {
        self.needs_you += o.needs_you;
        self.red += o.red;
        self.running += o.running;
    }
}

/// A worktree line's single icon, by urgency.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Badge {
    Red,
    NeedsYou,
    Running,
    Done,
    Idle,
}

impl Badge {
    pub fn glyph(self) -> &'static str {
        match self {
            Badge::Red => "✖",
            Badge::NeedsYou => "🚩",
            Badge::Running => "●",
            Badge::Done => "✔",
            Badge::Idle => "○",
        }
    }

    pub fn name(self) -> &'static str {
        match self {
            Badge::Red => "red CI or conflict",
            Badge::NeedsYou => "waiting for you",
            Badge::Running => "running",
            Badge::Done => "done",
            Badge::Idle => "idle",
        }
    }

    fn color(self, t: &Theme) -> Color32 {
        match self {
            Badge::Red => t.red,
            Badge::NeedsYou => t.accent,
            Badge::Running => t.green,
            Badge::Done => t.cyan,
            Badge::Idle => t.muted,
        }
    }
}

/// A worktree in a card.
#[derive(Debug, Clone, PartialEq)]
pub struct WtLine {
    pub path: String,
    /// The project's integration worktree (on its base branch).
    pub integration: bool,
    pub counts: Counts,
    pub badge: Badge,
}

/// A part inside its project's card.
#[derive(Debug, Clone, PartialEq)]
pub struct PartBlock {
    pub id: String,
    pub title: String,
    pub counts: Counts,
    pub worktrees: Vec<WtLine>,
}

/// One orchestrator's card.
#[derive(Debug, Clone, PartialEq)]
pub struct Card {
    pub id: String,
    /// `main` · `project`.
    pub level: String,
    pub title: String,
    /// `project` (real) · `pseudo`.
    pub kind: String,
    pub epic: Option<String>,
    pub base_branch: Option<String>,
    pub counts: Counts,
    pub worktrees: Vec<WtLine>,
    pub parts: Vec<PartBlock>,
    pub folded: bool,
    /// Main only: how many projects and worktrees in all.
    pub projects: usize,
    pub all_worktrees: usize,
}

impl Card {
    pub fn key(&self) -> String {
        orch_key(&self.id)
    }

    /// Its rows' selection keys, in order: the header, then (unfolded) its
    /// worktrees, each part's header and its worktrees.
    pub fn rows(&self) -> Vec<String> {
        let mut out = vec![self.key()];
        if self.folded {
            return out;
        }
        out.extend(self.worktrees.iter().map(|w| w.path.clone()));
        for p in &self.parts {
            out.push(orch_key(&p.id));
            out.extend(p.worktrees.iter().map(|w| w.path.clone()));
        }
        out
    }

    fn holds(&self, key: &str) -> bool {
        self.key() == key
            || self.worktrees.iter().any(|w| w.path == key)
            || self.parts.iter().any(|p| orch_key(&p.id) == key || p.worktrees.iter().any(|w| w.path == key))
    }
}

/// Cards replace the list: the hierarchy is on and has a project.
pub fn active(list: Option<&OrchestratorList>) -> bool {
    list.is_some_and(|l| l.enabled && l.root.as_ref().is_some_and(|r| !r.children.is_empty()))
}

/// The projects' stored colours (H8), for [`Theme::project_color`].
pub fn project_colors(list: &OrchestratorList) -> crate::theme::ProjectColors {
    let projects = list.root.iter().flat_map(|r| r.children.iter());
    crate::theme::ProjectColors::new(projects.filter_map(|p| p.color.map(|c| (p.id.as_str(), c))))
}

/// Owner orchestrator per worktree path, from the rows' `owner` fact.
fn owners(rows: &std::collections::BTreeMap<String, StatusRow>) -> HashMap<String, String> {
    let mut out = HashMap::new();
    for r in rows.values() {
        if let (Some(p), Some(o)) = (&r.worktree_path, &r.owner) {
            out.insert(p.clone(), o.id.clone());
        }
    }
    out
}

/// What waits for the user, by worktree and by owner orchestrator.
#[derive(Default)]
struct Flags {
    by_path: HashMap<String, u32>,
    /// Also the items with no worktree here (a PR, an orchestrator's own
    /// session), which no line shows.
    by_owner: HashMap<String, u32>,
}

impl Flags {
    /// One per card in Home's inbox, so a dismissed, parked, held or passed
    /// item has none; plus one for a worktree whose agent is blocked and
    /// whose rows do not show it yet. `owner` gives a worktree's.
    fn new(s: &State, known: &HashSet<&str>, owner: impl Fn(&str) -> String) -> Flags {
        let engine = s.engine_inbox();
        let mut out = Flags::default();
        for l in s.home.lines.values().filter(|l| matches!(l.zone, Zone::Now | Zone::Round | Zone::Deep)) {
            // The client's own queue (an engine with no rows) also lists
            // finished turns: an idle agent, not a flag.
            if !engine && l.top.as_ref().is_some_and(|t| t.kind == "done") {
                continue;
            }
            let row_owner = l.row.as_ref().and_then(|r| r.owner.as_ref()).map(|o| o.id.clone());
            let id = match (row_owner, l.place.as_deref()) {
                (Some(id), _) => id,
                (None, Some(place)) => match store::session_orch(place) {
                    Some(id) => id.to_string(),
                    None => owner(place),
                },
                (None, None) => "main".into(),
            };
            let id = if known.contains(id.as_str()) { id } else { "main".into() };
            *out.by_owner.entry(id).or_default() += 1;
            if let Some(place) = &l.place {
                *out.by_path.entry(place.clone()).or_default() += 1;
            }
        }
        if engine {
            for w in &s.store.worktrees {
                if !out.by_path.contains_key(&w.path) && blocked_unseen(s, &w.path, &w.agents) {
                    out.by_path.insert(w.path.clone(), 1);
                    *out.by_owner.entry(owner(&w.path)).or_default() += 1;
                }
            }
        }
        out
    }
}

/// An agent here is blocked on the user and no row says so yet. A row that
/// lists the agent as blocked and is not in the inbox was dismissed or
/// routed; a parked, held or passed one is not the user's either.
fn blocked_unseen(s: &State, path: &str, agents: &[Agent]) -> bool {
    let rows: Vec<&StatusRow> = s.status_rows.values().filter(|r| r.worktree_path.as_deref() == Some(path)).collect();
    let taken = |r: &&StatusRow| {
        r.zone == "parked" || r.hold.is_some() || r.claim.is_some() || r.holder.as_deref() == Some("orchestrator")
    };
    if rows.iter().any(taken) {
        return false;
    }
    let seen = |a: &Agent| rows.iter().any(|r| r.agents.iter().any(|x| x.id == a.agent_id && x.status == a.status));
    agents.iter().any(|a| store::blocked(&a.status) && !seen(a))
}

fn line(s: &State, path: &str, base: Option<&str>, needs_you: u32) -> WtLine {
    let w = s.store.worktree(path);
    let rows: Vec<&StatusRow> =
        s.status_rows.values().filter(|r| r.worktree_path.as_deref() == Some(path) && r.zone != "done").collect();
    let row_red = rows.iter().any(|r| r.pr.as_ref().is_some_and(|p| p.ci == "red" || p.mergeable == "CONFLICTING"));
    let pr = s.store.pr_info.get(path).cloned().flatten();
    let pr_red = pr.as_ref().is_some_and(|p| store::ci_summary(p) == Some("fail"));
    let agents = w.map(|w| w.agents.as_slice()).unwrap_or(&[]);
    let running = agents.iter().filter(|a| store::tone(&a.status) == store::Tone::Running).count() as u32;
    let counts = Counts { needs_you, red: (row_red || pr_red) as u32, running };
    let merged = pr.as_ref().is_some_and(|p| p.state == "MERGED")
        || rows.iter().any(|r| r.pr.as_ref().is_some_and(|p| p.state == "MERGED"));
    let done = merged || (!agents.is_empty() && agents.iter().all(|a| a.status == "completed"));
    let badge = if counts.red > 0 {
        Badge::Red
    } else if counts.needs_you > 0 {
        Badge::NeedsYou
    } else if counts.running > 0 {
        Badge::Running
    } else if done {
        Badge::Done
    } else {
        Badge::Idle
    };
    let integration = base.is_some() && w.and_then(|w| w.branch.as_deref()) == base;
    WtLine { path: path.to_string(), integration, counts, badge }
}

/// The cards, in order: main, then projects (most recent activity first,
/// by their newest row change; ties by title).
pub fn build(s: &State) -> Vec<Card> {
    let Some(root) = s.hierarchy.as_ref().and_then(|l| l.root.as_ref()) else { return vec![] };
    let owners = owners(&s.status_rows);
    // Each orchestrator id → its own worktrees; unknown owners are main's.
    let mut nodes: Vec<&OrchestratorNode> = vec![root];
    let mut i = 0;
    while i < nodes.len() {
        let n = nodes[i];
        nodes.extend(n.children.iter());
        i += 1;
    }
    let known: HashSet<&str> = nodes.iter().map(|n| n.id.as_str()).collect();
    let owner = |path: &str| -> String {
        owners.get(path).filter(|o| known.contains(o.as_str())).cloned().unwrap_or_else(|| "main".into())
    };
    let mut owned: HashMap<String, Vec<String>> = HashMap::new();
    for w in &s.store.worktrees {
        owned.entry(owner(&w.path)).or_default().push(w.path.clone());
    }
    let flags = Flags::new(s, &known, owner);
    let flag = |p: &str| flags.by_path.get(p).copied().unwrap_or(0);
    let lines = |id: &str, base: Option<&str>| -> Vec<WtLine> {
        let mut v: Vec<WtLine> =
            owned.get(id).map(|ps| ps.iter().map(|p| line(s, p, base, flag(p))).collect()).unwrap_or_default();
        // The integration worktree first; the rest as the store lists them.
        v.sort_by_key(|l| !l.integration);
        v
    };
    let activity = |id: &str| -> f64 {
        s.status_rows
            .values()
            .filter(|r| r.owner.as_ref().is_some_and(|o| o.id == id || o.path.first().map(String::as_str) == Some(id)))
            .map(|r| r.changed_at)
            .fold(0.0, f64::max)
    };
    // Red and running from the lines; needs-you from the owner's items,
    // which may have no line.
    let sum = |id: &str, ls: &[WtLine]| {
        let mut c = Counts::default();
        for l in ls {
            c.add(l.counts);
        }
        c.needs_you = flags.by_owner.get(id).copied().unwrap_or(0);
        c
    };
    let folded = |id: &str| s.saved.sidebar_folded.contains(id);
    let mut cards = vec![];
    let main_lines = lines("main", None);
    let mut main_counts = sum("main", &main_lines);
    main_counts.running +=
        s.store.orchestrator.iter().filter(|a| store::tone(&a.status) == store::Tone::Running).count() as u32;
    cards.push(Card {
        id: "main".into(),
        level: "main".into(),
        title: "main".into(),
        kind: root.kind.clone(),
        epic: None,
        base_branch: None,
        counts: main_counts,
        worktrees: main_lines,
        parts: vec![],
        folded: folded("main"),
        projects: root.children.len(),
        all_worktrees: s.store.worktrees.len(),
    });
    let mut projects: Vec<&OrchestratorNode> = root.children.iter().filter(|n| n.state != "retired").collect();
    projects.sort_by(|a, b| activity(&b.id).total_cmp(&activity(&a.id)).then_with(|| a.title.cmp(&b.title)));
    for p in projects {
        let base = p.base_branch.as_deref();
        let own = lines(&p.id, base);
        let mut counts = sum(&p.id, &own);
        let parts: Vec<PartBlock> = p
            .children
            .iter()
            .filter(|c| c.state != "retired")
            .map(|c| {
                let ws = lines(&c.id, base);
                let pc = sum(&c.id, &ws);
                counts.add(pc);
                PartBlock { id: c.id.clone(), title: c.title.clone(), counts: pc, worktrees: ws }
            })
            .collect();
        cards.push(Card {
            id: p.id.clone(),
            level: p.level.clone(),
            title: p.title.clone(),
            kind: p.kind.clone(),
            epic: p.epic.clone(),
            base_branch: p.base_branch.clone(),
            counts,
            worktrees: own,
            parts,
            folded: folded(&p.id),
            projects: 0,
            all_worktrees: 0,
        });
    }
    cards
}

/// The needs-you count of a card or of a part's block, by orchestrator id.
fn needs_you(cards: &[Card], id: &str) -> u32 {
    let parts = cards.iter().flat_map(|c| &c.parts).map(|p| (&p.id, p.counts));
    let mut all = cards.iter().map(|c| (&c.id, c.counts)).chain(parts);
    all.find(|(i, _)| *i == id).map_or(0, |(_, c)| c.needs_you)
}

/// Every selectable row, in order, through the cards.
pub fn nav_rows(cards: &[Card]) -> Vec<String> {
    cards.iter().flat_map(Card::rows).collect()
}

/// The card that holds `key` (a header, a part or a worktree).
pub fn card_of<'a>(cards: &'a [Card], key: &str) -> Option<&'a Card> {
    cards.iter().find(|c| c.holds(key))
}

/// ↑ / ↓: the previous or next row through every card.
pub fn step(cards: &[Card], selected: Option<&str>, delta: i32) -> Option<String> {
    let rows = nav_rows(cards);
    if rows.is_empty() {
        return None;
    }
    let at = selected.and_then(|s| rows.iter().position(|r| r == s));
    let next = match at {
        Some(i) => (i as i32 + delta).clamp(0, rows.len() as i32 - 1) as usize,
        None => 0,
    };
    Some(rows[next].clone())
}

/// Tab / ⇧Tab: the next or previous card's header (wrapping).
pub fn step_card(cards: &[Card], selected: Option<&str>, delta: i32) -> Option<String> {
    if cards.is_empty() {
        return None;
    }
    let at = selected.and_then(|s| cards.iter().position(|c| c.holds(s)));
    let next = match at {
        Some(i) => (i as i32 + delta).rem_euclid(cards.len() as i32) as usize,
        None => 0,
    };
    Some(cards[next].key())
}

impl State {
    /// The card sidebar is on (the hierarchy, with a project).
    pub fn cards_on(&self) -> bool {
        self.has("hierarchy") && active(self.hierarchy.as_ref())
    }

    /// `orchestrator_list` again (on connect, and after rows change: at
    /// most every two seconds).
    pub fn fetch_hierarchy(&mut self) {
        if !self.has("hierarchy") {
            return;
        }
        self.hierarchy_fetched = Some(std::time::Instant::now());
        self.hierarchy_dirty = false;
        self.conn.request("orchestrator_list", serde_json::json!({}), |s, reply| {
            if let Ok(list) = reply.and_then(|v| {
                serde_json::from_value::<OrchestratorList>(v)
                    .map_err(|e| lazyagent_proto::ClientError::Decode(e.to_string()))
            }) {
                s.set_hierarchy(list);
            }
        });
    }

    /// A new `orchestrator_list`: the tree, the projects' colours, and the
    /// agents of each orchestrator's session (its terminal).
    pub fn set_hierarchy(&mut self, list: OrchestratorList) {
        fn ids<'a>(n: &'a OrchestratorNode, out: &mut Vec<&'a str>) {
            if n.state != "retired" {
                out.push(&n.id);
                n.children.iter().for_each(|c| ids(c, out));
            }
        }
        let all = |l: Option<&OrchestratorList>| -> Vec<String> {
            let mut out = vec![];
            if let Some(r) = l.and_then(|l| l.root.as_ref()) {
                ids(r, &mut out);
            }
            out.into_iter().map(str::to_string).collect()
        };
        let (before, now) = (all(self.hierarchy.as_ref()), all(Some(&list)));
        self.theme.projects = project_colors(&list);
        self.store.set_orch_sessions(&list);
        self.hierarchy = Some(list);
        // Retired, here or by another client.
        let gone: Vec<String> = before.into_iter().filter(|id| !now.contains(id)).collect();
        if !gone.is_empty() && !now.is_empty() {
            self.after_retired(&gone);
        }
    }

    pub fn refresh_hierarchy(&mut self) {
        let due = self.hierarchy_fetched.is_none_or(|t| t.elapsed() > std::time::Duration::from_secs(2));
        if self.hierarchy_dirty && due {
            self.fetch_hierarchy();
        }
    }

    /// Folds or unfolds a card (kept per repo).
    pub fn fold_card(&mut self, id: &str, fold: bool) {
        let changed =
            if fold { self.saved.sidebar_folded.insert(id.to_string()) } else { self.saved.sidebar_folded.remove(id) };
        if changed {
            self.touch_saved();
        }
    }

    /// The sidebar's keys when it has the keyboard, in card mode. True when
    /// one was taken.
    pub fn card_keys(&mut self, take: &dyn Fn(egui::Modifiers, egui::Key) -> bool) -> bool {
        use egui::{Key, Modifiers};
        let cards = build(self);
        let sel = self.selected.clone();
        let sel = sel.as_deref();
        let go = |s: &mut State, k: Option<String>| {
            if let Some(k) = k {
                s.selected = Some(k);
            }
        };
        if take(Modifiers::NONE, Key::J) || take(Modifiers::NONE, Key::ArrowDown) {
            go(self, step(&cards, sel, 1));
        } else if take(Modifiers::NONE, Key::K) || take(Modifiers::NONE, Key::ArrowUp) {
            go(self, step(&cards, sel, -1));
        } else if take(Modifiers::SHIFT, Key::Tab) {
            go(self, step_card(&cards, sel, -1));
        } else if take(Modifiers::NONE, Key::Tab) {
            go(self, step_card(&cards, sel, 1));
        } else if take(Modifiers::NONE, Key::ArrowLeft) {
            if let Some(c) = sel.and_then(|k| card_of(&cards, k)) {
                let (id, key) = (c.id.clone(), c.key());
                self.fold_card(&id, true);
                self.selected = Some(key);
            }
        } else if take(Modifiers::NONE, Key::ArrowRight) {
            if let Some(c) = sel.and_then(|k| card_of(&cards, k)) {
                let id = c.id.clone();
                self.fold_card(&id, false);
            }
        } else if take(Modifiers::NONE, Key::Enter) {
            self.open_row(sel.map(str::to_string));
        } else {
            return false;
        }
        true
    }

    /// Enter or a click on a row: a worktree or an orchestrator opens its
    /// terminal (a project's or a part's under its page's header); a part
    /// run as a subagent, which has none, shows its page.
    fn open_row(&mut self, key: Option<String>) {
        let Some(key) = key else { return };
        self.leave_home();
        self.selected = Some(key.clone());
        let subagent =
            orch_of_key(&key).and_then(|id| self.orch_node(id)).is_some_and(|n| n.mode.as_deref() == Some("subagent"));
        self.focus_request = Some(if subagent { Focus::Sidebar } else { Focus::Agent });
    }

    /// The orchestrator node of `id` in the last `orchestrator_list`.
    /// A project's or a part's title, else its id.
    pub fn orch_title(&self, id: &str) -> String {
        self.orch_node(id).map_or_else(|| id.to_string(), |n| n.title.clone())
    }

    /// Whether the user can start this project's or part's session: active,
    /// a session of its own (not a subagent part), and none running.
    pub fn orch_startable(&self, id: &str) -> bool {
        self.orch_node(id).is_some_and(|n| {
            n.level != "main"
                && n.state == "active"
                && n.mode.as_deref() != Some("subagent")
                && self.store.agents(&store::orch_session_key(id)).is_empty()
        })
    }

    pub fn orch_node(&self, id: &str) -> Option<&OrchestratorNode> {
        fn find<'a>(n: &'a OrchestratorNode, id: &str) -> Option<&'a OrchestratorNode> {
            if n.id == id {
                return Some(n);
            }
            n.children.iter().find_map(|c| find(c, id))
        }
        find(self.hierarchy.as_ref()?.root.as_ref()?, id)
    }
}

/// An icon that names itself (tooltip and screen reader).
fn icon(ui: &mut Ui, glyph: &str, color: Color32, name: &str) -> egui::Response {
    let r = ui.add(egui::Label::new(RichText::new(glyph).color(color)).sense(Sense::hover()));
    r.widget_info(|| egui::WidgetInfo::labeled(egui::Role::Label, true, name));
    r.on_hover_text(name)
}

/// What an orchestrator's session is blocked on, if it is.
fn blocked_text(status: &str) -> Option<&'static str> {
    match status {
        "waiting_for_approval" => Some("needs approval"),
        "waiting_for_user" => Some("asks a question"),
        _ => None,
    }
}

/// A project's or a part's own session blocked on the user: named on its
/// header (it has no line of its own).
fn session_icon(ui: &mut Ui, s: &State, t: &Theme, id: &str) {
    let agents = s.store.agents(&store::orch_session_key(id));
    if let Some(what) = agents.iter().find_map(|a| blocked_text(&a.status)) {
        icon(ui, "●", t.yellow, &format!("its orchestrator {what}"));
    }
}

/// A card's counts as icons with numbers, right to left (only what is not
/// zero): needs you, red, running.
fn counts(ui: &mut Ui, t: &Theme, c: Counts) {
    ui.spacing_mut().item_spacing.x = 5.0;
    for (n, glyph, color, what) in [
        (c.running, "●", t.green, "running"),
        (c.red, "✖", t.red, "red CI or conflict"),
        (c.needs_you, "🚩", t.accent, "waiting for you"),
    ] {
        if n > 0 {
            icon(ui, &format!("{glyph}{n}"), color, &format!("{n} {what}"));
        }
    }
}

/// What the cards ask the app to do after drawing.
enum Act {
    Open(String),
    Select(String),
    Fold(String, bool),
    NewPart(String),
    NewProject,
    Spawn(String),
    /// Start a project's or a part's session (its id): the spawn dialog.
    Start(String),
    /// A worktree or a part dropped on an orchestrator's card or part row:
    /// the move dialog with that target chosen.
    Drop(crate::move_dialog::DragItem, String),
    /// "Move…" on a worktree or a part (the `m` key).
    Move(String),
    /// "Retire…" on a project or a part (its id).
    Retire(String),
}

/// Draws the cards (inside the sidebar's scroll area).
pub fn draw(ui: &mut Ui, s: &mut State) {
    let t = s.theme;
    let cards = build(s);
    let selected = s.selected.clone();
    let focused = s.focus == Focus::Sidebar;
    let mut acts: Vec<Act> = vec![];
    ui.spacing_mut().item_spacing.y = 2.0;
    // Text is not selectable here: a click anywhere on a row is the row's.
    ui.style_mut().interaction.selectable_labels = false;
    for card in &cards {
        card_ui(ui, s, &t, card, selected.as_deref(), focused, &mut acts);
        ui.add_space(5.0);
    }
    let room = s.hierarchy.as_ref().and_then(|l| l.limits.as_ref()).map(|l| l.max_projects as usize);
    let used = cards.len().saturating_sub(1);
    let full = room.is_some_and(|r| used >= r);
    ui.horizontal(|ui| {
        ui.add_space(6.0);
        let b = ui.add_enabled(!full, egui::Button::new("+ New project…").frame(false));
        let b = match room {
            Some(r) => b.on_hover_text(format!("{used} of {r} projects used  (⇧N)")),
            None => b.on_hover_text("A project orchestrator  (⇧N)"),
        };
        if b.clicked() {
            acts.push(Act::NewProject);
        }
    });
    for a in acts {
        match a {
            Act::Open(k) => s.open_row(Some(k)),
            Act::Select(k) => {
                s.leave_home();
                s.selected = Some(k);
                s.focus_request = Some(Focus::Sidebar);
            }
            Act::Fold(id, f) => s.fold_card(&id, f),
            Act::NewPart(parent) => s.open_new_orch(Some(parent)),
            Act::NewProject => s.open_new_orch(None),
            Act::Spawn(path) => {
                s.selected = Some(path);
                s.open_dialog(crate::dialogs::Kind::Spawn);
            }
            Act::Start(id) => {
                s.leave_home();
                s.selected = Some(orch_key(&id));
                s.open_dialog(crate::dialogs::Kind::Spawn);
            }
            Act::Drop(item, to) => {
                let sel = match item {
                    crate::move_dialog::DragItem::Worktree(p) => p,
                    crate::move_dialog::DragItem::Part(id) => orch_key(&id),
                };
                s.open_move(&sel, Some(&to));
            }
            Act::Move(sel) => {
                s.selected = Some(sel.clone());
                s.open_move(&sel, None);
            }
            Act::Retire(id) => s.open_retire(&id),
        }
    }
}

#[allow(clippy::too_many_arguments)]
fn card_ui(ui: &mut Ui, s: &State, t: &Theme, card: &Card, selected: Option<&str>, focused: bool, acts: &mut Vec<Act>) {
    let project = card.level != "main";
    let band = if project { Some(t.project_color(&card.id)) } else { None };
    let inside = selected.is_some_and(|k| card.holds(k));
    // Hovered: the pointer over where the card was last frame.
    let rect_id = ui.scope_id().with(("card-rect", &card.id));
    let last: Option<egui::Rect> = ui.data(|d| d.get_temp(rect_id));
    let hovered = last.is_some_and(|r| ui.rect_contains_pointer(r));
    let dragging = hovered && egui::DragAndDrop::has_payload_of_type::<DragItem>(ui.ctx());
    let r = ui.scope_builder(egui::UiBuilder::new().id_salt(("card", &card.id)), |ui| {
        let stroke = if dragging {
            // A drop target: the move dialog opens with this card chosen.
            egui::Stroke::new(2.0, t.accent)
        } else if inside && focused {
            egui::Stroke::new(1.0, t.primary)
        } else if hovered {
            egui::Stroke::new(1.0, band.unwrap_or(t.accent).lerp_to_gamma(t.border, 0.4))
        } else {
            egui::Stroke::new(1.0, t.border)
        };
        egui::Frame::new()
            .fill(t.bg)
            .stroke(stroke)
            .corner_radius(6)
            .inner_margin(egui::Margin {
                left: 0,
                right: 0,
                top: if project { TOP_BAND as i8 + 2 } else { 2 },
                bottom: 3,
            })
            .outer_margin(egui::Margin::symmetric(6, 0))
            .show(ui, |ui| {
                ui.set_width(ui.available_width());
                // The actions sit in the header's own line (it keeps its
                // height either way): showing them never moves the rows
                // under the pointer, so a drag starts where it was aimed.
                header(ui, s, t, card, selected, band, (inside && focused) || hovered, acts);
                if !card.folded {
                    if card.level == "main" {
                        for a in &s.store.orchestrator {
                            ui.horizontal(|ui| {
                                ui.add_space(22.0);
                                match blocked_text(&a.status) {
                                    Some(what) => icon(ui, "●", t.yellow, &format!("orchestrator {what}")),
                                    None if a.status == "waiting" => icon(ui, "○", t.muted, "orchestrator idle"),
                                    None => {
                                        let c = t.tone(store::tone(&a.status));
                                        icon(ui, "●", c, &format!("orchestrator {}", store::status_text(&a.status)))
                                    }
                                };
                                let label = RichText::new(store::agent_label(a)).small().color(t.muted);
                                ui.add(egui::Label::new(label).truncate());
                            });
                        }
                    }
                    for w in &card.worktrees {
                        wt_row(ui, s, t, w, 0.0, selected, acts);
                    }
                    for p in &card.parts {
                        part_row(ui, s, t, p, selected, acts);
                        for w in &p.worktrees {
                            wt_row(ui, s, t, w, 12.0, selected, acts);
                        }
                    }
                }
            });
    });
    ui.data_mut(|d| d.insert_temp(rect_id, r.response.rect));
    // A drop on the card (a part row inside takes its own first).
    let drop = ui.interact(r.response.rect, rect_id.with("drop"), Sense::hover());
    if let Some(item) = drop.dnd_release_payload::<DragItem>()
        && !acts.iter().any(|a| matches!(a, Act::Drop(..)))
    {
        acts.push(Act::Drop((*item).clone(), card.id.clone()));
    }
    if let Some(band) = band {
        let rect = r.response.rect.shrink2(Vec2::new(6.0, 0.0));
        let bar = egui::Rect::from_min_max(rect.min, egui::pos2(rect.max.x, rect.min.y + TOP_BAND));
        ui.painter().rect_filled(bar, egui::CornerRadius { nw: 6, ne: 6, sw: 0, se: 0 }, band);
    }
}

/// A row's frame: the selection's fill and its accent bar, as the list's.
/// One click target under the widgets it holds (a button inside takes its
/// own click).
fn row_frame<R>(
    ui: &mut Ui,
    t: &Theme,
    key: &str,
    selected: bool,
    indent: f32,
    sense: Sense,
    body: impl FnOnce(&mut Ui) -> R,
) -> egui::Response {
    let fill = if selected { t.current_bg } else { Color32::TRANSPARENT };
    let resp = ui
        .scope_builder(egui::UiBuilder::new().id_salt(("row", key)).sense(sense), |ui| {
            egui::Frame::new()
                .fill(fill)
                .inner_margin(egui::Margin { left: 8 + indent as i8, right: 8, top: 2, bottom: 2 })
                .show(ui, |ui| {
                    ui.set_width(ui.available_width());
                    body(ui)
                });
        })
        .response;
    if selected {
        let r = resp.rect;
        ui.painter().rect_filled(egui::Rect::from_min_size(r.min, Vec2::new(3.0, r.height())), 0.0, t.accent);
    }
    resp
}

#[allow(clippy::too_many_arguments)]
fn header(
    ui: &mut Ui,
    s: &State,
    t: &Theme,
    card: &Card,
    selected: Option<&str>,
    band: Option<Color32>,
    show_actions: bool,
    acts: &mut Vec<Act>,
) {
    let key = card.key();
    let mut fold_clicked = false;
    let resp = row_frame(ui, t, &key, selected == Some(key.as_str()), 0.0, Sense::click(), |ui| {
        let sub = if card.level == "main" {
            format!("{} projects · {} worktrees", card.projects, card.all_worktrees)
        } else if card.kind == "pseudo" {
            "pseudo · PR → default".to_string()
        } else {
            match (&card.epic, &card.base_branch) {
                (Some(_), Some(b)) => format!("epic · base {b}"),
                (None, Some(b)) => format!("base {b}"),
                (Some(_), None) => "epic".to_string(),
                _ => String::new(),
            }
        };
        // The fold button and the counts first, right to left: the title
        // and its line truncate into what they leave.
        ui.horizontal(|ui| {
            // One height with or without the action buttons.
            ui.set_min_height(HEADER_HEIGHT);
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                let (g, name) = if card.folded { ("▸", "unfold") } else { ("▾", "fold") };
                let f = ui.add(egui::Button::new(RichText::new(g).color(t.muted)).frame(false).small());
                f.widget_info(|| egui::WidgetInfo::labeled(egui::Role::Button, true, format!("{name} {}", card.title)));
                if f.on_hover_text(format!("{} (← →)", if card.folded { "Unfold" } else { "Fold" })).clicked() {
                    fold_clicked = true;
                }
                let startable = card.level != "main" && s.orch_startable(&card.id);
                if show_actions {
                    actions(ui, card, startable, acts);
                } else if startable {
                    icon(ui, "◌", t.muted, "its session is not running");
                }
                counts(ui, t, card.counts);
                if card.level != "main" {
                    session_icon(ui, s, t, &card.id);
                }
                if card.level == "main" && card.counts == Counts::default() && s.store.orchestrator.is_empty() {
                    icon(ui, "○", t.muted, "idle");
                }
                ui.with_layout(Layout::left_to_right(Align::Center), |ui| {
                    let (glyph, color, what) = match band {
                        Some(b) => ("■", b, "project"),
                        None => ("◆", t.accent, "main orchestrator"),
                    };
                    icon(ui, glyph, color, what);
                    let title =
                        RichText::new(&card.title).strong().color(if band.is_some() { t.text } else { t.accent });
                    ui.add(egui::Label::new(title).truncate());
                    ui.add(egui::Label::new(RichText::new(sub).small().color(t.muted)).truncate());
                });
            });
        });
    });
    if card.level == "project" {
        let startable = s.orch_startable(&card.id);
        resp.context_menu(|ui| {
            if startable && ui.button("Start a session…").clicked() {
                acts.push(Act::Start(card.id.clone()));
                ui.close();
            }
            if ui.button("New part…").clicked() {
                acts.push(Act::NewPart(card.id.clone()));
                ui.close();
            }
            if s.can_retire() && ui.button("Retire…").clicked() {
                acts.push(Act::Retire(card.id.clone()));
                ui.close();
            }
        });
    }
    if fold_clicked {
        acts.push(Act::Fold(card.id.clone(), !card.folded));
    } else if resp.clicked() {
        acts.push(if card.level == "main" { Act::Open(key) } else { Act::Select(key) });
    }
}

/// A card's actions, on hover or when the selection is inside it: in its
/// header's line, right to left before the counts (its ▾ folds).
fn actions(ui: &mut Ui, card: &Card, startable: bool, acts: &mut Vec<Act>) {
    ui.scope(|ui| {
        ui.spacing_mut().button_padding = egui::vec2(5.0, 0.0);
        ui.spacing_mut().item_spacing.x = 4.0;
        if startable
            && ui
                .small_button("Start")
                .on_hover_text("Its session is not running: start one (new, resume the last, or pick)")
                .clicked()
        {
            acts.push(Act::Start(card.id.clone()));
        }
        if card.level == "project"
            && ui.small_button("New part").on_hover_text("A part orchestrator in this project (⇧N)").clicked()
        {
            acts.push(Act::NewPart(card.id.clone()));
        }
        if ui.small_button("Talk").on_hover_text("Open its terminal (Enter)").clicked() {
            acts.push(Act::Open(card.key()));
        }
    });
}

fn part_row(ui: &mut Ui, s: &State, t: &Theme, p: &PartBlock, selected: Option<&str>, acts: &mut Vec<Act>) {
    let (startable, retirable) = (s.orch_startable(&p.id), s.can_retire());
    let key = orch_key(&p.id);
    let resp = row_frame(ui, t, &key, selected == Some(key.as_str()), 6.0, Sense::click_and_drag(), |ui| {
        ui.horizontal(|ui| {
            icon(ui, "▪", t.muted, "part");
            // The icons first, from the right: the title elides into what they leave.
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                counts(ui, t, p.counts);
                session_icon(ui, s, t, &p.id);
                if startable {
                    icon(ui, "◌", t.muted, "its session is not running");
                }
                ui.with_layout(Layout::left_to_right(Align::Center), |ui| {
                    ui.add(egui::Label::new(RichText::new(&p.title).color(t.text)).truncate());
                });
            });
        });
    });
    resp.dnd_set_drag_payload(DragItem::Part(p.id.clone()));
    if let Some(item) = resp.dnd_release_payload::<DragItem>()
        && *item != DragItem::Part(p.id.clone())
    {
        acts.push(Act::Drop((*item).clone(), p.id.clone()));
    } else if resp.clicked() {
        acts.push(Act::Select(key));
    }
    resp.context_menu(|ui| {
        if startable && ui.button("Start a session…").clicked() {
            acts.push(Act::Start(p.id.clone()));
            ui.close();
        }
        if ui.button("Move to…  (m)").clicked() {
            acts.push(Act::Move(orch_key(&p.id)));
            ui.close();
        }
        if retirable && ui.button("Retire…").clicked() {
            acts.push(Act::Retire(p.id.clone()));
            ui.close();
        }
    });
}

fn wt_row(ui: &mut Ui, s: &State, t: &Theme, w: &WtLine, indent: f32, selected: Option<&str>, acts: &mut Vec<Act>) {
    let is_sel = selected == Some(w.path.as_str());
    let wt = s.store.worktree(&w.path);
    let mut spawn = false;
    let resp = row_frame(ui, t, &w.path, is_sel, 14.0 + indent, Sense::click_and_drag(), |ui| {
        ui.horizontal(|ui| {
            if w.integration {
                icon(ui, "🔧", t.muted, "integration worktree");
            }
            // All the line but the badge's and the + button's room.
            let room = (ui.available_width() - 48.0).max(0.0);
            ui.scope(|ui| {
                ui.set_max_width(room);
                ui.add(egui::Label::new(RichText::new(store::basename(&w.path)).strong()).truncate());
            });
            let mut facts = vec![];
            if let Some(Some(pr)) = s.store.pr_info.get(&w.path) {
                facts.push(format!("#{}", pr.number));
            }
            if let Some(wt) = wt {
                for a in &wt.agents {
                    facts.push(a.agent_id.clone());
                }
            }
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                let hovered = ui.ui_contains_pointer();
                icon(ui, w.badge.glyph(), w.badge.color(t), w.badge.name());
                if (hovered || is_sel)
                    && ui
                        .add(egui::Button::new(RichText::new("+").small()).small())
                        .on_hover_text("Spawn an agent here (s)")
                        .clicked()
                {
                    spawn = true;
                }
                if !facts.is_empty() {
                    ui.add(egui::Label::new(RichText::new(facts.join(" · ")).small().color(t.muted)).truncate());
                }
            });
        });
    });
    // Drag it onto another card (or a part) to move it.
    resp.dnd_set_drag_payload(DragItem::Worktree(w.path.clone()));
    if spawn {
        acts.push(Act::Spawn(w.path.clone()));
    } else if resp.clicked() {
        acts.push(Act::Open(w.path.clone()));
    }
    resp.context_menu(|ui| {
        if ui.button("Move to…  (m)").clicked() {
            acts.push(Act::Move(w.path.clone()));
            ui.close();
        }
    });
}

/// The page of a project or a part (its header selected): what it is and
/// its counts in one header, then its orchestrator's terminal (app.rs), as
/// main's. True when that terminal follows; a part run as a subagent has
/// no session: the page says where it runs instead.
pub fn orch_page(ui: &mut Ui, s: &mut State, id: &str) -> bool {
    let t = s.theme;
    let Some(n) = s.orch_node(id).cloned() else {
        ui.centered_and_justified(|ui| ui.label(RichText::new("This orchestrator is gone").color(t.muted)));
        return false;
    };
    let top = n.path.first().map(String::as_str).unwrap_or(&n.id).to_string();
    let subagent = n.mode.as_deref() == Some("subagent");
    // As its card counts it.
    let for_you = needs_you(&build(s), id);
    ui.add_space(4.0);
    ui.horizontal(|ui| {
        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
            if n.level == "project" && ui.button("New part…").on_hover_text("A part orchestrator (⇧N)").clicked() {
                s.open_new_orch(Some(n.id.clone()));
            }
            ui.with_layout(Layout::left_to_right(Align::Center), |ui| {
                icon(ui, if n.level == "part" { "▪" } else { "■" }, t.project_color(&top), &n.level);
                ui.add(egui::Label::new(RichText::new(&n.title).strong().size(15.0)).truncate());
                let mut facts = vec![n.level.clone(), n.kind.clone()];
                if n.state != "active" {
                    facts.push(n.state.clone());
                }
                if let Some(b) = &n.base_branch {
                    facts.push(format!("base {b}"));
                }
                if let Some(m) = &n.model {
                    facts.push(m.clone());
                }
                facts.push(format!("{} worktrees", n.total.worktrees));
                facts.push(format!("{} running", n.total.running_agents));
                if for_you > 0 {
                    facts.push(format!("{for_you} for you"));
                }
                if n.total.open_briefs > 0 {
                    facts.push(format!("{} open briefs", n.total.open_briefs));
                }
                let line = RichText::new(facts.join(" · ")).color(t.muted).small();
                let line = ui.add(egui::Label::new(line).truncate());
                if let Some(e) = &n.epic {
                    line.on_hover_text(format!("Epic {e}"));
                }
            });
        });
    });
    if subagent {
        let project = s.orch_node(&top).map(|p| p.title.clone()).unwrap_or(top.clone());
        ui.add_space(20.0);
        ui.vertical_centered(|ui| {
            ui.label(RichText::new("This part runs as a subagent: it has no session of its own.").color(t.muted));
            ui.label(
                RichText::new(format!("It works inside {project}'s orchestrator session.")).small().color(t.muted),
            );
            ui.add_space(6.0);
            if ui.button(format!("Open {project}'s terminal")).clicked() {
                s.selected = Some(orch_key(&top));
                s.focus_request = Some(Focus::Agent);
            }
        });
        return false;
    }
    true
}
