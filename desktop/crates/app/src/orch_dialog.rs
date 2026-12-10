//! "New project orchestrator" and "New part" (proposal 0015, "Create an
//! orchestrator"): the form, and `orchestrator_create` on Create. An engine
//! without that method gets a clear "not available" state: the form shows,
//! Create is off, and nothing is sent.

use eframe::egui::{self, Align, Key, Layout, Modifiers, RichText, TextEdit, Ui};
use serde_json::json;

use crate::app::{Severity, State};
use lazyagent_proto::types::HierarchyLimits;

/// The engine method this dialog calls.
pub const METHOD: &str = "orchestrator_create";

const MODELS: &[&str] = &["default", "opus", "sonnet", "haiku"];

#[derive(Debug, Clone, PartialEq)]
pub struct NewOrch {
    /// A project id for a part; None for a project.
    pub parent: Option<String>,
    /// A project with an epic (true) or a pseudo project.
    pub real: bool,
    pub title: String,
    pub epic: String,
    pub base: String,
    pub from: String,
    pub integration: bool,
    /// `commit` · `pr`.
    pub small_changes: &'static str,
    pub default_branch_changes: String,
    pub scope: String,
    pub model: &'static str,
    pub parts: u32,
    pub agents: u32,
    pub spawns: u32,
    /// The highest parts, agents and spawns a day the engine takes (its
    /// config's); 0 in the config means no cap.
    pub ceilings: [u32; 3],
    pub busy: bool,
    pub error: Option<String>,
    focused: bool,
}

impl NewOrch {
    #[cfg(test)]
    pub fn new(parent: Option<String>, from: String) -> NewOrch {
        NewOrch::with_limits(parent, from, None)
    }

    /// A new dialog whose limits start at the engine's (`orchestrator_list`
    /// limits: parts per project and the shares); a project's own limits
    /// only lower them.
    pub fn with_limits(parent: Option<String>, from: String, limits: Option<&HierarchyLimits>) -> NewOrch {
        let parts = limits.map_or(2, |l| l.max_parts_per_project);
        let shares = limits.and_then(|l| l.shares.as_ref());
        let agents = shares.map_or(6, |s| s.max_concurrent_agents);
        let spawns = shares.map_or(15, |s| s.max_spawns_per_day);
        NewOrch {
            parent,
            real: true,
            title: String::new(),
            epic: String::new(),
            base: String::new(),
            from,
            integration: true,
            small_changes: "commit",
            default_branch_changes: String::new(),
            scope: String::new(),
            model: "default",
            parts,
            agents,
            spawns,
            ceilings: [parts, agents, spawns],
            busy: false,
            error: None,
            focused: false,
        }
    }

    /// `orchestrator_create`'s parameters.
    pub fn params(&self) -> serde_json::Value {
        let model = (self.model != "default").then_some(self.model);
        let title = self.title.trim();
        if let Some(parent) = &self.parent {
            return json!({"level": "part", "parent": parent, "title": title, "scope": self.scope.trim(),
                          "model": model});
        }
        let mut p = json!({"level": "project", "kind": if self.real { "project" } else { "pseudo" },
                           "title": title, "model": model,
                           "small_changes": self.small_changes,
                           "limits": {"parts": self.parts, "agents": self.agents, "spawns_per_day": self.spawns}});
        let changes = self.default_branch_changes.trim();
        if !changes.is_empty() {
            p["default_branch_changes"] = json!(changes);
        }
        if self.real {
            let epic = self.epic.trim();
            if !epic.is_empty() {
                p["epic"] = json!(epic);
            }
            p["base_branch"] = json!(self.base.trim());
            p["from"] = json!(self.from.trim());
            p["integration_worktree"] = json!(self.integration);
        }
        p
    }

    /// Why Create is off, or None.
    fn missing(&self) -> Option<&'static str> {
        if self.title.trim().is_empty() {
            return Some("A title is needed.");
        }
        if self.parent.is_none() && self.real && self.base.trim().is_empty() {
            return Some("A base branch is needed (or make it a pseudo project).");
        }
        None
    }
}

impl State {
    /// The engine can create orchestrators (another branch adds it).
    pub fn can_create_orch(&self) -> bool {
        self.has(METHOD)
    }

    pub fn open_new_orch(&mut self, parent: Option<String>) {
        let from = crate::dialogs::default_base(self.store.config.as_ref(), &self.store.worktrees);
        let limits = self.hierarchy.as_ref().and_then(|l| l.limits.as_ref());
        self.new_orch = Some(NewOrch::with_limits(parent, from, limits));
    }
}

fn field(ui: &mut Ui, label: &str, add: impl FnOnce(&mut Ui)) {
    ui.label(label);
    ui.horizontal(add);
    ui.end_row();
}

/// Draws the dialog, if open, and sends it on Create.
pub fn show(ctx: &egui::Context, s: &mut State) {
    let Some(mut d) = s.new_orch.take() else { return };
    let t = s.theme;
    let available = s.can_create_orch();
    let used = s.hierarchy.as_ref().and_then(|l| l.root.as_ref()).map(|r| r.children.len()).unwrap_or(0);
    let max = s.hierarchy.as_ref().and_then(|l| l.limits.as_ref()).map(|l| l.max_projects);
    let mut close = false;
    let mut submit = false;
    let part = d.parent.clone();
    let modal = egui::Modal::new(egui::Id::unique("lazyagent-new-orch")).show(ctx, |ui| {
        ui.set_width(520.0);
        let title = match &part {
            Some(p) => format!("New part of {p}"),
            None => "New project orchestrator".to_string(),
        };
        ui.label(RichText::new(title).strong().size(15.0));
        ui.add_space(6.0);
        if !available {
            ui.label(
                RichText::new(
                    "Not available: this engine cannot create orchestrators yet (no orchestrator_create). \
                     Update or restart the engine (File → Restart…).",
                )
                .color(t.yellow),
            );
            ui.add_space(4.0);
        }
        ui.add_enabled_ui(available && !d.busy, |ui| {
            egui::Grid::new("new-orch-grid").num_columns(2).spacing([10.0, 6.0]).show(ui, |ui| {
                if part.is_none() {
                    field(ui, "Kind", |ui| {
                        ui.radio_value(&mut d.real, true, "Project with epic");
                        ui.radio_value(&mut d.real, false, "Pseudo-project");
                    });
                }
                field(ui, "Title", |ui| {
                    let r = ui.add(TextEdit::singleline(&mut d.title).desired_width(300.0).hint_text("billing rework"));
                    if !d.focused {
                        r.request_focus();
                        d.focused = true;
                    }
                });
                if part.is_some() {
                    field(ui, "Scope", |ui| {
                        ui.add(TextEdit::singleline(&mut d.scope).desired_width(300.0).hint_text("one line"));
                    });
                } else if d.real {
                    field(ui, "Epic", |ui| {
                        ui.add(TextEdit::singleline(&mut d.epic).desired_width(300.0).hint_text("tracker link or key"));
                        ui.label(RichText::new("optional").small().color(t.muted));
                    });
                    field(ui, "Base", |ui| {
                        ui.add(TextEdit::singleline(&mut d.base).desired_width(150.0).hint_text("billing-rework"));
                        ui.label("from");
                        ui.add(TextEdit::singleline(&mut d.from).desired_width(110.0));
                    });
                    field(ui, "", |ui| {
                        ui.checkbox(&mut d.integration, "create integration worktree");
                    });
                } else {
                    field(ui, "", |ui| {
                        ui.label(RichText::new("PRs go to the default branch.").color(t.muted));
                    });
                }
                if part.is_none() {
                    field(ui, "Small changes", |ui| {
                        ui.radio_value(&mut d.small_changes, "commit", "commit to base");
                        ui.radio_value(&mut d.small_changes, "pr", "PR into base");
                    });
                    field(ui, "Changes to default branch", |ui| {
                        ui.add(
                            TextEdit::singleline(&mut d.default_branch_changes)
                                .desired_width(250.0)
                                .hint_text("database migrations"),
                        );
                    });
                }
                field(ui, "Model", |ui| {
                    egui::ComboBox::from_id_salt("new-orch-model").selected_text(d.model).show_ui(ui, |ui| {
                        for m in MODELS {
                            ui.selectable_value(&mut d.model, m, *m);
                        }
                    });
                    ui.label(RichText::new("workers: the orchestrator picks, ≤ ceiling").small().color(t.muted));
                });
                if part.is_none() {
                    field(ui, "Limits", |ui| {
                        ui.label("parts ≤");
                        let top = |c: u32, open: u32| if c == 0 { open } else { c };
                        let [parts, agents, spawns] = d.ceilings;
                        ui.add(egui::DragValue::new(&mut d.parts).range(0..=parts));
                        ui.label("agents ≤");
                        ui.add(egui::DragValue::new(&mut d.agents).range(1..=top(agents, 20)));
                        ui.label("spawns/day ≤");
                        ui.add(egui::DragValue::new(&mut d.spawns).range(1..=top(spawns, 100)));
                    });
                }
            });
        });
        let missing = d.missing();
        if let Some(e) = &d.error {
            ui.add_space(4.0);
            ui.label(RichText::new(e).color(t.red));
        }
        ui.add_space(8.0);
        ui.horizontal(|ui| {
            if part.is_none()
                && let Some(max) = max
            {
                ui.label(RichText::new(format!("{used} of {max} projects used")).small().color(t.muted));
            }
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                let ok = available && !d.busy && missing.is_none();
                let label = if d.busy { "Create…" } else { "Create" };
                let b = ui.add_enabled(ok, egui::Button::new(RichText::new(label).strong()));
                let b = match (available, missing) {
                    (false, _) => b.on_disabled_hover_text("Not available on this engine"),
                    (_, Some(m)) => b.on_disabled_hover_text(m),
                    _ => b,
                };
                if b.clicked() {
                    submit = true;
                }
                if ui.button("Cancel").clicked() {
                    close = true;
                }
            });
        });
        if ok_enter(ui) && available && missing.is_none() && !d.busy {
            submit = true;
        }
    });
    if modal.should_close() || close {
        return;
    }
    if submit {
        d.busy = true;
        d.error = None;
        let params = d.params();
        s.new_orch = Some(d);
        s.conn.request(METHOD, params, |s, reply| match reply {
            Ok(v) => {
                s.new_orch = None;
                // Params the engine took but does not apply yet (limits).
                let ignored: Vec<&str> =
                    v["ignored"].as_array().into_iter().flatten().filter_map(|x| x.as_str()).collect();
                let text = if ignored.is_empty() {
                    "Orchestrator created".to_string()
                } else {
                    format!("Orchestrator created; not applied yet: {}", ignored.join(", "))
                };
                s.toast(Severity::Info, text);
                s.fetch_hierarchy();
            }
            Err(e) => match &mut s.new_orch {
                Some(d) => {
                    d.busy = false;
                    d.error = Some(format!("Could not create it: {e}"));
                }
                None => s.toast(Severity::Error, format!("Could not create the orchestrator: {e}")),
            },
        });
        return;
    }
    s.new_orch = Some(d);
}

fn ok_enter(ui: &Ui) -> bool {
    ui.input_mut(|i| i.consume_key(Modifiers::NONE, Key::Enter))
}

#[cfg(test)]
mod tests {
    use super::*;
    use lazyagent_proto::types::HierarchyShares;

    #[test]
    fn limits_start_at_the_engines_shares() {
        let plain = NewOrch::new(None, "main".into());
        assert_eq!(plain.params()["limits"], json!({"parts": 2, "agents": 6, "spawns_per_day": 15}));
        let limits = HierarchyLimits {
            max_projects: 6,
            max_parts_per_project: 1,
            shares: Some(HierarchyShares { max_concurrent_agents: 3, max_spawns_per_day: 9 }),
        };
        let d = NewOrch::with_limits(None, "main".into(), Some(&limits));
        assert_eq!(d.params()["limits"], json!({"parts": 1, "agents": 3, "spawns_per_day": 9}));
        assert_eq!(d.ceilings, [1, 3, 9]);
    }
}
