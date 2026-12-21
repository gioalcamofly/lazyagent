//! "Move to…" (proposal 0015 H4, "Move an item"): give a worktree's work
//! item another owner orchestrator, or put a part under another project.
//! `m` opens it for the selected row; dropping a worktree (or a part) on a
//! card opens it with that card chosen: the same confirmation either way.
//!
//! The app is the user's, who may move any item anywhere and a part to any
//! project: the list holds only what the user may choose (a part's list
//! only projects). A target whose base is not the branch the item's open
//! PR targets is marked ⚠; choosing it shows why, with "ask the worker to
//! retarget" (the engine never retargets: the new owner is asked). An open
//! question of the item moves with it, and the dialog says so.

use eframe::egui::{self, Align, Key, Layout, Modifiers, RichText, Sense, Ui};
use serde_json::json;

use crate::app::{Severity, State};
use crate::sidebar_cards::orch_of_key;
use lazyagent_proto::types::{HierarchyMoved, OrchestratorNode};

/// The engine method this dialog calls.
pub const METHOD: &str = "hierarchy_move";

/// What a drag carries: a worktree's path, or a part's id.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum DragItem {
    Worktree(String),
    Part(String),
}

/// What moves.
#[derive(Debug, Clone, PartialEq)]
pub enum Subject {
    /// A worktree's work item.
    Item { key: String, path: String, name: String },
    /// A part orchestrator.
    Part { id: String },
}

/// A place it can go.
#[derive(Debug, Clone, PartialEq)]
pub struct Target {
    pub id: String,
    pub title: String,
    /// `main` · `project` · `part`.
    pub level: String,
    /// The branch its items' PRs target (its project's base, else the
    /// default branch).
    pub base: String,
    /// A real project's base (shown next to it).
    pub own_base: Option<String>,
    pub current: bool,
    /// The item's open PR targets another branch than `base`.
    pub mismatch: bool,
}

#[derive(Debug, Clone, PartialEq)]
pub struct MoveDialog {
    pub subject: Subject,
    /// The current owner (an item) or parent (a part).
    pub from: String,
    pub targets: Vec<Target>,
    pub selected: Option<usize>,
    pub retarget: bool,
    /// The item's open PR: number and the branch it targets.
    pub pr: Option<(i64, String)>,
    /// Agents with an open question or brief on the item.
    pub asking: Vec<String>,
    pub busy: bool,
    pub error: Option<String>,
}

impl MoveDialog {
    fn what(&self) -> String {
        match &self.subject {
            Subject::Item { name, .. } => name.clone(),
            Subject::Part { id } => id.clone(),
        }
    }

    pub fn target(&self) -> Option<&Target> {
        self.selected.and_then(|i| self.targets.get(i)).filter(|t| !t.current)
    }

    /// `hierarchy_move`'s parameters, once a target is chosen.
    pub fn params(&self) -> Option<serde_json::Value> {
        let t = self.target()?;
        let mut p = json!({"to": format!("orch:{}", t.id)});
        match &self.subject {
            Subject::Item { key, .. } => {
                p["key"] = json!(key);
                if t.mismatch && self.retarget {
                    p["retarget"] = json!(true);
                }
            }
            Subject::Part { id } => p["orch_id"] = json!(format!("orch:{id}")),
        }
        Some(p)
    }

    /// ↑ / ↓ through the targets, past the current one.
    fn step(&mut self, delta: i32) {
        let n = self.targets.len() as i32;
        if n == 0 {
            return;
        }
        let mut i = self.selected.map_or(if delta > 0 { -1 } else { n }, |i| i as i32);
        for _ in 0..n {
            i = (i + delta).clamp(0, n - 1);
            if !self.targets[i as usize].current {
                self.selected = Some(i as usize);
                return;
            }
            if i == 0 || i == n - 1 {
                return;
            }
        }
    }
}

/// Every active orchestrator, depth first, with its depth.
pub fn walk<'a>(n: &'a OrchestratorNode, depth: usize, out: &mut Vec<(&'a OrchestratorNode, usize)>) {
    if n.state == "retired" {
        return;
    }
    out.push((n, depth));
    for c in &n.children {
        walk(c, depth + 1, out);
    }
}

impl State {
    /// The engine can move items (the hierarchy on).
    pub fn can_move(&self) -> bool {
        self.has(METHOD)
    }

    /// `m`: the selected worktree, or the selected part.
    pub fn open_move_selected(&mut self) {
        let Some(sel) = self.selected.clone() else { return };
        self.open_move(&sel, None);
    }

    /// Opens "Move to…" for a selection key (a worktree path or `orch:<id>`
    /// of a part), with `to` chosen when given (a drop).
    pub fn open_move(&mut self, sel: &str, to: Option<&str>) {
        if !self.can_move() {
            self.toast(Severity::Info, "Moving needs the hierarchy on (an engine with hierarchy_move)");
            return;
        }
        let Some(root) = self.hierarchy.as_ref().and_then(|l| l.root.clone()) else { return };
        let mut nodes = vec![];
        walk(&root, 0, &mut nodes);
        let default = crate::dialogs::default_base(self.store.config.as_ref(), &self.store.worktrees);
        let base_of = |n: &OrchestratorNode| -> (String, Option<String>) {
            // A part targets its project's base.
            let project = if n.level == "part" {
                nodes.iter().map(|(p, _)| *p).find(|p| Some(&p.id) == n.parent.as_ref())
            } else {
                Some(n)
            };
            match project.filter(|p| p.kind == "project").and_then(|p| p.base_branch.clone()) {
                Some(b) => (b.clone(), (n.level == "project").then_some(b)),
                None => (default.clone(), None),
            }
        };
        let (subject, from, pr, asking) = if let Some(id) = orch_of_key(sel) {
            let Some((part, _)) = nodes.iter().find(|(n, _)| n.id == id && n.level == "part") else {
                self.toast(Severity::Info, "Only a worktree or a part moves");
                return;
            };
            (Subject::Part { id: id.to_string() }, part.parent.clone().unwrap_or_else(|| "main".into()), None, vec![])
        } else {
            let row = self.status_rows.values().find(|r| r.worktree_path.as_deref() == Some(sel));
            let Some(row) = row else {
                self.toast(Severity::Info, "This worktree has no work item to move yet");
                return;
            };
            let from = row.owner.as_ref().map_or_else(|| "main".to_string(), |o| o.id.clone());
            let pr = self
                .store
                .pr_info
                .get(sel)
                .cloned()
                .flatten()
                .filter(|p| p.state.eq_ignore_ascii_case("OPEN"))
                .and_then(|p| p.base_ref.clone().filter(|b| !b.is_empty()).map(|b| (p.number, b)));
            let mut asking: Vec<String> = self
                .decisions
                .values()
                .filter(|d| d.key == row.key && d.state == "open")
                .map(|d| d.agent.clone())
                .collect();
            asking.dedup();
            let item = Subject::Item {
                key: row.key.clone(),
                path: sel.to_string(),
                name: self
                    .store
                    .worktree(sel)
                    .and_then(|w| w.branch.clone())
                    .unwrap_or_else(|| crate::store::basename(sel).to_string()),
            };
            (item, from, pr, asking)
        };
        let part = matches!(subject, Subject::Part { .. });
        let targets: Vec<Target> = nodes
            .iter()
            .filter(|(n, _)| !part || n.level == "project")
            .map(|(n, _)| {
                let (base, own_base) = base_of(n);
                Target {
                    id: n.id.clone(),
                    title: n.title.clone(),
                    level: n.level.clone(),
                    mismatch: pr.as_ref().is_some_and(|(_, b)| *b != base),
                    base,
                    own_base,
                    current: n.id == from,
                }
            })
            .collect();
        let selected = to.and_then(|to| targets.iter().position(|t| t.id == to && !t.current));
        if to.is_some() && selected.is_none() {
            // Dropped where it already is.
            return;
        }
        self.move_dialog = Some(MoveDialog {
            subject,
            from,
            targets,
            selected,
            retarget: false,
            pr,
            asking,
            busy: false,
            error: None,
        });
    }
}

fn glyph(level: &str) -> &'static str {
    match level {
        "main" => "◆",
        "project" => "■",
        _ => "▪",
    }
}

fn target_row(ui: &mut Ui, s: &State, t: &Target, chosen: bool) -> egui::Response {
    let th = s.theme;
    let fill = if chosen { th.current_bg } else { egui::Color32::TRANSPARENT };
    let indent = match t.level.as_str() {
        "main" => 0.0,
        "project" => 0.0,
        _ => 16.0,
    };
    let r = ui
        .scope_builder(egui::UiBuilder::new().id_salt(("move-target", &t.id)).sense(Sense::click()), |ui| {
            egui::Frame::new().fill(fill).inner_margin(egui::Margin::symmetric(8, 3)).show(ui, |ui| {
                ui.set_width(ui.available_width());
                ui.horizontal(|ui| {
                    ui.label(RichText::new(if chosen { "•" } else { " " }).color(th.accent));
                    ui.add_space(indent);
                    let color = match t.level.as_str() {
                        "main" => th.accent,
                        "project" => th.project_color(&t.id),
                        _ => th.project_color(t.id.split('.').next().unwrap_or(&t.id)),
                    };
                    ui.label(RichText::new(glyph(&t.level)).color(color));
                    let title = if t.current { format!("{}  (current)", t.title) } else { t.title.clone() };
                    let text = RichText::new(title);
                    ui.label(if t.current { text.color(th.muted) } else { text.strong() });
                    ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                        if t.mismatch && !t.current {
                            let w = ui.label(RichText::new("⚠").color(th.yellow));
                            w.widget_info(|| egui::WidgetInfo::labeled(egui::Role::Label, true, "base mismatch"));
                            w.on_hover_text(format!("Its PR does not target {}", t.base));
                        }
                        if let Some(b) = &t.own_base {
                            ui.label(RichText::new(format!("base {b}")).small().color(th.muted));
                        }
                    });
                });
            });
        })
        .response;
    let name = format!("move to {}", t.title);
    r.widget_info(|| egui::WidgetInfo::selected(egui::Role::ListItem, !t.current, chosen, &name));
    r
}

/// Draws the dialog, if open, and sends the move.
pub fn show(ctx: &egui::Context, s: &mut State) {
    let Some(mut d) = s.move_dialog.take() else { return };
    let t = s.theme;
    let mut close = false;
    let mut submit = false;
    // Keys: ↑ ↓ choose, Enter moves (Esc closes, the modal's own).
    ctx.input_mut(|i| {
        if i.consume_key(Modifiers::NONE, Key::ArrowDown) || i.consume_key(Modifiers::NONE, Key::J) {
            d.step(1);
        }
        if i.consume_key(Modifiers::NONE, Key::ArrowUp) || i.consume_key(Modifiers::NONE, Key::K) {
            d.step(-1);
        }
        if i.consume_key(Modifiers::NONE, Key::Enter) {
            submit = true;
        }
    });
    let modal = egui::Modal::new(egui::Id::unique("lazyagent-move")).show(ctx, |ui| {
        ui.set_width(460.0);
        ui.horizontal(|ui| {
            ui.label(RichText::new(d.what()).strong().size(15.0));
            ui.label(RichText::new(format!("(owned by {})", d.from)).color(t.muted));
        });
        ui.label(RichText::new("Move to…").color(t.muted));
        ui.add_space(4.0);
        ui.add_enabled_ui(!d.busy, |ui| {
            egui::Frame::new().stroke(egui::Stroke::new(1.0, t.border)).corner_radius(4).show(ui, |ui| {
                ui.spacing_mut().item_spacing.y = 0.0;
                for i in 0..d.targets.len() {
                    let chosen = d.selected == Some(i);
                    let r = target_row(ui, s, &d.targets[i], chosen);
                    if r.clicked() && !d.targets[i].current {
                        d.selected = Some(i);
                    }
                    if r.double_clicked() && !d.targets[i].current {
                        submit = true;
                    }
                }
            });
        });
        ui.add_space(6.0);
        if let (Some(target), Some((number, base))) = (d.target().cloned(), d.pr.clone())
            && target.mismatch
        {
            ui.horizontal_wrapped(|ui| {
                ui.label(RichText::new("⚠").color(t.yellow));
                let theirs = if target.own_base.is_some() || target.level == "part" {
                    format!("{}'s base is {}", target.title, target.base)
                } else {
                    format!("{}'s items target {}", target.title, target.base)
                };
                ui.label(format!("Its PR #{number} targets {base}; {theirs}."));
            });
            ui.checkbox(&mut d.retarget, "ask the worker to retarget");
        }
        if !d.asking.is_empty() {
            let who = d.asking.join(", ");
            let what = if d.asking.len() == 1 { "question" } else { "questions" };
            ui.label(RichText::new(format!("The open {what} of {who} moves to the new owner.")).color(t.muted));
        }
        if let Some(e) = &d.error {
            ui.label(RichText::new(e).color(t.red));
        }
        ui.add_space(6.0);
        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
            let ok = d.target().is_some() && !d.busy;
            let b =
                ui.add_enabled(ok, egui::Button::new(RichText::new(if d.busy { "Move…" } else { "Move" }).strong()));
            let b = if d.target().is_none() { b.on_disabled_hover_text("Choose where it goes") } else { b };
            if b.clicked() {
                submit = true;
            }
            if ui.button("Cancel").clicked() {
                close = true;
            }
        });
    });
    if modal.should_close() || close {
        return;
    }
    if submit
        && !d.busy
        && let Some(params) = d.params()
    {
        d.busy = true;
        d.error = None;
        let what = d.what();
        let to = d.target().map(|t| t.title.clone()).unwrap_or_default();
        s.move_dialog = Some(d);
        s.conn.request(METHOD, params, move |s, reply| match reply {
            Ok(v) => {
                s.move_dialog = None;
                let moved = serde_json::from_value::<HierarchyMoved>(v).ok();
                let mut text = format!("Moved {what} to {to}");
                if let Some(m) = &moved {
                    let n = m.rerouted.len();
                    if n > 0 {
                        text.push_str(&format!("; {n} open question{} re-routed", if n == 1 { "" } else { "s" }));
                    }
                    if let Some(r) = &m.retarget {
                        text.push_str(&format!("; retarget asked of {}", r.sent_to));
                    }
                }
                s.toast(Severity::Info, text);
                s.fetch_hierarchy();
            }
            Err(e) => match &mut s.move_dialog {
                Some(d) => {
                    d.busy = false;
                    d.error = Some(format!("Could not move it: {e}"));
                }
                None => s.toast(Severity::Error, format!("Could not move {what}: {e}")),
            },
        });
        return;
    }
    s.move_dialog = Some(d);
}
