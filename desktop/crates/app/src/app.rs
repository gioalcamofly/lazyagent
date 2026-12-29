//! The app: state on the UI thread, fed by [`Msg`]s from the connection,
//! drawn each frame by egui (only when something changed: egui repaints
//! on input, and the reader thread asks for a repaint when a visible
//! terminal or the store changed).

use std::collections::{BTreeMap, HashMap, HashSet};
use std::sync::Arc;
use std::sync::atomic::Ordering;
use std::sync::mpsc::Receiver;
use std::time::{Duration, Instant};

use eframe::egui::{
    self, Align, Color32, CornerRadius, Id, Key, KeyboardShortcut, Layout, Modifiers, RichText, Sense, Stroke, Ui, Vec2,
};
use lazyagent_proto::EngineEvent;
use lazyagent_proto::types::{
    Actionable, ActionablesList, CreateWorktreeResult, Decision, DecisionsList, InboxConfig, OpenShellResult, Presence,
    RestorableAgent, RestorableList, SpawnResult, StatusList, StatusRow, StatusTimeline, Worktree,
};
use serde_json::json;

use crate::conn::{Conn, Link, Msg};
use crate::fonts::{self, FontSet};
use crate::home_view::{F_ROW_FIELDS, fixed_column};
use crate::panes::{Pane, PaneKind};
use crate::render::Atlas;
use crate::store::{self, ORCHESTRATOR_KEY, Store};
use crate::term_view::{self, ViewState};
use crate::theme::{Theme, ThemeKind};

/// Hidden panes that keep their stream (P7), and for how long.
const KEEP_HIDDEN: usize = 3;
const HIDDEN_DETACH_AFTER: Duration = Duration::from_secs(30);
const TOAST_FOR: Duration = Duration::from_secs(6);
/// The collapsed sidebar's width.
const SIDEBAR_RAIL_W: f32 = 26.0;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Focus {
    Sidebar,
    Agent,
    Shell,
}

/// Which main view is shown.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum View {
    /// The work items (home.rs): what the app opens on.
    Home,
    Worktrees,
    /// "How lazyagent works" (how_it_works.rs): Help menu, F1, `?` on Home.
    Guide,
}

/// Unix time in seconds.
pub fn unix_now() -> f64 {
    std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs_f64()).unwrap_or(0.0)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Severity {
    Info,
    Warning,
    Error,
}

pub struct Toast {
    pub text: String,
    pub severity: Severity,
    pub at: Instant,
}

/// A custom create/remove command the engine runs (`job.*` events).
pub struct Job {
    pub id: String,
    pub title: String,
    pub command: String,
    pub output: String,
    /// `Some(code)` once finished (`None` inside: killed by a signal).
    pub finished: Option<Option<i32>>,
}

/// A Now item to notify (once per occurrence).
struct NowNote {
    occurrence: String,
    /// The notification setting it falls under (`approval`, `question`).
    setting: String,
    title: String,
    /// A worktree path or the orchestrator key; empty for a job.
    place: String,
    detail: String,
}

struct PendingLaunch {
    path: String,
    instruction: String,
    skip: bool,
    job: Option<String>,
}

/// Hooks a bench (or a test) runs at the end of each frame.
pub trait FrameHook {
    fn frame(&mut self, state: &mut State, ctx: &egui::Context);
}

pub struct State {
    pub conn: Arc<Conn>,
    pub link: Link,
    pub engine_version: Option<String>,
    pub store: Store,
    pub seeded: bool,
    /// A worktree path, or the orchestrator key.
    pub selected: Option<String>,
    /// The active agent tab per worktree.
    pub tabs: HashMap<String, String>,
    /// The shell session per worktree.
    pub shells: HashMap<String, String>,
    shell_requested: HashSet<String>,
    /// Shells that failed to open: not retried until the next connection.
    shell_failed: HashSet<String>,
    /// Worktrees whose shell is shown (none by default: Ctrl+L opens it).
    pub shell_shown: HashSet<String>,
    pub panes: HashMap<String, Arc<Pane>>,
    pub views: HashMap<String, ViewState>,
    shown_at: HashMap<String, Instant>,
    pub toasts: Vec<Toast>,
    pub theme: Theme,
    pub focus: Focus,
    /// A focus asked for (a key, a spawn): applied when its target is drawn.
    pub focus_request: Option<Focus>,
    /// Focus this session's tab once it shows up (our own spawn).
    focus_session: Option<String>,
    pub fonts: FontSet,
    pub font_size: f32,
    pub atlas: Option<Atlas>,
    pub shell_split: f32,
    pub view: View,
    /// The selected worktree's diff replaces its agents and shell.
    pub diff_open: bool,
    pub diff: Option<crate::diff_view::DiffState>,
    pub comment_edit: Option<crate::diff_view::CommentEdit>,
    pub review: Option<crate::diff_view::ReviewForm>,
    pub pending_reviews: Vec<crate::diff_view::PendingReview>,
    /// The popup on selected diff lines.
    pub ask: Option<crate::diff_view::AskDraft>,
    /// Questions waiting for their agent's answer.
    pub asks: Vec<crate::diff_view::PendingAsk>,
    /// Review comments sent to an agent whose answers (`review_reply`) are
    /// awaited until its turn ends.
    pub awaiting: Vec<crate::diff_view::Awaiting>,
    /// Worktrees where the diff view is starting an agent to deliver to.
    pub starting: Vec<String>,
    /// Bumped when comments change (the diff rows carry them).
    pub comments_gen: u64,
    pub saved: crate::persist::Saved,
    saver: crate::persist::Saver,
    /// The client's own attention queue (engines without the `status` /
    /// `actionables` features), re-derived when its inputs change.
    pub attention: Vec<crate::attention::Item>,
    att_since: HashMap<String, f64>,
    att_key: (u64, usize, usize, u64, u64),
    att_gen: u64,
    marks_gen: u64,
    /// Agents that exited on their own (for the queue).
    pub exits: Vec<crate::attention::Exit>,
    notified: HashSet<String>,
    /// Home and what it is built from: the engine's rows and items.
    pub home: crate::home::Home,
    pub status_rows: BTreeMap<String, StatusRow>,
    pub actionables: BTreeMap<String, Actionable>,
    /// Bumped when the rows or items change.
    pub inbox_gen: u64,
    /// `status_list`'s counts as last fetched (for "N not started").
    pub status_counts: lazyagent_proto::types::StatusCounts,
    /// The briefs the engine holds (feature `decisions`), open and closed.
    pub decisions: BTreeMap<String, Decision>,
    /// The open decision view (I5), drawn in place of Home's list.
    pub decision: Option<crate::decision_view::DecisionView>,
    /// Explain this / Request a new brief, by `<kind>:<target>` (a
    /// decision id, or `key:<work item>`), as last heard.
    pub explains: HashMap<String, lazyagent_proto::types::DecisionExplain>,
    /// "Since you looked" of the expanded lines (`status_timeline`).
    pub timelines: HashMap<String, StatusTimeline>,
    /// The failed log of an expanded CI line (`ci_log_summary`), by work
    /// item, with the run (id, attempt) it was read for; None while asked.
    /// The reviewers' verdicts in full, by work item (home_view/review.rs).
    pub risks: crate::home_view::review::RiskRecords,
    pub ci_logs: HashMap<String, ((i64, i64), Option<lazyagent_proto::types::CiLogSummary>)>,
    /// Whether the user counts as present (feature `first_responder`).
    pub presence: Option<Presence>,
    /// When user input was last reported (`presence_report`, throttled).
    pub presence_reported: f64,
    /// The repo's auto-delegation, as the settings menu last read it.
    pub inbox_config: Option<InboxConfig>,
    /// The orchestrator on Home (`status_list.orchestrator`): its last
    /// report and its queue.
    pub orchestrator: Option<lazyagent_proto::types::OrchestratorStatus>,
    /// Every active orchestrator (`status_list.orchestrators`, feature
    /// `hierarchy`): Home's orchestrator strip; empty while it is off.
    pub orchestrators: Vec<lazyagent_proto::types::OrchestratorLine>,
    /// Its actions today (`orchestrator_actions`), once the strip is open.
    pub orchestrator_actions: Option<Vec<lazyagent_proto::types::OrchestratorAction>>,
    /// The rule files' errors (feature `rules`): Home's error line.
    pub rules_errors: Vec<lazyagent_proto::types::RulesProblem>,
    /// Whether GitHub answers (`status_list.github`, `github.updated`).
    pub github: Option<lazyagent_proto::types::GithubHealth>,
    /// "How lazyagent works" (R6): where it goes back to, its filters, the
    /// engine's catalog.
    pub guide: crate::how_it_works::Guide,
    /// The open "Why?" view (R6), drawn in place of Home's list.
    pub why: Option<crate::why_view::WhyView>,
    /// The last gesture Home can take back (a 5 s Undo).
    pub undo: Option<crate::home_view::Undo>,
    /// Rows never looked at, marked seen now (once): no dots on a first launch.
    seen_seeded: HashSet<String>,
    /// `status_list` (1) and `actionables_list` (2) answered: Home's first
    /// complete lines are a cut point.
    pub inbox_loaded: u8,
    home_key: (bool, u64, u64),
    home_changed: HashMap<String, (String, f64)>,
    /// Lines that changed after this carry a dot (the last look).
    pub look_from: f64,
    pub pr_panel: bool,
    /// Worktree → whether `get_pr_info` could fetch (false: no gh).
    pub pr_fetched: HashMap<String, bool>,
    /// `g` was pressed (a view switch follows: a / w).
    pub(crate) pending_g: Option<Instant>,
    pub dialog: Option<crate::dialogs::Dialog>,
    dialog_seq: u64,
    pub jobs: Vec<Job>,
    pub jobs_open: bool,
    pub restorable: Vec<RestorableAgent>,
    restore_hidden: bool,
    /// A worktree being created to launch an agent in, once listed.
    pending_launch: Option<PendingLaunch>,
    /// Select this worktree once it is listed (a new one).
    pending_select: Option<String>,
    /// A terminal had the keyboard last frame (single-letter keys are its).
    pub terminal_focused: bool,
    pub frames: u64,
    pub frame_started: Instant,
    /// eframe's CPU time of the previous frame (ui + tessellation + paint), seconds.
    pub last_frame_cpu: Option<f32>,
    pub pacer: Arc<crate::pacer::Pacer>,
    /// Frames in which a terminal mesh was rebuilt (benches).
    pub terminal_draws: u64,
    /// What the engine serves (`hello`); `None` before one answered.
    pub capabilities: Option<Vec<String>>,
    /// The session notes panel of the active agent.
    pub notes_open: bool,
    /// Give the notes editor the keyboard once drawn (`n`).
    pub notes_focus: bool,
    pub notes: HashMap<crate::notes_view::NotesKey, crate::notes_view::NotesDoc>,
    /// Ended notes per worktree (or the orchestrator key), for the panel's
    /// list and the spawn dialog's warning.
    pub earlier: HashMap<String, crate::notes_view::Earlier>,
    /// Text to put on the clipboard at the next frame (stop handoff).
    pub clipboard: Option<String>,
    /// A link to open in the browser at the next frame (Home's `p`).
    pub url_to_open: Option<String>,
    /// What the app last put there (tests read it).
    pub last_copied: Option<String>,
    /// Updates and restarts (lifecycle.rs).
    pub life: crate::lifecycle::Lifecycle,
    /// "Prompts…": lazyagent's guidance in the user's agent prompts.
    pub prompts: crate::prompts_view::Prompts,
    /// "Settings…": the settings kept in config files.
    pub settings: crate::settings_view::SettingsPage,
    /// `hello.detached`: whether the engine can be stopped from here.
    pub engine_detached: Option<bool>,
    /// `hello.source_commit`: the code the engine runs.
    pub engine_commit: Option<String>,
    /// `orchestrator_list` as last fetched (feature `hierarchy`): with a
    /// project, the sidebar is cards (sidebar_cards.rs).
    pub hierarchy: Option<lazyagent_proto::types::OrchestratorList>,
    /// Rows or worktrees changed since: fetch it again (throttled).
    pub hierarchy_dirty: bool,
    pub hierarchy_fetched: Option<Instant>,
    /// The "New project orchestrator" / "New part" dialog.
    pub new_orch: Option<crate::orch_dialog::NewOrch>,
    /// "Move to…" (`m`, or a worktree dropped on a card; proposal 0015 H4).
    pub move_dialog: Option<crate::move_dialog::MoveDialog>,
    pub retire_dialog: Option<crate::retire_dialog::RetireDialog>,
    /// The `engine restart` result, until the relaunch takes it.
    pub restart_result: Option<serde_json::Value>,
}

impl State {
    pub fn new(conn: Arc<Conn>, fonts: FontSet, theme: Option<ThemeKind>) -> State {
        let saved_path = crate::persist::path(&conn.root, &conn.env);
        let mut saved = crate::persist::load(&saved_path);
        saved.marks.prune(unix_now());
        let look_from = saved.home_seen.unwrap_or_else(unix_now);
        let mut home = crate::home::Home::default();
        home.done_open = saved.home_done_open;
        let theme =
            theme.unwrap_or(if saved.theme.as_deref() == Some("light") { ThemeKind::Light } else { ThemeKind::Dark });
        State {
            view: View::Home,
            diff_open: false,
            diff: None,
            comment_edit: None,
            review: None,
            pending_reviews: vec![],
            ask: None,
            asks: vec![],
            awaiting: vec![],
            starting: vec![],
            comments_gen: 0,
            saved,
            saver: crate::persist::Saver::new(saved_path),
            attention: vec![],
            att_since: HashMap::new(),
            att_key: (u64::MAX, 0, 0, 0, 0),
            att_gen: 0,
            marks_gen: 0,
            exits: vec![],
            notified: HashSet::new(),
            home,
            status_rows: BTreeMap::new(),
            actionables: BTreeMap::new(),
            inbox_gen: 0,
            status_counts: Default::default(),
            decisions: BTreeMap::new(),
            decision: None,
            explains: HashMap::new(),
            timelines: HashMap::new(),
            risks: HashMap::new(),
            ci_logs: HashMap::new(),
            presence: None,
            presence_reported: f64::NEG_INFINITY,
            inbox_config: None,
            orchestrator: None,
            orchestrators: vec![],
            orchestrator_actions: None,
            rules_errors: vec![],
            github: None,
            guide: Default::default(),
            why: None,
            undo: None,
            seen_seeded: HashSet::new(),
            inbox_loaded: 0,
            home_key: (false, u64::MAX, u64::MAX),
            home_changed: HashMap::new(),
            look_from,
            pr_panel: false,
            pr_fetched: HashMap::new(),
            pending_g: None,
            conn,
            link: Link::Connecting("Looking for the engine…".into()),
            engine_version: None,
            store: Store::default(),
            seeded: false,
            selected: None,
            tabs: HashMap::new(),
            shells: HashMap::new(),
            shell_requested: HashSet::new(),
            shell_failed: HashSet::new(),
            shell_shown: HashSet::new(),
            panes: HashMap::new(),
            views: HashMap::new(),
            shown_at: HashMap::new(),
            toasts: vec![],
            theme: Theme::of(theme),
            focus: Focus::Agent,
            focus_request: Some(Focus::Agent),
            focus_session: None,
            fonts,
            font_size: fonts::font_size(),
            atlas: None,
            shell_split: 0.34,
            dialog: None,
            dialog_seq: 0,
            jobs: vec![],
            jobs_open: false,
            restorable: vec![],
            restore_hidden: false,
            pending_launch: None,
            pending_select: None,
            terminal_focused: false,
            frames: 0,
            frame_started: Instant::now(),
            last_frame_cpu: None,
            pacer: Arc::new(crate::pacer::Pacer::new(Duration::from_micros(16_000))),
            terminal_draws: 0,
            capabilities: None,
            notes_open: false,
            notes_focus: false,
            notes: HashMap::new(),
            earlier: HashMap::new(),
            clipboard: None,
            url_to_open: None,
            last_copied: None,
            life: Default::default(),
            prompts: Default::default(),
            settings: Default::default(),
            engine_detached: None,
            engine_commit: None,
            restart_result: None,
            hierarchy: None,
            hierarchy_dirty: false,
            hierarchy_fetched: None,
            new_orch: None,
            move_dialog: None,
            retire_dialog: None,
        }
    }

    /// Writes the saved state now (before a restart).
    pub fn flush_saved(&mut self) {
        self.saver.flush(&self.saved);
    }

    /// Light / dark, kept in the saved state.
    pub fn toggle_theme(&mut self, ctx: &egui::Context) {
        let kind = if self.theme.kind == ThemeKind::Dark { ThemeKind::Light } else { ThemeKind::Dark };
        self.saved.theme = Some(if kind == ThemeKind::Light { "light" } else { "dark" }.into());
        self.saver.touch();
        self.theme = self.theme.with_kind(kind);
        self.theme.apply(ctx);
        let palette = self.theme.palette();
        for p in self.panes.values() {
            p.inner.lock().unwrap().term.set_palette(palette.clone());
        }
    }

    pub fn toast(&mut self, severity: Severity, text: impl Into<String>) {
        self.toasts.push(Toast { text: text.into(), severity, at: Instant::now() });
        if self.toasts.len() > 5 {
            self.toasts.remove(0);
        }
    }

    fn env_map(&self) -> serde_json::Map<String, serde_json::Value> {
        self.conn.env.vars().into_iter().map(|(k, v)| (k, json!(v))).collect()
    }

    /// The app's environment, for what it starts (D5).
    pub fn env_json(&self) -> serde_json::Value {
        serde_json::Value::Object(self.env_map())
    }

    pub fn open_dialog(&mut self, kind: crate::dialogs::Kind) {
        use crate::dialogs::{Dialog, Kind};
        let target = self.selected.clone().unwrap_or_default();
        if !matches!(kind, Kind::Create | Kind::Help) && target.is_empty() {
            return;
        }
        if kind == Kind::Remove && target == ORCHESTRATOR_KEY {
            return;
        }
        self.dialog_seq += 1;
        let mut d = Dialog::new(kind, self.dialog_seq, target.clone());
        d.skip = crate::dialogs::skip_by_default(self.store.config.as_ref());
        match kind {
            Kind::Create => {
                d.target = String::new();
                d.base = crate::dialogs::default_base(self.store.config.as_ref(), &self.store.worktrees);
            }
            Kind::Stop => {
                let Some(agent) = self
                    .tabs
                    .get(&target)
                    .cloned()
                    .or_else(|| self.store.agents(&target).first().map(|a| a.agent_id.clone()))
                else {
                    self.toast(Severity::Info, "No agent to stop here.");
                    return;
                };
                // The handoff is offered only when its notes are not empty:
                // read them as they are now.
                if self.notes_supported() {
                    let key = (target.clone(), agent.clone());
                    let doc = self.notes.entry(key.clone()).or_default();
                    (doc.stale, doc.error) = (true, None);
                    if !doc.loading && !doc.saving {
                        self.fetch_notes(&key);
                    }
                }
                d.agent_id = Some(agent);
            }
            // A new conversation would delete the worktree's ended notes.
            Kind::Spawn if self.notes_supported() && !target.starts_with("orch:") => {
                if let Some(e) = self.earlier.get_mut(&target) {
                    (e.stale, e.error) = (true, None);
                }
                self.fetch_earlier(&target);
            }
            _ => {}
        }
        self.dialog = Some(d);
    }

    /// After a spawn answered: show and focus the new agent.
    pub fn spawned(&mut self, target: &str, v: &serde_json::Value) {
        if let Ok(r) = serde_json::from_value::<SpawnResult>(v.clone()) {
            let path = if target.is_empty() { ORCHESTRATOR_KEY.to_string() } else { target.to_string() };
            // A project's or a part's page shows its session's tabs.
            let tabs = match path.strip_prefix("orch:") {
                Some(id) => store::orch_session_key(id),
                None => path.clone(),
            };
            self.tabs.insert(tabs, r.agent_id.clone());
            self.selected = Some(path);
            self.focus_request = Some(Focus::Agent);
            self.focus_session = r.session_id;
        }
    }

    pub fn after_create(&mut self, r: CreateWorktreeResult, launch: Option<(String, bool)>) {
        if let Some(w) = &r.warning
            && r.job_id.is_none()
        {
            self.toast(Severity::Warning, w.clone());
        }
        // The new worktree gets selected: no toast to say so.
        if r.job_id.is_some() {
            self.jobs_open = true;
        }
        self.pending_select = Some(r.path.clone());
        if let Some((instruction, skip)) = launch {
            self.pending_launch = Some(PendingLaunch { path: r.path, instruction, skip, job: r.job_id });
        }
        self.conn.notify("refresh_worktrees", json!({}));
    }

    pub fn after_remove(&mut self, path: &str, job: Option<String>) {
        if job.is_some() {
            self.jobs_open = true;
        }
        if self.selected.as_deref() == Some(path) {
            self.selected = self.store.worktrees.iter().find(|w| w.is_main).map(|w| w.path.clone());
        }
    }

    /// Runs what waits for a worktree to show up (select it, launch in it).
    fn pending(&mut self) {
        if let Some(path) = self.pending_select.clone()
            && self.store.worktree(&path).is_some()
        {
            self.selected = Some(path);
            self.pending_select = None;
        }
        let Some(p) = &self.pending_launch else { return };
        if let Some(job) = &p.job
            && let Some(j) = self.jobs.iter().find(|j| &j.id == job)
            && let Some(code) = j.finished
            && code != Some(0)
        {
            self.toast(Severity::Error, "The create command failed; no agent launched (see the job log).");
            self.pending_launch = None;
            return;
        }
        let job_done = p.job.as_ref().is_none_or(|job| self.jobs.iter().any(|j| &j.id == job && j.finished.is_some()));
        if !job_done || self.store.worktree(&p.path).is_none() {
            return;
        }
        let p = self.pending_launch.take().unwrap();
        let params = json!({
            "worktree_path": p.path,
            "instruction": (!p.instruction.is_empty()).then_some(p.instruction),
            "skip_permissions": p.skip,
            "env": self.env_json(),
        });
        let path = p.path.clone();
        self.conn.clone().request("spawn_agent", params, move |s, reply| match reply {
            Ok(v) => s.spawned(&path, &v),
            Err(e) => s.toast(
                Severity::Error,
                format!("The worktree is there, but the agent did not start: {e}. Spawn again with s."),
            ),
        });
    }

    /// Re-derives the queue when its inputs changed (or every 30 s, for
    /// snoozes running out), and notifies new items while the window is in
    /// the background.
    pub fn refresh_attention(&mut self, window_focused: bool) {
        let now = unix_now();
        let ended = self.jobs.iter().filter(|j| j.finished.is_some()).count();
        let key = (self.store.version, self.exits.len(), ended, self.marks_gen, (now / 30.0) as u64);
        if key == self.att_key || !self.seeded {
            return;
        }
        self.att_key = key;
        self.att_gen += 1;
        let jobs: Vec<crate::attention::JobEnd> = self
            .jobs
            .iter()
            .filter_map(|j| {
                j.finished.map(|code| crate::attention::JobEnd {
                    id: j.id.clone(),
                    title: j.title.clone(),
                    exit_code: code,
                })
            })
            .collect();
        self.attention =
            crate::attention::items(&self.store, &self.exits, &jobs, &mut self.att_since, &self.saved.marks, now);
        if self.engine_inbox() {
            return;
        }
        // Only what blocks an agent is worth a notification (Q-B10).
        let items: Vec<NowNote> = self
            .attention
            .iter()
            .filter(|i| i.kind.rank() <= 2)
            .map(|i| NowNote {
                occurrence: i.occurrence.clone(),
                setting: i.kind.setting().to_string(),
                title: format!("{}: {}", i.kind.title(), i.label),
                place: i.key.clone(),
                detail: i.detail.clone(),
            })
            .collect();
        self.notify_now(items, window_focused);
    }

    /// Notifies each Now occurrence once, while the window is in the background.
    fn notify_now(&mut self, items: Vec<NowNote>, window_focused: bool) {
        let current: HashSet<String> = items.iter().map(|i| i.occurrence.clone()).collect();
        for item in items {
            if !self.notified.insert(item.occurrence) {
                continue;
            }
            if !window_focused && self.saved.notify_on(&item.setting) {
                let place = if item.place.is_empty() { "a job".to_string() } else { self.place_name(&item.place) };
                crate::notify::send(&item.title, &format!("{place} — {}", item.detail), true);
            }
        }
        self.notified.retain(|o| current.contains(o));
    }

    /// The engine keeps the inbox (`status` and `actionables`): Home reads
    /// its rows; otherwise it is derived here, from the sidebar state.
    pub fn engine_inbox(&self) -> bool {
        self.capabilities
            .as_ref()
            .is_some_and(|c| c.iter().any(|x| x == "status") && c.iter().any(|x| x == "actionables"))
    }

    /// The engine announced `feature` in its hello.
    pub fn has(&self, feature: &str) -> bool {
        self.capabilities.as_ref().is_some_and(|c| c.iter().any(|x| x == feature))
    }

    /// Row gestures, per-item seen marks and timelines, the deep level (I4).
    pub fn gestures(&self) -> bool {
        self.engine_inbox() && self.has("gestures")
    }

    /// The orchestrator as first responder (I4b): presence, routed items,
    /// Revert, auto-delegation. Hidden entirely without it.
    pub fn first_responder(&self) -> bool {
        self.engine_inbox() && self.has("first_responder")
    }

    /// Pass to orchestrator: the engine has claims, and an orchestrator runs.
    pub fn can_pass(&self) -> Result<(), &'static str> {
        if !self.engine_inbox() || !self.capabilities.as_ref().is_some_and(|c| c.iter().any(|x| x == "claims")) {
            return Err("This engine is too old to pass items to the orchestrator: restart it (File → Restart…)");
        }
        if self.store.orchestrator.is_empty() {
            return Err("No orchestrator is running: start one (the ◆ Orchestrator row), then pass the item");
        }
        Ok(())
    }

    /// `status_list`'s parameters: with gestures, the done rows too (the
    /// tombstones Home shows dimmed for a day).
    /// With rules, each row's verb and primary action (a user rule's).
    fn status_params(&self) -> serde_json::Value {
        let mut p = if self.gestures() { json!({"include_done": true}) } else { json!({}) };
        if self.has("rules") {
            let mut fields = vec!["rule_id", "verb", "action"];
            if self.has("ci_tests") {
                fields.push("ci_note");
            }
            if self.has("item_capabilities") {
                // Where Delegate and Pass apply (I4h).
                fields.extend(["delegable", "passable"]);
            }
            if self.has("delegate_all") {
                // What Delegate all sends (I4i).
                fields.push("delegates");
            }
            if self.has("owner_approve") {
                // Where Approve (⇧A) applies (R3d).
                fields.push("approvable");
            }
            if self.has(F_ROW_FIELDS) {
                // What to review on that line (I4j).
                fields.push("review_commits");
            }
            p["fields"] = json!(fields);
        }
        p
    }

    /// The opt-in fields `status_list` asks for, for a `status_gesture`
    /// reply to carry too (feature `row_fields_events`).
    pub(crate) fn gesture_fields(&self) -> Option<serde_json::Value> {
        self.has(F_ROW_FIELDS).then(|| self.status_params()["fields"].clone()).filter(|f| !f.is_null())
    }

    /// A row from an event or a gesture's reply. Engines with
    /// `row_fields_events` send the opt-in fields with it; older ones do
    /// not, so the last ones stay while the rule and the state are the same.
    pub(crate) fn put_row(&mut self, mut row: StatusRow) {
        if !self.has(F_ROW_FIELDS)
            && row.verb.is_none()
            && row.rule_id.is_none()
            && let Some(old) = self.status_rows.get(&row.key).filter(|o| o.rule == row.rule && o.state == row.state)
        {
            carry_opt_in(&mut row, old);
        }
        self.status_rows.insert(row.key.clone(), row);
        self.inbox_gen += 1;
    }

    pub(crate) fn fetch_inbox(&mut self) {
        if !self.engine_inbox() {
            return;
        }
        self.conn.request("status_list", self.status_params(), |s, reply| {
            if let Ok(list) = reply.and_then(|v| {
                serde_json::from_value::<StatusList>(v).map_err(|e| lazyagent_proto::ClientError::Decode(e.to_string()))
            }) {
                s.status_counts = list.counts;
                s.presence = list.presence;
                s.orchestrator = list.orchestrator;
                s.orchestrators = list.orchestrators;
                s.github = list.github;
                s.status_rows = list.rows.into_iter().map(|r| (r.key.clone(), r)).collect();
                s.inbox_gen += 1;
                s.inbox_loaded |= 1;
            }
        });
        self.conn.request("actionables_list", json!({}), |s, reply| {
            if let Ok(list) = reply.and_then(|v| {
                serde_json::from_value::<ActionablesList>(v)
                    .map_err(|e| lazyagent_proto::ClientError::Decode(e.to_string()))
            }) {
                s.actionables = list.items.into_iter().map(|i| (i.id.clone(), i)).collect();
                s.inbox_gen += 1;
                s.inbox_loaded |= 2;
                s.import_marks();
            }
        });
        if self.has("rules") {
            self.conn.request("rules_check", json!({}), |s, reply| {
                if let Ok(check) = reply.and_then(|v| {
                    serde_json::from_value::<lazyagent_proto::types::RulesErrors>(v)
                        .map_err(|e| lazyagent_proto::ClientError::Decode(e.to_string()))
                }) {
                    s.rules_errors = check.errors;
                }
            });
        }
        if self.has("decisions") {
            self.conn.request("decisions_list", json!({}), |s, reply| {
                if let Ok(list) = reply.and_then(|v| {
                    serde_json::from_value::<DecisionsList>(v)
                        .map_err(|e| lazyagent_proto::ClientError::Decode(e.to_string()))
                }) {
                    s.decisions = list.decisions.into_iter().map(|d| (d.id.clone(), d)).collect();
                    s.inbox_gen += 1;
                }
            });
        }
    }

    /// Once per repo: the dismissals and snoozes this app kept itself go to
    /// the engine, which keeps them for every client from now on.
    fn import_marks(&mut self) {
        if self.saved.marks_imported {
            return;
        }
        let items: Vec<&Actionable> = self.actionables.values().collect();
        for (id, action, until) in self.saved.marks_to_import(&items, unix_now()) {
            let mut params = json!({"id": id, "action": action});
            if let Some(u) = until {
                params["until"] = json!(u);
            }
            self.conn.notify("actionables_mark", params);
        }
        self.saved.marks_imported = true;
        self.saver.touch();
    }

    /// Rebuilds Home's lines when what they come from changed; delivers the
    /// Round when its time has come; notifies Now items.
    pub fn refresh_home(&mut self, window_focused: bool) {
        let now = unix_now();
        let engine = self.engine_inbox();
        let key = if engine { (true, self.inbox_gen, 0) } else { (false, self.att_gen, self.store.version) };
        if key != self.home_key && (self.seeded || engine) {
            if engine && self.gestures() {
                self.seed_seen(now);
            }
            self.home_key = key;
            let lines = if engine {
                crate::home::engine_lines(&self.status_rows, &self.actionables, &self.decisions, now)
            } else {
                crate::home::fallback_lines(&self.store, &self.attention, &mut self.home_changed, now)
            };
            self.home.update(lines, now);
            self.home.ready = if engine { self.inbox_loaded == 3 } else { self.seeded };
            if engine {
                // A parked work item's items wait with it: no notification.
                let parked = |i: &Actionable| {
                    i.work_item.as_ref().and_then(|k| self.status_rows.get(k)).is_some_and(|r| r.zone == "parked")
                };
                let items: Vec<NowNote> = self
                    .actionables
                    .values()
                    .filter(|i| i.level == "now" && !parked(i))
                    .map(|i| NowNote {
                        occurrence: i.occurrence.clone(),
                        setting: i.kind.clone(),
                        title: format!("{}: {}", i.title, i.label),
                        place: i.worktree_path.clone().unwrap_or_default(),
                        detail: i.detail.clone(),
                    })
                    .collect();
                self.notify_now(items, window_focused);
            }
        }
        self.home.tick(now);
        // A deny whose Undo time is over goes to the agent.
        self.tick_deny(now);
    }

    /// An item the user never looked at (`seen_at` null) is seen now, once:
    /// a first launch shows no dots, only what happens from then on.
    fn seed_seen(&mut self, now: f64) {
        for row in self.status_rows.values_mut() {
            if row.seen_at.is_none() && row.last_event_at.is_some() && self.seen_seeded.insert(row.key.clone()) {
                self.conn.notify("status_seen", json!({"key": row.key, "at": now}));
                row.seen_at = Some(now);
            }
        }
    }

    /// Shows Home; back from a terminal is a cut point (the Round waiting
    /// is delivered).
    pub fn go_home(&mut self) {
        if self.view != View::Home {
            self.view = View::Home;
            self.home.cut(unix_now());
            self.fetch_counts();
        }
    }

    /// "N not started" is a count, not a row: asked for again on the way
    /// back to Home.
    pub fn fetch_counts(&mut self) {
        if !self.engine_inbox() {
            return;
        }
        self.conn.request("status_list", self.status_params(), |s, reply| {
            if let Ok(list) = reply.and_then(|v| {
                serde_json::from_value::<StatusList>(v).map_err(|e| lazyagent_proto::ClientError::Decode(e.to_string()))
            }) {
                s.status_counts = list.counts;
                s.presence = list.presence;
                s.orchestrator = list.orchestrator;
                s.orchestrators = list.orchestrators;
                s.github = list.github;
            }
        });
    }

    /// Leaves Home for a worktree's terminals: what was there is seen.
    pub fn leave_home(&mut self) {
        if self.view == View::Home {
            self.mark_seen();
            self.view = View::Worktrees;
        }
    }

    pub fn mark_seen(&mut self) {
        self.look_from = unix_now();
        self.saved.home_seen = Some(self.look_from);
        self.saver.touch();
    }

    /// The whole UI's zoom, as kept.
    pub fn ui_zoom(&self) -> f32 {
        self.saved.ui_zoom.unwrap_or(1.0).clamp(*UI_ZOOM.start(), *UI_ZOOM.end())
    }

    pub fn touch_saved(&mut self) {
        self.saver.touch();
    }

    /// Collapses the Worktrees sidebar to a rail, or expands it (Ctrl+B).
    pub fn toggle_sidebar(&mut self) {
        self.saved.sidebar_hidden = !self.saved.sidebar_hidden;
        self.touch_saved();
    }

    pub fn dismiss(&mut self, item: &crate::attention::Item) {
        self.saved.marks.dismissed.insert(item.occurrence.clone(), unix_now());
        if item.kind == crate::attention::Kind::Exited {
            self.exits.retain(|e| Some(e) != item.exit.as_ref());
        }
        self.marks_gen += 1;
        self.saver.touch();
    }

    pub fn snooze(&mut self, item: &crate::attention::Item, secs: f64) {
        self.saved.marks.snoozed.insert(item.id.clone(), unix_now() + secs);
        self.marks_gen += 1;
        self.saver.touch();
    }

    /// `send_agent_input` (the engine frames, submits and confirms it).
    pub fn send_reply(&mut self, key: &str, agent_id: &str, text: String) {
        let params = json!({"worktree_path": key, "agent_id": agent_id, "text": text});
        self.conn.request("send_agent_input", params, |s, reply| match reply {
            Ok(v) => s.toast(Severity::Info, crate::attention_view::delivery_text(v)),
            Err(e) => s.toast(Severity::Error, format!("Not sent: {e}")),
        });
    }

    pub fn fetch_pr(&mut self, path: &str, refresh: bool) {
        if !refresh && self.pr_fetched.contains_key(path) {
            return;
        }
        // Marked as asked, so a frame does not ask again while it is in flight.
        self.pr_fetched.entry(path.to_string()).or_insert(true);
        let p = path.to_string();
        self.conn.request(
            "get_pr_info",
            json!({"worktree_path": path, "refresh": refresh}),
            move |s, reply| match reply.ok().and_then(crate::attention_view::pr_result) {
                Some(r) => {
                    s.pr_fetched.insert(p.clone(), r.fetched);
                    if r.fetched {
                        s.store.pr_info.insert(p, r.pr_info);
                        s.store.version += 1;
                    }
                }
                None => {
                    s.pr_fetched.insert(p, false);
                }
            },
        );
    }

    fn fetch_restorable(&mut self) {
        self.conn.request("list_restorable", json!({}), |s, reply| {
            // VALIDATION_ERROR: an engine without a manifest (nothing to offer).
            if let Ok(list) = reply.and_then(|v| {
                serde_json::from_value::<RestorableList>(v)
                    .map_err(|e| lazyagent_proto::ClientError::Decode(e.to_string()))
            }) {
                s.restorable = list.agents;
            }
        });
    }

    pub fn restore(&mut self, all: bool) {
        let params = if all { json!({"env": self.env_json()}) } else { json!({"ids": [], "env": self.env_json()}) };
        self.restore_hidden = true;
        self.conn.request("restore_agents", params, |s, reply| {
            if let Err(e) = reply {
                s.toast(Severity::Error, format!("Restore failed: {e}"));
            }
            s.fetch_restorable();
        });
    }

    pub fn dismiss_restorable(&mut self) {
        self.restore_hidden = true;
        self.conn.request("dismiss_restorable", json!({}), |s, _| s.restorable.clear());
    }
    pub fn pane(&mut self, session_id: &str, kind: PaneKind, ctx: &egui::Context) -> Arc<Pane> {
        let palette = self.theme.palette();
        self.panes
            .entry(session_id.to_string())
            .or_insert_with(|| Pane::new(session_id.to_string(), kind, palette, ctx.clone(), self.pacer.clone()))
            .clone()
    }

    fn drop_pane(&mut self, session_id: &str) {
        if let Some(p) = self.panes.remove(session_id) {
            p.detach();
        }
        self.views.remove(session_id);
        self.shown_at.remove(session_id);
    }

    pub fn handle(&mut self, msg: Msg) {
        match msg {
            Msg::Link(l) => self.link = l,
            Msg::Connected { hello, engine_changed, started } => {
                self.shell_failed.clear();
                if engine_changed {
                    // A new engine process: the old sessions died with the old one.
                    for id in self.panes.keys().cloned().collect::<Vec<_>>() {
                        self.drop_pane(&id);
                    }
                    self.shells.clear();
                    self.shell_requested.clear();
                    // Their "spawn again (resume the last session)" would not
                    // bring those agents back: the restore banner does (Q-U11).
                    self.exits.clear();
                } else {
                    // Same engine: every stream resumes from its last byte.
                    for p in self.panes.values() {
                        let mut i = p.inner.lock().unwrap();
                        i.stream_id = None;
                        i.attaching = false;
                        i.claim_pending = false;
                    }
                }
                self.restore_hidden = false;
                self.fetch_restorable();
                if started {
                    self.toast(
                        Severity::Info,
                        "Started an engine for this repo. Agents keep running when you close the app.",
                    );
                }
                self.notes_reconnected(engine_changed);
                self.capabilities = Some(hello.capabilities);
                self.fetch_inbox();
                self.fetch_hierarchy();
                self.engine_version = Some(hello.engine_version);
                self.engine_detached = hello.detached;
                self.engine_commit = hello.source_commit;
                self.lifecycle_connected();
                self.fetch_prompts_notice();
                self.fetch_review_replies();
            }
            Msg::Seed(state, config) => {
                self.store.seed(*state);
                self.store.config = config;
                self.seeded = true;
                self.after_worktrees_changed();
            }
            Msg::Event(ev) => self.on_event(ev),
            Msg::Apply(f) => f(self),
        }
    }

    fn after_worktrees_changed(&mut self) {
        let paths: Vec<String> = self.store.worktrees.iter().map(|w| w.path.clone()).collect();
        // Poll git/PR for every worktree, as the web host does (Q12).
        self.conn.notify("set_interest", json!({"worktree_paths": paths}));
        let valid = |s: &String| s == ORCHESTRATOR_KEY || s.starts_with("orch:") || paths.contains(s);
        if !self.selected.as_ref().is_some_and(valid) {
            self.selected = self
                .store
                .worktrees
                .iter()
                .find(|w| !w.agents.is_empty())
                .or_else(|| self.store.worktrees.iter().find(|w| w.is_main))
                .or(self.store.worktrees.first())
                .map(|w| w.path.clone());
        }
        let gone: Vec<String> = self.shells.keys().filter(|p| !paths.contains(p)).cloned().collect();
        for p in gone {
            if let Some(id) = self.shells.remove(&p) {
                self.drop_pane(&id);
            }
        }
    }

    fn on_event(&mut self, ev: EngineEvent) {
        // A PR going red is news (toast, notification), not just a badge.
        if let EngineEvent::PrInfoUpdated(p) = &ev {
            let before = self.store.pr_info.get(&p.path).cloned().flatten();
            let was_red = before.as_ref().and_then(store::ci_summary) == Some("fail");
            if let Some(pr) = &p.pr_info
                && !was_red
                && store::ci_summary(pr) == Some("fail")
                && pr.state.eq_ignore_ascii_case("OPEN")
            {
                let text = format!("CI is failing on {} (#{} {})", store::basename(&p.path), pr.number, pr.title);
                self.toast(Severity::Error, text.clone());
                if self.saved.notify_on("ci") {
                    crate::notify::send("CI failing", &text, false);
                }
            }
        }
        self.store.apply(&ev);
        if matches!(
            ev,
            EngineEvent::WorktreesChanged(_) | EngineEvent::StatusUpdated(_) | EngineEvent::StatusRemoved(_)
        ) {
            self.hierarchy_dirty = true;
        }
        match ev {
            EngineEvent::WorktreesChanged(_) => self.after_worktrees_changed(),
            EngineEvent::AgentSpawned(s) if s.kind != "shell" => {
                self.earlier_changed_in(&s.worktree_path);
                let ours = self.focus_session.as_deref() == Some(s.session_id.as_str());
                if ours || !self.tabs.contains_key(&s.worktree_path) {
                    self.tabs.insert(s.worktree_path.clone(), s.agent_id.clone());
                }
                if ours {
                    self.focus_session = None;
                    self.selected = Some(s.worktree_path.clone());
                    self.focus_request = Some(Focus::Agent);
                }
            }
            EngineEvent::AgentExited(e) => {
                let name = self.place_name(&e.worktree_path);
                if e.stopped != Some(true) {
                    let label = self
                        .store
                        .agents(&e.worktree_path)
                        .iter()
                        .find(|a| a.agent_id == e.agent_id)
                        .map(store::agent_label)
                        .unwrap_or_else(|| format!("Agent {}", e.agent_id));
                    self.exits.push(crate::attention::Exit {
                        key: e.worktree_path.clone(),
                        agent_id: e.agent_id.clone(),
                        label,
                        exit_code: e.exit_code,
                        at: unix_now(),
                    });
                    if self.exits.len() > 50 {
                        self.exits.remove(0);
                    }
                    let code = e.exit_code.map(|c| format!(" (exit code {c})")).unwrap_or_default();
                    self.toast(Severity::Warning, format!("Agent {} in {name} exited{code}", e.agent_id));
                }
                self.drop_pane(&e.session_id);
                if self.tabs.get(&e.worktree_path) == Some(&e.agent_id) {
                    let next = self.store.agents(&e.worktree_path).first().map(|a| a.agent_id.clone());
                    match next {
                        Some(n) => self.tabs.insert(e.worktree_path.clone(), n),
                        None => self.tabs.remove(&e.worktree_path),
                    };
                }
            }
            EngineEvent::EngineNotice(n) => {
                let sev = match n.severity.as_str() {
                    "error" => Severity::Error,
                    "warning" => Severity::Warning,
                    _ => Severity::Info,
                };
                self.toast(sev, n.message);
            }
            EngineEvent::EngineShutdown(s) => {
                self.toast(Severity::Warning, format!("The engine is shutting down ({}).", s.reason));
            }
            EngineEvent::JobStarted(j) => {
                self.jobs.push(Job {
                    id: j.job_id,
                    title: j.title,
                    command: j.command,
                    output: String::new(),
                    finished: None,
                });
                if self.jobs.len() > 20 {
                    self.jobs.remove(0);
                }
                self.jobs_open = true;
            }
            EngineEvent::JobOutput(o) => {
                if let Some(j) = self.jobs.iter_mut().find(|j| j.id == o.job_id) {
                    j.output.push_str(&o.text);
                    // Keep the tail: a job log is for the last lines.
                    if j.output.len() > 256 * 1024 {
                        let cut = j.output.len() - 192 * 1024;
                        let cut = (cut..j.output.len()).find(|i| j.output.is_char_boundary(*i)).unwrap_or(cut);
                        j.output.drain(..cut);
                    }
                }
            }
            EngineEvent::JobFinished(f) => {
                if let Some(j) = self.jobs.iter_mut().find(|j| j.id == f.job_id) {
                    j.finished = Some(f.exit_code);
                    let title = j.title.clone();
                    // A job that worked shows it in its drawer; only failures toast.
                    match f.exit_code {
                        Some(0) => {}
                        Some(c) => {
                            self.toast(Severity::Error, format!("{title}: failed (exit code {c}); see the job log"))
                        }
                        None => self.toast(Severity::Error, format!("{title}: killed")),
                    }
                }
            }
            EngineEvent::EngineRestored(r) => {
                // Restored agents show up in the list; only failures toast.
                for f in &r.failed {
                    self.toast(Severity::Error, format!("Could not restore {}: {}", f.id, f.reason));
                }
                self.fetch_restorable();
            }
            // An offered agent started again here (or was dismissed): the
            // banner follows without a fetch.
            EngineEvent::RestorableChanged(list) => {
                self.restorable = list.agents;
                self.earlier_changed();
            }
            EngineEvent::NotesUpdated(u) => self.on_notes_updated(&u),
            EngineEvent::NotesRemoved(r) => self.on_notes_removed(&r),
            EngineEvent::ReviewReplied(r) => self.on_review_replied(&r, true),
            EngineEvent::StatusUpdated(u) => self.put_row(u.row),
            EngineEvent::StatusRemoved(r) => {
                self.status_rows.remove(&r.key);
                self.inbox_gen += 1;
            }
            EngineEvent::ActionableCreated(a) | EngineEvent::ActionableUpdated(a) => {
                self.actionables.insert(a.item.id.clone(), a.item);
                self.inbox_gen += 1;
            }
            EngineEvent::ActionableResolved(r) => {
                self.actionables.remove(&r.id);
                self.inbox_gen += 1;
            }
            EngineEvent::StatusTimeline(t) => {
                if let Some(view) = self.decision.as_mut().filter(|v| v.key == t.key) {
                    view.timeline.push(t.entry.clone());
                }
                if let Some(open) = self.timelines.get_mut(&t.key) {
                    open.entries.push(t.entry);
                }
            }
            EngineEvent::DecisionExplain(r) => self.on_explain(r.explain),
            EngineEvent::RulesErrors(r) => self.rules_errors = r.errors,
            EngineEvent::GithubUpdated(g) => self.github = Some(g),
            EngineEvent::HierarchyChanged(c) => {
                self.fetch_hierarchy();
                if c.change == "retired" {
                    // Home's strip lists the active orchestrators.
                    self.fetch_inbox();
                }
            }
            EngineEvent::DecisionCreated(d) | EngineEvent::DecisionResolved(d) => {
                self.decisions.insert(d.decision.id.clone(), d.decision);
                self.inbox_gen += 1;
            }
            _ => {}
        }
    }

    pub fn place_name(&self, path: &str) -> String {
        if path == ORCHESTRATOR_KEY { "the orchestrator".into() } else { store::basename(path).to_string() }
    }

    fn selected_worktree(&self) -> Option<&Worktree> {
        self.selected.as_deref().and_then(|p| self.store.worktree(p))
    }

    /// Moves the sidebar selection by `delta` rows (orchestrator first).
    fn move_selection(&mut self, delta: i32) {
        let mut rows: Vec<String> = vec![ORCHESTRATOR_KEY.to_string()];
        rows.extend(self.store.worktrees.iter().map(|w| w.path.clone()));
        let at = self.selected.as_ref().and_then(|s| rows.iter().position(|r| r == s)).unwrap_or(0) as i32;
        let next = (at + delta).clamp(0, rows.len() as i32 - 1) as usize;
        self.selected = Some(rows[next].clone());
    }

    fn cycle_tab(&mut self, delta: i32) {
        let Some(path) = self.selected.clone() else { return };
        let agents = self.store.agents(&path);
        if agents.is_empty() {
            return;
        }
        let at = self.tabs.get(&path).and_then(|t| agents.iter().position(|a| &a.agent_id == t)).unwrap_or(0) as i32;
        let next = (at + delta).rem_euclid(agents.len() as i32) as usize;
        let id = agents[next].agent_id.clone();
        self.tabs.insert(path, id);
        self.focus_request = Some(Focus::Agent);
    }

    pub fn spawn_agent(&mut self, worktree: Option<String>) {
        // No mode: the configured one, else the CLI's own default.
        let mut params = json!({"default_permission_mode": "cli", "env": self.env_map()});
        match &worktree {
            Some(p) => params["worktree_path"] = json!(p),
            None => params["kind"] = json!("orchestrator"),
        }
        let target = worktree.unwrap_or_default();
        self.conn.request("spawn_agent", params, move |s, reply| match reply {
            Ok(v) => s.spawned(&target, &v),
            Err(e) => s.toast(Severity::Error, format!("Could not spawn an agent: {e}")),
        });
    }

    fn ensure_shell(&mut self, path: &str) {
        if self.link != Link::Connected
            || self.shells.contains_key(path)
            || self.shell_failed.contains(path)
            || !self.shell_requested.insert(path.to_string())
        {
            return;
        }
        let p = path.to_string();
        self.conn.request("open_shell", json!({"worktree_path": path, "env": self.env_map()}), move |s, reply| {
            s.shell_requested.remove(&p);
            match reply.and_then(|v| {
                serde_json::from_value::<OpenShellResult>(v)
                    .map_err(|e| lazyagent_proto::ClientError::Decode(e.to_string()))
            }) {
                Ok(r) => {
                    s.shells.insert(p, r.session_id);
                }
                Err(e) => {
                    s.shell_failed.insert(p);
                    s.toast(Severity::Error, format!("Could not open the shell: {e}"));
                }
            }
        });
    }

    /// Attach what is shown; keep the few most recently hidden streams
    /// (P7), detach the rest.
    fn stream_policy(&mut self) {
        let now = Instant::now();
        let client = self.conn.client();
        let mut hidden: Vec<(Instant, String)> = vec![];
        for (id, pane) in &self.panes {
            if pane.visible.load(Ordering::Relaxed) {
                self.shown_at.insert(id.clone(), now);
                if let Some(c) = &client {
                    pane.attach(c);
                }
            } else if pane.attached() {
                hidden.push((self.shown_at.get(id).copied().unwrap_or(now), id.clone()));
            }
        }
        hidden.sort_by_key(|h| std::cmp::Reverse(h.0));
        for (rank, (at, id)) in hidden.into_iter().enumerate() {
            if rank >= KEEP_HIDDEN || now.duration_since(at) > HIDDEN_DETACH_AFTER {
                self.panes[&id].detach();
            }
        }
    }
}

/// The UI zoom's range; it moves by tenths.
pub const UI_ZOOM: std::ops::RangeInclusive<f32> = 0.75..=2.0;

/// Ctrl+Shift with = / − / 0, taken from this frame's keys: the UI's zoom
/// after them, None when none was pressed. The place of the key on the
/// keyboard counts for 0: where Shift+0 types "=", it still resets.
fn ui_zoom_keys(input: &mut egui::InputState, zoom: f32) -> Option<f32> {
    let mut out = None;
    input.events.retain(|e| {
        let egui::Event::Key { key, physical_key, pressed: true, modifiers, .. } = e else { return true };
        if !modifiers.matches_exact(Modifiers::CTRL | Modifiers::SHIFT) {
            return true;
        }
        let tenths = out.unwrap_or(zoom) * 10.0;
        let next = match key {
            _ if *key == Key::Num0 || *physical_key == Some(Key::Num0) => 1.0,
            Key::Equals | Key::Plus => ((tenths + 0.01).floor() + 1.0) / 10.0,
            Key::Minus => ((tenths - 0.01).ceil() - 1.0) / 10.0,
            _ => return true,
        };
        out = Some(next.clamp(*UI_ZOOM.start(), *UI_ZOOM.end()));
        false
    });
    out
}

pub struct App {
    pub state: State,
    rx: Receiver<Msg>,
    hook: Option<Box<dyn FrameHook>>,
    sidebar_id: Id,
    pub(crate) title: String,
    fonts_set: bool,
}

impl App {
    pub fn new(state: State, rx: Receiver<Msg>, hook: Option<Box<dyn FrameHook>>) -> App {
        App { state, rx, hook, sidebar_id: Id::unique("lazyagent-sidebar"), title: String::new(), fonts_set: false }
    }

    fn global_keys(&mut self, ctx: &egui::Context) {
        let s = &mut self.state;
        let take = |mods: Modifiers, key: Key| ctx.input_mut(|i| i.consume_shortcut(&KeyboardShortcut::new(mods, key)));
        // Ctrl+D is EOF inside a terminal: there, Ctrl+Shift+D (Q6).
        if take(Modifiers::CTRL | Modifiers::SHIFT, Key::D)
            || (!s.terminal_focused && !ctx.text_edit_focused() && take(Modifiers::CTRL, Key::D))
        {
            s.leave_home();
            s.toggle_diff();
        }
        if take(Modifiers::CTRL, Key::Period) {
            s.pr_panel = !s.pr_panel;
        }
        // Ctrl+B moves back a character in a shell: there, Ctrl+Shift+B.
        if take(Modifiers::CTRL | Modifiers::SHIFT, Key::B)
            || (!s.terminal_focused && !ctx.text_edit_focused() && take(Modifiers::CTRL, Key::B))
        {
            s.toggle_sidebar();
        }
        if take(Modifiers::CTRL, Key::K) {
            if s.saved.sidebar_hidden {
                s.toggle_sidebar();
            }
            s.leave_home();
            s.focus_request = Some(Focus::Sidebar);
        }
        // Ctrl+J / Ctrl+L go to the terminal when it already has the keyboard
        // (newline in Claude Code, clear in a shell).
        if (s.focus != Focus::Agent || s.view == View::Home) && take(Modifiers::CTRL, Key::J) {
            s.leave_home();
            s.focus_request = Some(Focus::Agent);
        }
        if (s.focus != Focus::Shell || s.view == View::Home) && take(Modifiers::CTRL, Key::L) {
            s.leave_home();
            if let Some(p) = s.selected.clone().filter(|p| p != ORCHESTRATOR_KEY) {
                s.shell_shown.insert(p);
            }
            s.focus_request = Some(Focus::Shell);
        }
        if take(Modifiers::ALT, Key::CloseBracket) || take(Modifiers::ALT, Key::N) {
            s.cycle_tab(1);
        }
        if take(Modifiers::ALT, Key::OpenBracket) || take(Modifiers::ALT, Key::P) {
            s.cycle_tab(-1);
        }
        // Before the terminal's font: a shortcut without Shift also takes Shift.
        if let Some(zoom) = ctx.input_mut(|i| ui_zoom_keys(i, s.ui_zoom())) {
            s.saved.ui_zoom = (zoom != 1.0).then_some(zoom);
            s.touch_saved();
            ctx.set_zoom_factor(zoom);
        }
        let zoom = |s: &mut State, size: f32| {
            s.font_size = size.clamp(7.0, 40.0);
            s.atlas = None;
        };
        if take(Modifiers::CTRL, Key::Equals) || take(Modifiers::CTRL, Key::Plus) {
            zoom(s, s.font_size + 1.0);
        }
        if take(Modifiers::CTRL, Key::Minus) {
            zoom(s, s.font_size - 1.0);
        }
        if take(Modifiers::CTRL, Key::Num0) {
            zoom(s, fonts::font_size());
        }
        if take(Modifiers::ALT, Key::G)
            && let Some(p) = s.selected.clone().filter(|p| p != ORCHESTRATOR_KEY)
        {
            s.conn.notify("refresh_git_status", json!({"paths": [p]}));
        }
        // Single letters belong to a terminal that has the keyboard, and to
        // text fields; otherwise they are the TUI's action keys.
        let outside = s.dialog.is_none()
            && s.new_orch.is_none()
            && s.move_dialog.is_none()
            && s.retire_dialog.is_none()
            && s.ask.is_none()
            && !s.prompts.open
            && !s.settings.open
            && !s.terminal_focused
            && !ctx.text_edit_focused();
        let g_recent = s.pending_g.is_some_and(|t| t.elapsed() < Duration::from_secs(1));
        // The page, from anywhere (a terminal does not need F1).
        if s.dialog.is_none() && take(Modifiers::NONE, Key::F1) {
            s.open_guide("overview");
        }
        if outside {
            use crate::dialogs::Kind;
            let home = s.view == View::Home;
            let in_diff = s.view == View::Worktrees && s.diff_open && s.diff.is_some();
            if s.view == View::Guide && s.guide_key(&take) {
                // The page's own keys (how_it_works.rs).
            } else if home && s.home_key(&take) {
                // Home's own keys (home_view.rs).
            } else if s.hierarchy.as_ref().is_some_and(|l| l.enabled) && take(Modifiers::SHIFT, Key::N) {
                // A part when a project's header is selected (real or pseudo).
                let parent = s
                    .selected
                    .as_deref()
                    .and_then(crate::sidebar_cards::orch_of_key)
                    .and_then(|id| s.orch_node(id))
                    .filter(|n| n.level == "project")
                    .map(|n| n.id.clone());
                s.open_new_orch(parent);
            } else if !home && s.cards_on() && take(Modifiers::NONE, Key::M) {
                // Move the selected worktree's item, or the selected part.
                s.open_move_selected();
            } else if take(Modifiers::NONE, Key::S) {
                s.open_dialog(Kind::Spawn);
            } else if !home && take(Modifiers::NONE, Key::X) {
                s.open_dialog(Kind::Stop);
            } else if take(Modifiers::NONE, Key::C) {
                s.open_dialog(Kind::Create);
            } else if !home && take(Modifiers::NONE, Key::D) {
                s.open_dialog(Kind::Remove);
            } else if take(Modifiers::SHIFT, Key::R) {
                s.restore(true);
            } else if g_recent && (take(Modifiers::NONE, Key::H) || take(Modifiers::NONE, Key::A)) {
                s.pending_g = None;
                s.go_home();
            } else if g_recent && take(Modifiers::NONE, Key::W) {
                s.pending_g = None;
                s.leave_home();
            } else if take(Modifiers::NONE, Key::G) {
                // Its second key may arrive in the same frame.
                if take(Modifiers::NONE, Key::H) || take(Modifiers::NONE, Key::A) {
                    s.go_home();
                } else if take(Modifiers::NONE, Key::W) {
                    s.leave_home();
                } else {
                    s.pending_g = Some(Instant::now());
                }
            } else if take(Modifiers::NONE, Key::R) {
                s.conn.notify("refresh_worktrees", json!({}));
            } else if s.view == View::Worktrees && take(Modifiers::NONE, Key::N) {
                s.toggle_notes();
            } else if in_diff && take(Modifiers::NONE, Key::F) {
                s.toggle_diff_files();
            } else if in_diff && take(Modifiers::NONE, Key::CloseBracket) {
                s.step_file(1);
            } else if in_diff && take(Modifiers::NONE, Key::OpenBracket) {
                s.step_file(-1);
            } else if in_diff && take(Modifiers::ALT, Key::Z) {
                s.toggle_wrap();
            } else if take(Modifiers::SHIFT, Key::Questionmark) || take(Modifiers::NONE, Key::Questionmark) {
                s.open_dialog(Kind::Help);
            }
        }
        if s.focus == Focus::Sidebar && ctx.memory(|m| m.has_focus(self.sidebar_id)) && s.cards_on() {
            if s.new_orch.is_none() && s.move_dialog.is_none() && s.retire_dialog.is_none() && s.dialog.is_none() {
                s.card_keys(&take);
            }
        } else if s.focus == Focus::Sidebar && ctx.memory(|m| m.has_focus(self.sidebar_id)) {
            if take(Modifiers::NONE, Key::J) || take(Modifiers::NONE, Key::ArrowDown) {
                s.move_selection(1);
            }
            if take(Modifiers::NONE, Key::K) || take(Modifiers::NONE, Key::ArrowUp) {
                s.move_selection(-1);
            }
            if take(Modifiers::NONE, Key::Enter) {
                s.focus_request = Some(Focus::Agent);
            }
        }
    }

    /// File / View / Agents / Help; the "update available" chip at the right.
    fn menu_bar(&mut self, ui: &mut Ui) {
        use crate::dialogs::Kind;
        let s = &mut self.state;
        let t = s.theme;
        egui::MenuBar::new().ui(ui, |ui| {
            ui.menu_button("File", |ui| {
                if ui.button("New agent…  (s)").clicked() {
                    s.open_dialog(Kind::Spawn);
                }
                if ui.button("New worktree…  (c)").clicked() {
                    s.open_dialog(Kind::Create);
                }
                ui.separator();
                if ui
                    .add_enabled(s.has(crate::settings_view::FEATURE), egui::Button::new("Settings…"))
                    .on_disabled_hover_text("This engine is too old: restart it (File → Restart…)")
                    .clicked()
                {
                    s.open_settings();
                }
                ui.separator();
                if ui.button("Restart…").clicked() {
                    s.open_restart();
                }
                if ui.button("Quit").clicked() {
                    ui.ctx().send_viewport_cmd(egui::ViewportCommand::Close);
                }
            });
            ui.menu_button("View", |ui| {
                if ui.selectable_label(s.view == View::Home, "Home  (g h)").clicked() {
                    s.go_home();
                }
                if ui.selectable_label(s.view == View::Worktrees, "Worktrees  (g w)").clicked() {
                    s.leave_home();
                }
                ui.separator();
                let worktree = s.selected.as_deref().is_some_and(|p| p != ORCHESTRATOR_KEY);
                if s.notes_supported() && ui.selectable_label(s.notes_open, "Notes panel  (n)").clicked() {
                    s.toggle_notes();
                }
                if ui.add_enabled(worktree, egui::Button::selectable(s.pr_panel, "PR panel  (Ctrl+.)")).clicked() {
                    s.pr_panel = !s.pr_panel;
                }
                if ui.add_enabled(worktree, egui::Button::selectable(s.diff_open, "Diff  (Ctrl+D)")).clicked() {
                    s.leave_home();
                    s.toggle_diff();
                }
                ui.separator();
                if ui.selectable_label(!s.saved.sidebar_hidden, "Worktrees sidebar  (Ctrl+B)").clicked() {
                    s.toggle_sidebar();
                }
                let in_diff = s.view == View::Worktrees && s.diff_open;
                if ui
                    .add_enabled(in_diff, egui::Button::selectable(!s.saved.diff_files_hidden, "Diff file list  (f)"))
                    .clicked()
                {
                    s.toggle_diff_files();
                }
                if ui
                    .add_enabled(in_diff, egui::Button::selectable(!s.saved.diff_nowrap, "Wrap diff lines  (Alt+Z)"))
                    .clicked()
                {
                    s.toggle_wrap();
                }
                ui.separator();
                if ui.button("Light / dark theme").clicked() {
                    s.toggle_theme(ui.ctx());
                }
            });
            ui.menu_button("Agents", |ui| {
                let n = s.restorable.len();
                if ui.add_enabled(n > 0, egui::Button::new(format!("Restore agents ({n})  (R)"))).clicked() {
                    s.restore(true);
                }
                if ui.button("Stop the selected agent…  (x)").clicked() {
                    s.open_dialog(Kind::Stop);
                }
                ui.separator();
                let prompts = s.has(crate::prompts_view::FEATURE);
                if ui
                    .add_enabled(prompts, egui::Button::new("Prompts…"))
                    .on_disabled_hover_text("This engine is too old: restart it (File → Restart…)")
                    .clicked()
                {
                    s.open_prompts();
                }
            });
            ui.menu_button("Help", |ui| {
                if ui.button("Check for updates…").clicked() {
                    s.check_updates(false);
                }
                let mut auto = !s.saved.update_check_off;
                if ui.checkbox(&mut auto, "Check automatically").changed() {
                    s.saved.update_check_off = !auto;
                    s.saver.touch();
                }
                ui.separator();
                if ui.button("How lazyagent works  (F1)").clicked() {
                    s.open_guide("overview");
                }
                if ui.button("Keyboard shortcuts  (?)").clicked() {
                    s.open_dialog(Kind::Help);
                }
                if ui.button("About lazyagent").clicked() {
                    s.life.sheet = Some(crate::lifecycle::Sheet::About);
                }
            });
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                if let Some(text) = s.prompts.notice.clone()
                    && ui
                        .button(RichText::new("Prompts outdated").small().color(t.yellow))
                        .on_hover_text(format!("{text} (or Agents → Prompts…)"))
                        .clicked()
                {
                    s.open_prompts();
                }
                if s.life.info.as_ref().is_some_and(|i| i.actionable())
                    && ui
                        .button(RichText::new("Update available").small().color(t.accent))
                        .on_hover_text("Help → Check for updates")
                        .clicked()
                {
                    s.life.sheet = Some(crate::lifecycle::Sheet::Update);
                }
            });
        });
    }

    fn top_bar(&mut self, ui: &mut Ui) {
        let s = &mut self.state;
        let t = s.theme;
        ui.horizontal_centered(|ui| {
            ui.label(RichText::new("lazyagent").strong().color(t.accent));
            let home = std::env::var("HOME").unwrap_or_default();
            let root = s.conn.root.clone();
            let full =
                if !home.is_empty() && root.starts_with(&home) { format!("~{}", &root[home.len()..]) } else { root };
            // The repo's name; the path on hover (a long one pushed the engine pill away).
            ui.label(RichText::new(store::basename(&s.conn.root)).color(t.text).monospace()).on_hover_text(full);
            // The engine only when something is wrong with it.
            let trouble = match &s.link {
                Link::Connected => None,
                Link::Connecting(m) | Link::Reconnecting(m) => Some((m.clone(), t.yellow)),
                Link::Stopped => Some(("stopped".to_string(), t.red)),
                Link::Failed(_) => Some(("no engine".to_string(), t.red)),
            };
            if let Some((text, color)) = trouble {
                egui::Frame::new()
                    .stroke(Stroke::new(1.0, color))
                    .corner_radius(CornerRadius::same(9))
                    .inner_margin(egui::Margin::symmetric(8, 1))
                    .show(ui, |ui| {
                        ui.label(RichText::new(format!("engine ● {text}")).small().color(color));
                    });
            }
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                let icon = "◐";
                if ui.button(icon).on_hover_text("Light / dark theme").clicked() {
                    s.toggle_theme(ui.ctx());
                }
                ui.menu_button("Notifications ▾", |ui| {
                    ui.label(RichText::new("Notify me (while the window is in the background) when an agent…").small());
                    // Only Now items notify (Q-B10).
                    for (key, label) in
                        crate::attention::SETTINGS.iter().filter(|(k, _)| matches!(*k, "approval" | "question"))
                    {
                        let mut on = s.saved.notify_on(key);
                        if ui.checkbox(&mut on, *label).changed() {
                            s.saved.notify.insert(key.to_string(), on);
                            s.saver.touch();
                        }
                    }
                });
                if s.first_responder() {
                    // Stays open while ticking boxes; read again each time it
                    // opens (the file may have changed).
                    let config = egui::containers::menu::MenuConfig::new()
                        .close_behavior(egui::PopupCloseBehavior::CloseOnClickOutside);
                    let (button, _) = egui::containers::menu::MenuButton::new("Auto-delegation ▾")
                        .config(config)
                        .ui(ui, |ui| crate::home_view::auto_delegation_menu(ui, s));
                    if button.clicked() {
                        s.inbox_config = None;
                        s.fetch_inbox_config();
                    }
                }
                ui.add_space(12.0);
                if ui.selectable_label(s.view == View::Worktrees, "Worktrees").on_hover_text("g w").clicked() {
                    s.leave_home();
                }
                let (now, round) = s.home.counts();
                let home = match (now, round) {
                    (0, 0) => "Home".to_string(),
                    (0, r) => format!("Home · {r} round"),
                    (n, 0) => format!("Home · ● {n} now"),
                    (n, r) => format!("Home · ● {n} now · {r} round"),
                };
                let color = if now > 0 { t.yellow } else { t.text };
                if ui
                    .selectable_label(s.view == View::Home, RichText::new(home).color(color))
                    .on_hover_text("g h")
                    .clicked()
                {
                    s.go_home();
                }
            });
        });
    }

    fn sidebar(&mut self, ui: &mut Ui) {
        let sidebar_id = self.sidebar_id;
        let s = &mut self.state;
        let t = s.theme;
        let focus_here = s.focus_request == Some(Focus::Sidebar);
        let area = ui.interact(ui.max_rect(), sidebar_id, Sense::focusable_noninteractive());
        if focus_here {
            area.request_focus();
            s.focus = Focus::Sidebar;
            s.focus_request = None;
        }
        // Otherwise egui moves the focus on ↑/↓ to the nearest focusable
        // widget that way (a row below the middle of a long list) and j/k/↑/↓
        // stop after one row.
        // Cards take Tab too (between cards).
        let arrows = egui::EventFilter {
            vertical_arrows: true,
            horizontal_arrows: true,
            tab: s.cards_on(),
            ..Default::default()
        };
        ui.memory_mut(|m| m.set_focus_lock_filter(sidebar_id, arrows));
        ui.add_space(6.0);
        let cards = s.cards_on();
        ui.horizontal(|ui| {
            ui.label(RichText::new(if cards { "Orchestrators" } else { "Worktrees" }).strong());
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                if ui.button("«").on_hover_text("Collapse the sidebar (Ctrl+B)").clicked() {
                    s.toggle_sidebar();
                }
                if ui.button("↻").on_hover_text("Refresh the worktree list (r)").clicked() {
                    s.conn.notify("refresh_worktrees", json!({}));
                }
                if ui.button("+ New").on_hover_text("Create a worktree (c)").clicked() {
                    s.open_dialog(crate::dialogs::Kind::Create);
                }
                if ui.button("?").on_hover_text("Keys").clicked() {
                    s.open_dialog(crate::dialogs::Kind::Help);
                }
            });
        });
        ui.separator();
        if cards {
            egui::ScrollArea::vertical().auto_shrink([false, false]).show(ui, |ui| {
                ui.add_space(4.0);
                crate::sidebar_cards::draw(ui, s);
            });
            return;
        }
        let mut clicked: Option<(String, Option<String>)> = None;
        let new_project = s.hierarchy.as_ref().is_some_and(|l| l.enabled);
        egui::ScrollArea::vertical().auto_shrink([false, false]).show(ui, |ui| {
            let selected = s.selected.clone();
            // Orchestrator.
            let orch_selected = selected.as_deref() == Some(ORCHESTRATOR_KEY);
            let resp = row(ui, orch_selected, &t, |ui| {
                ui.label(RichText::new("◆ Orchestrator").strong().color(t.accent));
                for a in &s.store.orchestrator {
                    agent_line(ui, &t, &store::agent_label(a), &a.status, false);
                }
            });
            if resp.clicked() {
                clicked = Some((ORCHESTRATOR_KEY.to_string(), None));
            }
            for w in &s.store.worktrees {
                let is_sel = selected.as_deref() == Some(w.path.as_str());
                let active_tab = s.tabs.get(&w.path);
                let resp = row(ui, is_sel, &t, |ui| {
                    ui.horizontal(|ui| {
                        ui.add(egui::Label::new(RichText::new(store::basename(&w.path)).strong()).truncate());
                        let branch =
                            w.branch.clone().unwrap_or_else(|| format!("detached {}", &w.head[..w.head.len().min(7)]));
                        // A long name takes the line: no room, no branch.
                        if ui.available_width() > 24.0 {
                            ui.add(egui::Label::new(RichText::new(branch).color(t.cyan).small()).truncate());
                        }
                    });
                    ui.horizontal(|ui| {
                        ui.spacing_mut().item_spacing.x = 6.0;
                        let g = w.git_status.unwrap_or_default();
                        if w.git_status.is_none() {
                            ui.label(RichText::new("…").small().color(t.muted));
                        } else if g.dirty_count == 0 && g.ahead == 0 && g.behind == 0 {
                            ui.label(RichText::new("clean").small().color(t.muted));
                        }
                        if g.dirty_count > 0 {
                            ui.label(RichText::new(format!("●{}", g.dirty_count)).small().color(t.yellow));
                        }
                        if g.ahead > 0 {
                            ui.label(RichText::new(format!("↑{}", g.ahead)).small().color(t.green));
                        }
                        if g.behind > 0 {
                            ui.label(RichText::new(format!("↓{}", g.behind)).small().color(t.red));
                        }
                        if let Some(Some(pr)) = s.store.pr_info.get(&w.path) {
                            let (color, state) = match pr.state.as_str() {
                                "MERGED" => (t.purple, " merged"),
                                "CLOSED" => (t.muted, " closed"),
                                _ => (t.green, ""),
                            };
                            ui.label(RichText::new(format!("#{}{state}", pr.number)).small().color(color));
                            if let Some(ci) = store::ci_summary(pr) {
                                let (c, txt) = match ci {
                                    "fail" => (t.red, "CI ✖"),
                                    "pending" => (t.yellow, "CI …"),
                                    _ => (t.green, "CI ✔"),
                                };
                                ui.label(RichText::new(txt).small().color(c));
                            }
                        }
                    });
                    for a in &w.agents {
                        let active = is_sel && active_tab == Some(&a.agent_id);
                        let r = agent_line(ui, &t, &store::agent_label(a), &a.status, active);
                        if r.clicked() {
                            clicked = Some((w.path.clone(), Some(a.agent_id.clone())));
                        }
                    }
                });
                if resp.clicked() && clicked.is_none() {
                    clicked = Some((w.path.clone(), None));
                }
            }
            // The hierarchy on, with main only: the way to the first project.
            if new_project {
                ui.add_space(4.0);
                if ui
                    .add(egui::Button::new("+ New project…").frame(false))
                    .on_hover_text("A project orchestrator  (⇧N)")
                    .clicked()
                {
                    s.open_new_orch(None);
                }
            }
        });
        if let Some((path, agent)) = clicked {
            s.leave_home();
            s.selected = Some(path.clone());
            match agent {
                Some(a) => {
                    s.tabs.insert(path, a);
                    s.focus_request = Some(Focus::Agent);
                }
                None => {
                    s.focus_request = Some(Focus::Sidebar);
                }
            }
        }
    }

    /// The collapsed sidebar: a button that expands it, and the whole rail
    /// does too.
    fn sidebar_rail(&mut self, ui: &mut Ui) {
        let s = &mut self.state;
        let rail = ui.interact(ui.max_rect(), Id::unique("sidebar-rail"), Sense::click());
        ui.add_space(6.0);
        let expand = ui.vertical_centered(|ui| ui.button("»").on_hover_text("Expand the Worktrees sidebar (Ctrl+B)"));
        if expand.inner.clicked() || rail.clicked() {
            s.toggle_sidebar();
        }
    }

    fn footer(&mut self, ui: &mut Ui) {
        let s = &self.state;
        ui.horizontal(|ui| {
            ui.label(
                RichText::new(format!("{} worktrees · {} agents", s.store.worktrees.len(), s.store.agent_count()))
                    .small()
                    .color(s.theme.muted),
            );
        });
    }

    fn center(&mut self, ui: &mut Ui, ctx: &egui::Context) {
        let t = self.state.theme;
        if !self.state.seeded {
            self.link_overlay(ui);
            return;
        }
        let Some(selected) = self.state.selected.clone() else {
            ui.centered_and_justified(|ui| ui.label(RichText::new("No worktree").color(t.muted)));
            return;
        };
        let orchestrator = selected == ORCHESTRATOR_KEY;
        self.link_banner(ui);
        self.restore_banner(ui);
        if let Some(id) = selected.strip_prefix("orch:") {
            if crate::sidebar_cards::orch_page(ui, &mut self.state, id) {
                self.orch_terminal(ui, ctx, &store::orch_session_key(id));
            }
            return;
        }
        // Header: the buttons first, right to left, so the names truncate
        // into what they leave instead of running under them.
        ui.add_space(4.0);
        fixed_row(ui, |ui| {
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                if !orchestrator {
                    let shown = self.state.shell_shown.contains(&selected);
                    if ui
                        .button(if shown { "Shell ▾" } else { "Shell ▸" })
                        .on_hover_text("Show or hide the shell (Ctrl+L)")
                        .clicked()
                    {
                        if shown {
                            self.state.shell_shown.remove(&selected);
                        } else {
                            self.state.shell_shown.insert(selected.clone());
                        }
                    }
                }
                if self.state.notes_supported()
                    && ui
                        .selectable_label(self.state.notes_open, "Notes")
                        .on_hover_text("The active agent's session notes (n outside a terminal)")
                        .clicked()
                {
                    self.state.toggle_notes();
                }
                if !orchestrator
                    && ui.selectable_label(self.state.pr_panel, "PR").on_hover_text("PR and CI (Ctrl+.)").clicked()
                {
                    self.state.pr_panel = !self.state.pr_panel;
                }
                if !orchestrator
                    && ui
                        .selectable_label(self.state.diff_open, "Diff")
                        .on_hover_text("The worktree's changes (Ctrl+D outside a terminal, Ctrl+Shift+D)")
                        .clicked()
                {
                    self.state.toggle_diff();
                }
                if ui.button("+ Agent").on_hover_text("Spawn an agent here (s)").clicked() {
                    self.state.open_dialog(crate::dialogs::Kind::Spawn);
                }
                if !orchestrator {
                    if ui.button("Remove").on_hover_text("Remove this worktree (d)").clicked() {
                        self.state.open_dialog(crate::dialogs::Kind::Remove);
                    }
                    if !self.state.store.agents(&selected).is_empty()
                        && ui.button("Stop").on_hover_text("Stop the agent of the active tab (x)").clicked()
                    {
                        self.state.open_dialog(crate::dialogs::Kind::Stop);
                    }
                }
                ui.with_layout(Layout::left_to_right(Align::Center), |ui| {
                    if orchestrator {
                        ui.label(RichText::new("Orchestrator").strong().size(15.0).color(t.accent));
                    } else if let Some(w) = self.state.selected_worktree() {
                        ui.add(
                            egui::Label::new(RichText::new(store::basename(&w.path)).strong().size(15.0)).truncate(),
                        );
                        if let Some(b) = &w.branch {
                            // Most of the room, not all: the subject keeps some.
                            let label = egui::Label::new(RichText::new(b).color(t.cyan).monospace()).truncate();
                            let room = ui.available_width() * 0.6;
                            ui.scope(|ui| {
                                ui.set_max_width(room);
                                ui.add(label);
                            });
                        }
                        if let Some(g) = self.state.store.git.get(&w.path)
                            && let Some(subject) = &g.last_commit_subject
                            && ui.available_width() > 60.0
                        {
                            ui.add(
                                egui::Label::new(RichText::new(format!("last: \"{subject}\"")).color(t.muted).small())
                                    .truncate(),
                            );
                        }
                    }
                });
            });
        });
        if self.state.diff_open {
            if self.state.diff.as_ref().is_some_and(|d| d.path == selected) {
                self.diff_view(ui);
                return;
            }
            // Another worktree was selected: its agents, not the old diff.
            self.state.diff_open = false;
        }
        // Tabs.
        let agents: Vec<(String, String, String, Option<String>)> = self
            .state
            .store
            .agents(&selected)
            .iter()
            .map(|a| (a.agent_id.clone(), store::tab_label(a), a.status.clone(), a.session_id.clone()))
            .collect();
        if agents.is_empty() {
            self.state.tabs.remove(&selected);
        } else if !self.state.tabs.get(&selected).is_some_and(|t| agents.iter().any(|a| &a.0 == t)) {
            self.state.tabs.insert(selected.clone(), agents[0].0.clone());
        }
        let active = self.state.tabs.get(&selected).cloned();
        tab_row(ui, |ui| {
            for (id, label, status, _) in &agents {
                let is_active = active.as_deref() == Some(id.as_str());
                let r = tab(ui, &t, label, status, is_active);
                if r.clicked() {
                    self.state.tabs.insert(selected.clone(), id.clone());
                    self.state.focus_request = Some(Focus::Agent);
                }
            }
        });
        ui.add_space(2.0);

        let body = ui.available_rect_before_wrap();
        let show_shell = !orchestrator && self.state.shell_shown.contains(&selected);
        let split = if show_shell { (body.height() * (1.0 - self.state.shell_split)).round() } else { body.height() };
        let top = egui::Rect::from_min_size(body.min, Vec2::new(body.width(), split));
        let agent_session = active.and_then(|a| agents.iter().find(|x| x.0 == a).and_then(|x| x.3.clone()));
        let mut top_ui = ui.new_child(egui::UiBuilder::new().max_rect(top).id_salt("agent-area"));
        match agent_session {
            Some(session) => self.terminal(&mut top_ui, &session, PaneKind::Agent, Focus::Agent, ctx),
            None => {
                top_ui.vertical_centered(|ui| {
                    ui.add_space(top.height() / 2.0 - 40.0);
                    ui.label(
                        RichText::new(if orchestrator { "No orchestrator running" } else { "No agent here" })
                            .color(t.muted),
                    );
                    ui.add_space(6.0);
                    if ui.button(if orchestrator { "Start the orchestrator" } else { "Spawn an agent" }).clicked() {
                        self.state.open_dialog(crate::dialogs::Kind::Spawn);
                    }
                });
                if self.state.focus_request == Some(Focus::Agent) && self.state.focus != Focus::Sidebar {
                    // Nothing to focus: the shell takes the keyboard instead.
                    self.state.focus_request = if show_shell { Some(Focus::Shell) } else { None };
                }
            }
        }
        if show_shell {
            let handle =
                egui::Rect::from_min_size(egui::pos2(body.min.x, body.min.y + split), Vec2::new(body.width(), 22.0));
            let resp = ui.interact(handle, Id::unique("shell-split"), Sense::drag());
            if resp.dragged() {
                let dy = resp.drag_delta().y / body.height().max(1.0);
                self.state.shell_split = (self.state.shell_split - dy).clamp(0.12, 0.85);
            }
            if resp.hovered() || resp.dragged() {
                ctx.set_cursor_icon(egui::CursorIcon::ResizeVertical);
            }
            let painter = ui.painter_at(handle);
            painter.rect_filled(handle, 0.0, t.panel);
            painter.text(
                handle.left_center() + Vec2::new(8.0, 0.0),
                egui::Align2::LEFT_CENTER,
                "Shell  bash -l",
                egui::FontId::proportional(11.5),
                t.muted,
            );
            let shell_rect = egui::Rect::from_min_max(egui::pos2(body.min.x, handle.max.y), body.max);
            let mut shell_ui = ui.new_child(egui::UiBuilder::new().max_rect(shell_rect).id_salt("shell-area"));
            self.state.ensure_shell(&selected);
            match self.state.shells.get(&selected).cloned() {
                Some(session) => {
                    let closed =
                        self.state.panes.get(&session).is_some_and(|p| p.inner.lock().unwrap().closed.is_some());
                    if closed {
                        shell_ui.vertical_centered(|ui| {
                            ui.add_space(20.0);
                            ui.label(RichText::new("The shell ended.").color(t.muted));
                            if ui.button("Open a new shell").clicked() {
                                self.state.shells.remove(&selected);
                                self.state.drop_pane(&session);
                            }
                        });
                    } else {
                        self.terminal(&mut shell_ui, &session, PaneKind::Shell, Focus::Shell, ctx);
                    }
                }
                None => {
                    shell_ui.label(RichText::new("Opening the shell…").color(t.muted));
                }
            }
        }
        ui.allocate_rect(body, Sense::hover());
    }

    /// A project's or a part's orchestrator session under its page's
    /// header: its tabs and its terminal, as main's (H8).
    fn orch_terminal(&mut self, ui: &mut Ui, ctx: &egui::Context, key: &str) {
        let t = self.state.theme;
        let agents: Vec<(String, String, String, Option<String>)> = self
            .state
            .store
            .agents(key)
            .iter()
            .map(|a| (a.agent_id.clone(), store::tab_label(a), a.status.clone(), a.session_id.clone()))
            .collect();
        if agents.is_empty() {
            self.state.tabs.remove(key);
        } else if !self.state.tabs.get(key).is_some_and(|t| agents.iter().any(|a| &a.0 == t)) {
            self.state.tabs.insert(key.to_string(), agents[0].0.clone());
        }
        let active = self.state.tabs.get(key).cloned();
        tab_row(ui, |ui| {
            for (id, label, status, _) in &agents {
                let is_active = active.as_deref() == Some(id.as_str());
                if tab(ui, &t, label, status, is_active).clicked() {
                    self.state.tabs.insert(key.to_string(), id.clone());
                    self.state.focus_request = Some(Focus::Agent);
                }
            }
        });
        ui.add_space(2.0);
        let body = ui.available_rect_before_wrap();
        let session = active.and_then(|a| agents.iter().find(|x| x.0 == a).and_then(|x| x.3.clone()));
        let mut area = ui.new_child(egui::UiBuilder::new().max_rect(body).id_salt("orch-agent-area"));
        match session {
            Some(session) => self.terminal(&mut area, &session, PaneKind::Agent, Focus::Agent, ctx),
            None => {
                let id = key.strip_prefix("__orch__:").unwrap_or(key).to_string();
                let startable = self.state.orch_startable(&id);
                let mut start = false;
                area.vertical_centered(|ui| {
                    ui.add_space(body.height() / 2.0 - 40.0);
                    ui.label(RichText::new("Its session is not running").color(t.muted));
                    if startable {
                        ui.add_space(6.0);
                        start = ui
                            .button("Start a session…")
                            .on_hover_text("New, resume the last, or pick one (s)")
                            .clicked();
                        ui.label(
                            RichText::new("Or bring back the one an engine restart ended with “Restore agents”.")
                                .small()
                                .color(t.muted),
                        );
                    }
                });
                if start {
                    self.state.selected = Some(crate::sidebar_cards::orch_key(&id));
                    self.state.open_dialog(crate::dialogs::Kind::Spawn);
                }
                if self.state.focus_request == Some(Focus::Agent) {
                    self.state.focus_request = None;
                }
            }
        }
        ui.allocate_rect(body, Sense::hover());
    }

    pub(crate) fn terminal(&mut self, ui: &mut Ui, session: &str, kind: PaneKind, role: Focus, ctx: &egui::Context) {
        let pane = self.state.pane(session, kind, ctx);
        let ppp = ctx.pixels_per_point();
        let atlas_ok = self.state.atlas.as_ref().is_some_and(|a| a.px == self.state.font_size * ppp);
        if !atlas_ok {
            self.state.atlas = Some(Atlas::new(self.state.fonts.clone(), self.state.font_size * ppp));
        }
        let focus_now = self.state.focus_request == Some(role);
        if focus_now {
            self.state.focus_request = None;
        }
        let window_focused = ctx.input(|i| i.viewport().focused.unwrap_or(true));
        let client = self.state.conn.client();
        let view = self.state.views.entry(session.to_string()).or_default();
        let atlas = self.state.atlas.as_mut().unwrap();
        let out =
            term_view::show(ui, &pane, view, atlas, client.as_ref(), &self.state.theme, focus_now, window_focused);
        if out.response.has_focus() {
            self.state.focus = role;
            self.state.terminal_focused = true;
        }
        if out.drew {
            self.state.terminal_draws += 1;
        }
    }

    /// Agents an earlier engine ran (the restart manifest), offered back.
    fn restore_banner(&mut self, ui: &mut Ui) {
        let n = self.state.restorable.len();
        if n == 0 || self.state.restore_hidden || self.state.link != Link::Connected {
            return;
        }
        let t = self.state.theme;
        egui::Frame::new()
            .fill(t.panel)
            .stroke(Stroke::new(1.0, t.primary))
            .corner_radius(CornerRadius::same(4))
            .inner_margin(egui::Margin::symmetric(10, 6))
            .show(ui, |ui| {
                ui.horizontal(|ui| {
                    let names: Vec<String> = self
                        .state
                        .restorable
                        .iter()
                        .take(4)
                        .map(|a| {
                            let label = if !a.label.is_empty() {
                                a.label.clone()
                            } else if a.kind == "orchestrator" {
                                "Orchestrator".to_string()
                            } else {
                                format!("Agent {}", a.agent_id)
                            };
                            format!("{label} ({})", self.state.place_name(&a.worktree_path))
                        })
                        .collect();
                    ui.add(
                        egui::Label::new(
                            RichText::new(format!(
                                "{n} agent(s) from an earlier session can be brought back: {}",
                                names.join(", ")
                            ))
                            .color(t.text),
                        )
                        .truncate(),
                    );
                    if ui.button("Restore all (Shift+R)").clicked() {
                        self.state.restore(true);
                    }
                    if ui.button("Dismiss").clicked() {
                        self.state.dismiss_restorable();
                    }
                    if ui.button("Later").clicked() {
                        self.state.restore_hidden = true;
                    }
                });
            });
    }

    /// The output of custom create/remove commands (`job.*`).
    fn job_drawer(&mut self, ui: &mut Ui) {
        let t = self.state.theme;
        let mut open = self.state.jobs_open;
        ui.horizontal(|ui| {
            ui.label(RichText::new("Jobs").strong());
            if let Some(j) = self.state.jobs.last() {
                let (txt, c) = match j.finished {
                    None => ("running".to_string(), t.yellow),
                    Some(Some(0)) => ("done".to_string(), t.green),
                    Some(Some(code)) => (format!("failed ({code})"), t.red),
                    Some(None) => ("killed".to_string(), t.red),
                };
                ui.label(RichText::new(format!("{}: {txt}", j.title)).color(c));
            }
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                if ui.button("✖").on_hover_text("Close the job log").clicked() {
                    open = false;
                }
            });
        });
        egui::ScrollArea::vertical().stick_to_bottom(true).auto_shrink([false, false]).show(ui, |ui| {
            for j in &self.state.jobs {
                ui.label(RichText::new(format!("$ {}", j.command)).monospace().color(t.muted));
                ui.label(RichText::new(&j.output).monospace());
            }
        });
        self.state.jobs_open = open;
    }

    /// While the engine is not reachable, say so above the (stale) view.
    fn link_banner(&mut self, ui: &mut Ui) {
        let t = self.state.theme;
        let (text, color, start) = match &self.state.link {
            Link::Connected => return,
            Link::Stopped => (
                "The engine was stopped (lazyagent engine stop): what is shown is no longer live.".to_string(),
                t.red,
                true,
            ),
            Link::Failed(why) => (format!("No engine: {why}"), t.red, true),
            Link::Connecting(m) | Link::Reconnecting(m) => (m.clone(), t.yellow, false),
        };
        egui::Frame::new()
            .fill(t.panel)
            .stroke(Stroke::new(1.0, color))
            .corner_radius(CornerRadius::same(4))
            .inner_margin(egui::Margin::symmetric(10, 6))
            .show(ui, |ui| {
                ui.horizontal(|ui| {
                    if !start {
                        ui.spinner();
                    }
                    ui.add(egui::Label::new(RichText::new(text).color(color)).truncate());
                    if start && ui.button("Start the engine").clicked() {
                        self.state.conn.request_start();
                    }
                });
            });
    }

    fn link_overlay(&mut self, ui: &mut Ui) {
        let t = self.state.theme;
        ui.vertical_centered(|ui| {
            ui.add_space(ui.available_height() / 3.0);
            match self.state.link.clone() {
                Link::Connecting(m) | Link::Reconnecting(m) => {
                    ui.spinner();
                    ui.label(RichText::new(m).color(t.muted));
                }
                Link::Stopped => {
                    ui.label(RichText::new("The engine was stopped (lazyagent engine stop).").color(t.text));
                    if ui.button("Start the engine").clicked() {
                        self.state.conn.request_start();
                    }
                }
                Link::Failed(why) => {
                    ui.label(RichText::new("No engine for this repo").strong().color(t.red));
                    ui.label(RichText::new(why).color(t.muted));
                    if ui.button("Try again").clicked() {
                        self.state.conn.request_start();
                    }
                }
                Link::Connected => {
                    ui.spinner();
                }
            }
        });
    }

    fn toasts(&mut self, ctx: &egui::Context) {
        let now = Instant::now();
        self.state.toasts.retain(|t| now.duration_since(t.at) < TOAST_FOR);
        if let Some(first) = self.state.toasts.first() {
            ctx.request_repaint_after(TOAST_FOR.saturating_sub(now.duration_since(first.at)));
        }
        let t = self.state.theme;
        egui::Area::new(Id::unique("toasts"))
            .order(egui::Order::Foreground)
            // Bottom right, above the reply box: at the top they covered the
            // header's buttons and the PR panel.
            .anchor(egui::Align2::RIGHT_BOTTOM, egui::vec2(-16.0, -120.0))
            .show(ctx, |ui| {
                ui.set_width(360.0);
                let mut dismiss = None;
                for (i, toast) in self.state.toasts.iter().enumerate() {
                    let bar = match toast.severity {
                        Severity::Info => t.primary,
                        Severity::Warning => t.yellow,
                        Severity::Error => t.red,
                    };
                    let r = egui::Frame::new()
                        .fill(t.panel)
                        .stroke(Stroke::new(1.0, t.border))
                        .corner_radius(CornerRadius::same(6))
                        .inner_margin(egui::Margin::symmetric(10, 8))
                        .show(ui, |ui| {
                            ui.horizontal(|ui| {
                                let (rect, _) = ui.allocate_exact_size(Vec2::new(3.0, 18.0), Sense::hover());
                                ui.painter().rect_filled(rect, 1.0, bar);
                                ui.add(egui::Label::new(RichText::new(&toast.text).color(t.text)).wrap());
                            });
                        })
                        .response
                        .interact(Sense::click());
                    if r.clicked() {
                        dismiss = Some(i);
                    }
                    ui.add_space(6.0);
                }
                if let Some(i) = dismiss {
                    self.state.toasts.remove(i);
                }
            });
    }
}

fn row<R>(ui: &mut Ui, selected: bool, t: &Theme, body: impl FnOnce(&mut Ui) -> R) -> egui::Response {
    let fill = if selected { t.current_bg } else { Color32::TRANSPARENT };
    let resp = egui::Frame::new()
        .fill(fill)
        .inner_margin(egui::Margin { left: 10, right: 8, top: 5, bottom: 5 })
        .show(ui, |ui| {
            ui.set_width(ui.available_width());
            body(ui)
        })
        .response;
    if selected {
        let r = resp.rect;
        ui.painter().rect_filled(egui::Rect::from_min_size(r.min, Vec2::new(3.0, r.height())), 0.0, t.accent);
    }
    resp.interact(Sense::click())
}

fn agent_line(ui: &mut Ui, t: &Theme, label: &str, status: &str, active: bool) -> egui::Response {
    let resp = ui
        .horizontal(|ui| {
            let (rect, _) = ui.allocate_exact_size(Vec2::new(10.0, 14.0), Sense::hover());
            ui.painter().circle_filled(rect.center(), 4.0, t.tone(store::tone(status)));
            // The status first, from the right: the label elides into what it leaves.
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                ui.label(RichText::new(store::status_text(status)).small().color(t.tone(store::tone(status))));
                ui.with_layout(Layout::left_to_right(Align::Center), |ui| {
                    let color = if active { t.text } else { t.text.gamma_multiply(0.85) };
                    ui.add(egui::Label::new(RichText::new(label).color(color)).truncate());
                });
            });
        })
        .response;
    if active {
        ui.painter().rect_stroke(resp.rect.expand(1.0), 4.0, Stroke::new(1.0, t.accent), egui::StrokeKind::Outside);
    }
    resp.interact(Sense::click())
}

/// A row that keeps the column's width: buttons that do not fit are cut,
/// and what is below does not start under the panel on the left.
fn fixed_row(ui: &mut Ui, add: impl FnOnce(&mut Ui)) {
    let mut rect = ui.available_rect_before_wrap();
    let mut row = ui.new_child(egui::UiBuilder::new().max_rect(rect));
    row.shrink_clip_rect(rect);
    row.horizontal(add);
    rect.max.y = row.min_rect().max.y;
    ui.advance_cursor_after_rect(rect);
}

/// The tabs over a terminal. More than fit scroll sideways: a wider row
/// would take the terminal with it, under the panel on the right.
fn tab_row(ui: &mut Ui, add: impl FnOnce(&mut Ui)) {
    egui::ScrollArea::horizontal().id_salt("agent-tabs").show(ui, |ui| ui.horizontal(add));
}

fn tab(ui: &mut Ui, t: &Theme, label: &str, status: &str, active: bool) -> egui::Response {
    let resp = egui::Frame::new()
        .inner_margin(egui::Margin::symmetric(10, 5))
        .show(ui, |ui| {
            ui.horizontal(|ui| {
                let (rect, _) = ui.allocate_exact_size(Vec2::new(8.0, 12.0), Sense::hover());
                ui.painter().circle_filled(rect.center(), 3.5, t.tone(store::tone(status)));
                ui.label(RichText::new(label).color(if active { t.text } else { t.muted }));
            });
        })
        .response
        .interact(Sense::click());
    if active {
        let r = resp.rect;
        ui.painter().rect_filled(egui::Rect::from_min_max(egui::pos2(r.min.x, r.max.y - 2.0), r.max), 0.0, t.accent);
    }
    resp
}

impl eframe::App for App {
    fn ui(&mut self, ui: &mut Ui, frame: &mut eframe::Frame) {
        self.state.last_frame_cpu = frame.info().cpu_usage;
        self.draw(ui);
    }

    fn on_exit(&mut self) {
        if self.state.view == View::Home {
            self.state.mark_seen();
        }
        self.state.saver.flush(&self.state.saved);
        self.state.conn.shutdown();
    }
}

impl App {
    /// One frame: drain the connection's messages, then lay out and draw.
    pub fn draw(&mut self, ui: &mut Ui) {
        let ctx = ui.ctx().clone();
        // Fonts apply from the next pass: install them, draw from then on.
        if !self.fonts_set {
            self.fonts_set = true;
            ctx.set_fonts(crate::fonts::egui_definitions(&self.state.fonts));
            ctx.set_zoom_factor(self.state.ui_zoom());
            ctx.request_repaint();
            return;
        }
        while let Ok(msg) = self.rx.try_recv() {
            self.state.handle(msg);
        }
        self.state.frame_started = Instant::now();
        self.state.frames += 1;
        if crate::panes::debug() {
            eprintln!("[desktop] frame {} causes {:?}", self.state.frames, ctx.repaint_causes());
        }
        for p in self.state.panes.values() {
            p.visible.store(false, Ordering::Relaxed);
        }
        // Before the keys are taken: any input is the user being here.
        if ctx.input(|i| i.events.iter().any(crate::home_view::is_user_input)) {
            self.state.user_input(unix_now());
        }
        self.global_keys(&ctx);
        if let Some(url) = self.state.url_to_open.take() {
            ctx.open_url(egui::OpenUrl::new_tab(url));
        }
        if let Some(text) = self.state.clipboard.take() {
            ctx.copy_text(text.clone());
            self.state.last_copied = Some(text);
        }
        // A viewport command asks for a repaint: send the title only on change.
        let focused = ctx.input(|i| i.viewport().focused.unwrap_or(true));
        self.state.refresh_attention(focused);
        self.state.refresh_home(focused);
        self.state.refresh_hierarchy();
        if let Some(wait) = self.state.saver.tick(&self.state.saved) {
            ctx.request_repaint_after(wait);
        }
        let badge = match self.state.home.counts() {
            (0, 0) => String::new(),
            (n, 0) => format!("({n} now) "),
            (0, r) => format!("({r}) "),
            (n, r) => format!("({n} now · {r}) "),
        };
        let title = format!("{badge}lazyagent — {}", store::basename(&self.state.conn.root));
        if self.title != title {
            ctx.send_viewport_cmd(egui::ViewportCommand::Title(title.clone()));
            self.title = title;
        }
        let t = self.state.theme;
        self.state.lifecycle_tick(&ctx);
        egui::Panel::top("menu")
            .exact_size(24.0)
            .frame(egui::Frame::new().fill(t.surface).inner_margin(egui::Margin::symmetric(6, 0)))
            .show(ui, |ui| self.menu_bar(ui));
        egui::Panel::top("top")
            .exact_size(34.0)
            .frame(egui::Frame::new().fill(t.bg).inner_margin(egui::Margin::symmetric(10, 0)))
            .show(ui, |ui| self.top_bar(ui));
        if self.state.saved.sidebar_hidden {
            egui::Panel::left("sidebar-rail")
                .resizable(false)
                .exact_size(SIDEBAR_RAIL_W)
                .frame(egui::Frame::new().fill(t.surface).stroke(Stroke::new(1.0, t.border)).inner_margin(2))
                .show(ui, |ui| self.sidebar_rail(ui));
        } else {
            egui::Panel::left("sidebar")
                .resizable(true)
                .default_size(290.0)
                .size_range(200.0..=520.0)
                .frame(egui::Frame::new().fill(t.surface).stroke(Stroke::new(1.0, t.border)))
                .show(ui, |ui| {
                    fixed_column(ui, |ui| {
                        egui::Panel::bottom("sidebar-footer")
                            .frame(egui::Frame::new().inner_margin(egui::Margin::symmetric(10, 4)))
                            .show(ui, |ui| self.footer(ui));
                        self.sidebar(ui);
                    });
                });
        }
        if self.state.jobs_open && !self.state.jobs.is_empty() {
            egui::Panel::bottom("jobs")
                .resizable(true)
                .default_size(160.0)
                .frame(egui::Frame::new().fill(t.surface).inner_margin(egui::Margin::symmetric(10, 6)))
                .show(ui, |ui| self.job_drawer(ui));
        }
        if self.state.pr_panel && self.state.view == View::Worktrees {
            egui::Panel::right("pr-panel")
                .resizable(true)
                .default_size(320.0)
                .frame(egui::Frame::new().fill(t.surface).inner_margin(egui::Margin::symmetric(10, 8)))
                .show(ui, |ui| fixed_column(ui, |ui| self.pr_panel(ui)));
        }
        if self.state.notes_open && self.state.view == View::Worktrees && self.state.seeded {
            egui::Panel::right("notes-panel")
                .resizable(true)
                .default_size(380.0)
                .size_range(260.0..=760.0)
                .frame(egui::Frame::new().fill(t.surface).inner_margin(egui::Margin::symmetric(10, 8)))
                .show(ui, |ui| fixed_column(ui, |ui| self.notes_panel(ui)));
        }
        self.state.terminal_focused = false;
        egui::CentralPanel::default()
            .frame(egui::Frame::new().fill(t.bg).inner_margin(egui::Margin::symmetric(8, 0)))
            .show(ui, |ui| match self.state.view {
                View::Worktrees => self.center(ui, &ctx),
                View::Guide => self.guide_view(ui),
                View::Home if !self.state.seeded => self.link_overlay(ui),
                View::Home => {
                    self.link_banner(ui);
                    self.restore_banner(ui);
                    ui.add_space(4.0);
                    self.home_view(ui);
                    // Ages move on by the minute.
                    ctx.request_repaint_after(Duration::from_secs(30));
                }
            });
        crate::dialogs::show(&ctx, &mut self.state);
        crate::orch_dialog::show(&ctx, &mut self.state);
        crate::move_dialog::show(&ctx, &mut self.state);
        crate::retire_dialog::show(&ctx, &mut self.state);
        crate::lifecycle::show(&ctx, &mut self.state);
        crate::prompts_view::show(&ctx, &mut self.state);
        crate::settings_view::show(&ctx, &mut self.state);
        self.diff_dialogs(&ctx);
        self.state.pending_reviews();
        self.state.pending_asks();
        self.state.pending();
        self.toasts(&ctx);
        self.state.stream_policy();
        if let Some(mut hook) = self.hook.take() {
            hook.frame(&mut self.state, &ctx);
            self.hook = Some(hook);
        }
    }
}

/// Every opt-in row field (`status_list {fields}`), from the last row:
/// for engines whose row updates do not carry them.
pub(crate) fn carry_opt_in(row: &mut StatusRow, old: &StatusRow) {
    (row.rule_id, row.verb, row.action) = (old.rule_id.clone(), old.verb.clone(), old.action.clone());
    row.ci_note = old.ci_note.clone();
    (row.delegable, row.passable) = (old.delegable, old.passable);
    row.delegates = old.delegates.clone();
    row.approvable = old.approvable.clone();
    row.review_commits = old.review_commits.clone();
}
