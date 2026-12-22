//! "Retire…" on a project's card or a part's row (proposal 0015): what
//! retiring it does, read from the engine's dry run (its items, parts,
//! briefs, holds and session), and who gets its open items. Changing that
//! asks for the dry run again; Retire stays off until it has come. Nothing
//! is deleted: its folder, notes, branches, worktrees and workers stay, and
//! the dialog says so.

use eframe::egui::{self, Align, Layout, RichText, Ui};
use serde_json::json;

use crate::app::{Severity, State};
use crate::move_dialog::walk;
use crate::sidebar_cards::orch_key;
use lazyagent_proto::types::{OrchestratorNode, OrchestratorRetired};

/// The engine method this dialog calls.
pub const METHOD: &str = "orchestrator_retire";

/// Item names listed before "and N more".
const NAMES: usize = 6;

#[derive(Debug, Clone, PartialEq)]
pub struct RetireDialog {
    pub id: String,
    pub title: String,
    /// `project` · `part`.
    pub level: String,
    /// Who may get its items: `(id, title)`; the default (its parent) first.
    pub targets: Vec<(String, String)>,
    pub to: String,
    /// The dry run for `to`; None until it comes.
    pub plan: Option<OrchestratorRetired>,
    pub busy: bool,
    pub error: Option<String>,
}

impl RetireDialog {
    pub fn params(&self, dry_run: bool) -> serde_json::Value {
        json!({"id": self.id, "items_to": format!("orch:{}", self.to), "dry_run": dry_run})
    }

    fn title_of<'a>(&'a self, id: &'a str) -> &'a str {
        self.targets.iter().find(|(t, _)| t == id).map_or(id, |(_, title)| title)
    }
}

fn plural(n: usize, what: &str) -> String {
    format!("{n} {what}{}", if n == 1 { "" } else { "s" })
}

/// `feat, fix and 3 more`: work item keys by their branch.
fn names<'a>(keys: impl Iterator<Item = &'a str>) -> String {
    let all: Vec<&str> = keys.map(|k| k.split_once(':').map_or(k, |(_, b)| b)).collect();
    let shown = all[..all.len().min(NAMES)].join(", ");
    if all.len() > NAMES { format!("{shown} and {} more", all.len() - NAMES) } else { shown }
}

/// The dry run as lines: what changes, then what stays.
pub fn lines(d: &RetireDialog, p: &OrchestratorRetired) -> Vec<String> {
    let mut out = vec![];
    let to = d.title_of(&d.to);
    out.push(if p.items.is_empty() {
        "It has no open items.".to_string()
    } else {
        format!(
            "{} to {to}: {}",
            if p.items.len() == 1 {
                "1 open item goes".to_string()
            } else {
                format!("{} open items go", p.items.len())
            },
            names(p.items.iter().map(|i| i.key.as_str()))
        )
    });
    let parts: Vec<&str> = p.retired.iter().map(String::as_str).filter(|id| *id != p.id).collect();
    if !parts.is_empty() {
        out.push(format!("{} with it: {}", plural(parts.len(), "part"), parts.join(", ")));
    }
    let running = p.sessions.iter().filter(|s| s.running).count();
    out.push(match running {
        0 => "No session of its own is running.".to_string(),
        1 => "Its session stops; its notes are kept.".to_string(),
        n => format!("{n} sessions stop; their notes are kept."),
    });
    if !p.rerouted.is_empty() {
        let yours = p.rerouted.iter().filter(|b| b.to.is_none()).count();
        let mut line = format!("{} routed to it", plural(p.rerouted.len(), "open question"));
        line.push_str(match yours {
            0 => ": re-routed to the new owner.",
            n if n == p.rerouted.len() => ": yours to answer.",
            _ => ": some re-routed to the new owner, some yours to answer.",
        });
        out.push(line);
    }
    if !p.own_briefs.is_empty() {
        out.push(format!(
            "Closes {} it asked you: {}",
            plural(p.own_briefs.len(), "question"),
            p.own_briefs.join(", ")
        ));
    }
    if !p.holds_ended.is_empty() {
        let on = names(p.holds_ended.iter().map(|h| h.key.as_str()));
        out.push(format!("{} it has: {on}", if p.holds_ended.len() == 1 { "Ends the hold" } else { "Ends the holds" }));
    }
    if !p.passes.is_empty() {
        out.push(format!("Still passed to the main orchestrator: {}", names(p.passes.iter().map(String::as_str))));
    }
    let off_base = p.items.iter().filter(|i| i.base_mismatch.is_some()).count();
    if off_base > 0 {
        out.push(format!("⚠ {} on another base than {to}'s; not retargeted.", plural(off_base, "open PR")));
    }
    if !p.workers.is_empty() {
        out.push(format!("{} on its items: not stopped.", plural(p.workers.len(), "agent")));
    }
    out
}

impl State {
    /// The engine can retire orchestrators (the hierarchy on).
    pub fn can_retire(&self) -> bool {
        self.has(METHOD)
    }

    /// "Retire…" for a project or a part.
    pub fn open_retire(&mut self, id: &str) {
        if !self.can_retire() {
            self.toast(Severity::Info, "Retiring needs an engine with orchestrator_retire and the hierarchy on");
            return;
        }
        let Some(root) = self.hierarchy.as_ref().and_then(|l| l.root.clone()) else { return };
        let Some(node) = self.orch_node(id).filter(|n| n.level != "main" && n.state != "retired").cloned() else {
            return;
        };
        let mut nodes: Vec<(&OrchestratorNode, usize)> = vec![];
        walk(&root, 0, &mut nodes);
        let mut below = vec![];
        walk(&node, 0, &mut below);
        let parent = node.parent.clone().unwrap_or_else(|| "main".into());
        let mut targets: Vec<(String, String)> = nodes
            .iter()
            .filter(|(n, _)| !below.iter().any(|(b, _)| b.id == n.id))
            .map(|(n, _)| (n.id.clone(), n.title.clone()))
            .collect();
        targets.sort_by_key(|(t, _)| *t != parent);
        self.retire_dialog = Some(RetireDialog {
            id: node.id,
            title: node.title,
            level: node.level,
            targets,
            to: parent,
            plan: None,
            busy: false,
            error: None,
        });
        self.preview_retire();
    }

    /// The dry run for the chosen place; a late answer for another one is
    /// dropped.
    fn preview_retire(&mut self) {
        let Some(d) = self.retire_dialog.as_mut() else { return };
        (d.plan, d.error) = (None, None);
        let (id, to) = (d.id.clone(), d.to.clone());
        let params = d.params(true);
        self.conn.request(METHOD, params, move |s, reply| {
            let Some(d) = s.retire_dialog.as_mut().filter(|d| d.id == id && d.to == to) else { return };
            match reply.and_then(|v| {
                serde_json::from_value::<OrchestratorRetired>(v)
                    .map_err(|e| lazyagent_proto::ClientError::Decode(e.to_string()))
            }) {
                Ok(p) => d.plan = Some(p),
                Err(e) => d.error = Some(format!("Cannot retire it: {e}")),
            }
        });
    }

    /// The orchestrators in the tree changed: a selected project or part
    /// that left it (retired here or elsewhere) gives its place to main,
    /// and a dialog about it closes.
    pub fn after_retired(&mut self, gone: &[String]) {
        if self.selected.as_ref().is_some_and(|s| gone.iter().any(|id| orch_key(id) == *s)) {
            self.selected = Some(orch_key("main"));
        }
        let about = |id: &str| gone.iter().any(|g| g == id);
        if self.retire_dialog.as_ref().is_some_and(|d| !d.busy && about(&d.id)) {
            self.retire_dialog = None;
        }
        for id in gone {
            self.fold_card(id, false);
        }
    }
}

/// Draws the dialog, if open, and sends the retirement.
pub fn show(ctx: &egui::Context, s: &mut State) {
    let Some(mut d) = s.retire_dialog.take() else { return };
    let t = s.theme;
    let (mut close, mut submit, mut changed) = (false, false, false);
    let modal = egui::Modal::new(egui::Id::unique("lazyagent-retire")).show(ctx, |ui: &mut Ui| {
        ui.set_width(460.0);
        ui.label(RichText::new(format!("Retire {}?", d.title)).strong().size(15.0));
        ui.add_space(4.0);
        ui.horizontal(|ui| {
            ui.label("Its open items go to");
            ui.add_enabled_ui(!d.busy, |ui| {
                let shown = d.title_of(&d.to).to_string();
                let before = d.to.clone();
                let combo = egui::ComboBox::from_id_salt("retire-items-to").selected_text(shown).show_ui(ui, |ui| {
                    for (id, title) in &d.targets {
                        ui.selectable_value(&mut d.to, id.clone(), title);
                    }
                });
                combo
                    .response
                    .widget_info(|| egui::WidgetInfo::labeled(egui::Role::ComboBox, true, "its open items go to"));
                changed = d.to != before;
            });
        });
        ui.add_space(4.0);
        match &d.plan {
            Some(p) => {
                for line in lines(&d, p) {
                    ui.label(line);
                }
            }
            None if d.error.is_none() => {
                ui.label(RichText::new("Reading what it would do…").color(t.muted));
            }
            None => {}
        }
        ui.add_space(4.0);
        ui.label(
            RichText::new("Its folder, branches, worktrees and workers stay. Its id is not used again.")
                .small()
                .color(t.muted),
        );
        if let Some(e) = &d.error {
            ui.label(RichText::new(e).color(t.red));
        }
        ui.add_space(6.0);
        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
            let ok = d.plan.is_some() && !d.busy;
            let text = RichText::new(if d.busy { "Retiring…" } else { "Retire" }).strong().color(t.red);
            if ui.add_enabled(ok, egui::Button::new(text)).clicked() {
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
    if submit && !changed {
        (d.busy, d.error) = (true, None);
        let params = d.params(false);
        let (id, title, to) = (d.id.clone(), d.title.clone(), d.title_of(&d.to).to_string());
        s.retire_dialog = Some(d);
        s.conn.request(METHOD, params, move |s, reply| match reply {
            Ok(v) => {
                s.retire_dialog = None;
                let done = serde_json::from_value::<OrchestratorRetired>(v).ok();
                let n = done.as_ref().map_or(0, |r| r.items.len());
                let mut text = format!("Retired {title}");
                if n > 0 {
                    text.push_str(&format!("; {} to {to}", plural(n, "open item")));
                }
                s.toast(Severity::Info, text);
                let gone = done.map(|r| r.retired).filter(|r| !r.is_empty()).unwrap_or_else(|| vec![id]);
                s.after_retired(&gone);
                s.fetch_hierarchy();
            }
            Err(e) => match &mut s.retire_dialog {
                Some(d) => {
                    d.busy = false;
                    d.error = Some(format!("Could not retire it: {e}"));
                }
                None => s.toast(Severity::Error, format!("Could not retire {title}: {e}")),
            },
        });
        return;
    }
    s.retire_dialog = Some(d);
    if changed {
        s.preview_retire();
    }
}
