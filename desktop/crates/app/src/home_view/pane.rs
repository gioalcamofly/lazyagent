//! The detail pane of a wide Home (docs/design/home-items.md, "Detail
//! pane"): the open card as a schematic page, top to bottom: a header
//! (kind, age, title, summary, the PR's pipeline), the next step with its
//! actions, the agent's notes (on `n`), what the item asks, the facts as a
//! grid, and the other actions. Three type sizes only; colour says state.

use egui::text::LayoutJob;

use super::*;
use crate::notes_view::{NotesDoc, NotesKey};

/// The title.
const TITLE: f32 = 20.0;
/// Body text: the summary, the next step, the facts' values.
pub(super) const BODY: f32 = 13.0;
/// Labels: the facts' names, ages, keys.
pub(super) const LABEL: f32 = 11.5;
/// Section headers: bold caps, spaced.
const HEAD: f32 = 10.5;
/// The facts' label column (points).
const LABEL_W: f32 = 88.0;
/// Between blocks (points).
const GAP: f32 = 18.0;
/// The header's width from which Open full page fits beside Close (points).
const FULL_PAGE_BESIDE: f32 = 390.0;
/// At most this many lines per notes section.
pub const NOTES_PER_SECTION: usize = 3;

/// Between muted and text: the summary's grey.
fn mid(t: &Theme) -> Color32 {
    let (a, b) = (t.text, t.muted);
    let m = |x: u8, y: u8| ((x as u16 + y as u16) / 2) as u8;
    Color32::from_rgb(m(a.r(), b.r()), m(a.g(), b.g()), m(a.b(), b.b()))
}

fn dark(t: &Theme) -> bool {
    t.kind == crate::theme::ThemeKind::Dark
}

/// A section header: small bold caps, spaced, muted (or `color`).
pub(super) fn header(ui: &mut Ui, text: &str, color: Color32) {
    ui.label(RichText::new(text).size(HEAD).strong().extra_letter_spacing(1.0).color(color));
    ui.add_space(4.0);
}

/// One row of a label/value grid: the label muted in its column, the value
/// beside it, wrapped.
fn row(ui: &mut Ui, t: &Theme, label: &str, add: impl FnOnce(&mut Ui)) {
    ui.horizontal_top(|ui| {
        ui.allocate_ui_with_layout(Vec2::new(LABEL_W, 0.0), Layout::top_down(Align::Min), |ui| {
            ui.set_width(LABEL_W);
            // On the value's baseline (it is a size larger).
            ui.add_space(1.5);
            ui.label(RichText::new(label).size(LABEL).color(t.muted));
        });
        ui.vertical(|ui| {
            ui.spacing_mut().item_spacing.y = 2.0;
            add(ui);
        });
    });
}

fn value(ui: &mut Ui, text: impl Into<String>, color: Color32) {
    ui.add(egui::Label::new(RichText::new(text.into()).size(BODY).color(color)).wrap());
}

/// A text in pieces of their own colour, as one label.
fn job(parts: &[(&str, Color32, f32, bool)]) -> LayoutJob {
    let mut j = LayoutJob::default();
    for (text, color, size, strong) in parts {
        let font = egui::FontId::proportional(*size);
        let mut f = egui::TextFormat::simple(font, *color);
        if *strong {
            f.extra_letter_spacing = 0.2;
        }
        j.append(text, 0.0, f);
    }
    j
}

/// "Open PR  (p)" → ("Open PR", "p").
pub fn split_key(text: &str) -> (&str, Option<&str>) {
    match text.rsplit_once("  (") {
        Some((what, key)) if key.ends_with(')') => (what, Some(&key[..key.len() - 1])),
        _ => (text, None),
    }
}

#[derive(Clone, Copy, PartialEq)]
enum Look {
    Primary,
    Secondary,
    Quiet,
}

/// A button in the pane's look, its key after a dot in a softer colour.
fn key_button(ui: &mut Ui, t: &Theme, b: &Button, look: Look) -> egui::Response {
    let (what, key) = split_key(&b.text);
    let size = if look == Look::Quiet { LABEL } else { BODY };
    let (fg, soft) = match look {
        Look::Primary => (Color32::WHITE, Color32::from_white_alpha(190)),
        _ => (t.text, t.muted),
    };
    let mut parts = vec![(what, fg, size, look == Look::Primary)];
    if let Some(k) = key {
        parts.push((" · ", soft, size, false));
        parts.push((k, soft, size, false));
    }
    let button = egui::Button::new(job(&parts));
    let button = match look {
        Look::Primary => button.fill(t.primary).stroke(egui::Stroke::new(1.0, t.primary)),
        Look::Secondary => button.fill(t.surface).stroke(egui::Stroke::new(1.0, t.border)),
        Look::Quiet => button.fill(Color32::TRANSPARENT).stroke(egui::Stroke::new(1.0, t.border)),
    };
    let mut r = ui.add_enabled(b.enabled, button);
    if let Some(h) = b.hover {
        r = if b.enabled { r.on_hover_text(h) } else { r.on_disabled_hover_text(h) };
    }
    r
}

// --- The pipeline ---------------------------------------------------------------

/// Where a step of the PR's way is.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Step {
    Done,
    Doing,
    Failed,
    /// What the card asks now.
    Current,
    Todo,
}

impl Step {
    pub fn glyph(self) -> &'static str {
        match self {
            Step::Done => "●",
            Step::Doing => "◐",
            Step::Failed => "✖",
            Step::Current => "◆",
            Step::Todo => "○",
        }
    }
}

/// The steps of the line's way to merge that apply, each with where it is:
/// commits, PR, CI, your review, peer, QA, merge. Without a PR only the
/// commits, while an agent works on them; nothing for a line with no row.
pub fn pipeline(l: &Line) -> Vec<(&'static str, Step)> {
    let Some(row) = &l.row else { return vec![] };
    let kind = l.top.as_ref().map(|t| t.kind.as_str()).unwrap_or("");
    let verb = l.verb();
    let running = row.agents.iter().any(|a| a.status == "running");
    let Some(pr) = &row.pr else {
        // No PR yet: the commits, while an agent makes them.
        return if running && row.branch.is_some() { vec![("commits", Step::Doing)] } else { vec![] };
    };
    let merged = pr.state == "MERGED";
    let mut out = vec![("commits", Step::Done)];
    out.push(("PR", if pr.draft { Step::Doing } else { Step::Done }));
    out.push((
        "CI",
        match pr.ci.as_str() {
            "green" => Step::Done,
            "running" | "pending" => Step::Doing,
            "red" => Step::Failed,
            _ => Step::Todo,
        },
    ));
    if let Some(a) = l.approvable().or(row.approvable.as_ref()) {
        out.push(("your review", if a.approved { Step::Done } else { Step::Todo }));
    }
    out.push((
        "peer",
        match (pr.draft, pr.review.as_str()) {
            (_, "APPROVED") => Step::Done,
            (_, "CHANGES_REQUESTED") => Step::Failed,
            (false, "REVIEW_REQUIRED") => Step::Doing,
            _ => Step::Todo,
        },
    ));
    let qa = row.tracker.as_ref().map(|t| t.state.to_lowercase()).unwrap_or_default();
    out.push((
        "QA",
        if merged || qa.contains("qa complete") || qa.contains("done") || qa.contains("deploy") {
            Step::Done
        } else if qa.contains("qa") {
            Step::Doing
        } else {
            Step::Todo
        },
    ));
    out.push(("merge", if merged { Step::Done } else { Step::Todo }));
    // What the card asks now is the current step.
    let current = match (kind, verb) {
        (_, "Review") if l.approvable().is_some() => Some("your review"),
        (_, "Merge") => Some("merge"),
        ("ci" | "ci_failed" | "ci_policy", _) => Some("CI"),
        ("conflict", _) => Some("PR"),
        ("review", _) => Some("peer"),
        _ => None,
    };
    if let Some(c) = current
        && let Some(s) = out.iter_mut().find(|(w, _)| *w == c)
    {
        s.1 = Step::Current;
    }
    out
}

fn pipeline_ui(ui: &mut Ui, t: &Theme, steps: &[(&'static str, Step)], kind: Color32) {
    if steps.is_empty() {
        return;
    }
    ui.add_space(8.0);
    ui.horizontal_wrapped(|ui| {
        ui.spacing_mut().item_spacing.x = 4.0;
        for (i, (word, step)) in steps.iter().enumerate() {
            if i > 0 {
                ui.label(RichText::new("─").size(LABEL).color(t.border));
            }
            let color = match step {
                Step::Done => t.green,
                Step::Doing => t.yellow,
                Step::Failed => t.red,
                Step::Current => kind,
                Step::Todo => t.muted,
            };
            let word_color = match step {
                Step::Current => kind,
                Step::Todo => t.muted,
                _ => t.text,
            };
            let text = format!("{} ", step.glyph());
            let strong = *step == Step::Current;
            let size = if strong { BODY } else { LABEL + 0.5 };
            ui.label(job(&[(&text, color, size, false), (word, word_color, size, strong)]));
        }
    });
}

// --- Next step ------------------------------------------------------------------

/// What to do now, in one sentence: the leading action and why it needs
/// you; an open brief behind it is said too.
pub fn next_step(c: &LineCtx, l: &Line) -> String {
    let kind = l.top.as_ref().map(|t| t.kind.as_str()).unwrap_or("");
    let pr = l.row.as_ref().and_then(|r| r.pr.as_ref());
    let pr_name = pr.map(|p| format!("{}PR #{}", if p.draft { "draft " } else { "" }, p.number));
    let mut text = if l.ghost.is_some() {
        "Answer the brief below.".to_string()
    } else if l.top.is_none() {
        match l.ball.as_str() {
            "agent" => "Nothing for you now: the agent is on it.".to_string(),
            "others" => format!("Nothing for you now: {}.", humanize(&l.state)),
            "done" => "Done: nothing left to do.".to_string(),
            _ => format!("{}.", capital(&humanize(&l.state))),
        }
    } else {
        match (kind, l.verb()) {
            ("approval", _) => "Approve or deny what the agent asks to run.".to_string(),
            ("question" | "turn_question", _) => "Answer the agent's question.".to_string(),
            ("decision", _) => "Answer the brief below: pick an option.".to_string(),
            ("ci" | "ci_failed" | "ci_policy", _) => {
                "CI failed: send the failure to the branch's agent, or look at it yourself.".to_string()
            }
            ("conflict", _) => "The branch conflicts with its base: have it merged and resolved.".to_string(),
            ("review", _) => "Changes were requested: have them addressed.".to_string(),
            ("review_request", _) => match &pr_name {
                Some(p) => format!("Review the teammate's {p} on GitHub."),
                None => "Review the teammate's PR on GitHub.".to_string(),
            },
            (_, "Review") if l.seen_sha().is_some() => {
                "Read the summary, then take it as seen (⇧S), or review the PR yourself.".to_string()
            }
            (_, "Review") => match (&pr_name, l.risk().and_then(|r| r.verdict.as_ref()).filter(|v| !v.stale)) {
                (Some(p), Some(v)) if v.verdict == "NOT_READY" => {
                    format!("The {p} is not ready for your review: it goes back to its agent.")
                }
                (Some(p), Some(v)) if v.critical_paths > 0 => {
                    let s = if v.critical_paths == 1 { "" } else { "s" };
                    format!("Review the {} critical path{s} of the {p}, then approve it (⇧A).", v.critical_paths)
                }
                (Some(p), _) => format!("Review the {p}, then approve it (⇧A)."),
                (None, _) => "Review the work, then approve it.".to_string(),
            },
            (_, "Merge") => match &pr_name {
                Some(p) => format!("Merge {p} on GitHub."),
                None => "Merge it.".to_string(),
            },
            (_, verb) => format!("{verb}: {}.", inbox_fact(c, l)),
        }
    };
    if l.top.as_ref().is_none_or(|t| t.kind != "decision")
        && let Some((_, brief)) = l.open_brief()
    {
        match brief {
            Some(d) => text.push_str(&format!(" A brief is open: {}", d.brief.question)),
            None => text.push_str(" A brief is open too."),
        }
    }
    text
}

pub(super) fn capital(s: &str) -> String {
    let mut c = s.chars();
    match c.next() {
        Some(f) => f.to_uppercase().chain(c).collect(),
        None => String::new(),
    }
}

// --- Notes ----------------------------------------------------------------------

/// The notes' sections the pane shows, in order, with their items: one
/// line each (a checkbox kept as `[ ]` / `[x]`).
pub fn note_sections(text: &str) -> Vec<(String, Vec<String>)> {
    let mut out: Vec<(String, Vec<String>)> = vec![];
    for line in text.lines() {
        let line = line.trim_end();
        if let Some(h) = line.strip_prefix("## ") {
            out.push((h.trim().to_string(), vec![]));
            continue;
        }
        let Some((_, items)) = out.last_mut() else { continue };
        let s = line.trim();
        if s.is_empty() || s.starts_with('#') || s.starts_with("<!--") {
            continue;
        }
        let item = s.strip_prefix("- ").or_else(|| s.strip_prefix("* ")).unwrap_or(s);
        if !item.is_empty() {
            items.push(item.to_string());
        }
    }
    out.retain(|(_, items)| !items.is_empty());
    out
}

/// The pane's label of a notes section, when it shows it.
fn notes_label(section: &str) -> Option<&'static str> {
    let s = section.to_lowercase();
    if s.starts_with("goal") {
        Some("Goal")
    } else if s.starts_with("decision") {
        Some("Decisions")
    } else if s.starts_with("doubt") {
        Some("Doubts")
    } else if s.starts_with("pending") {
        Some("Pending")
    } else if s.starts_with("constraint") || s.contains("don't touch") || s.contains("do not touch") {
        Some("Don't touch")
    } else {
        None
    }
}

/// A doubt that is about the open brief: it names its id or the brief, or
/// shares three long words with its question.
pub fn doubt_on_brief(doubt: &str, id: &str, question: Option<&str>) -> bool {
    let d = doubt.to_lowercase();
    if d.contains(&id.to_lowercase()) || d.contains("brief") {
        return true;
    }
    let words = |s: &str| -> std::collections::HashSet<String> {
        s.split(|c: char| !c.is_alphanumeric()).filter(|w| w.len() >= 5).map(str::to_lowercase).collect()
    };
    question.is_some_and(|q| words(&d).intersection(&words(q)).count() >= 3)
}

fn notes_ui(ui: &mut Ui, c: &LineCtx, l: &Line, doc: &NotesDoc, acts: &mut Vec<Act>) {
    let t = c.t;
    let Some(meta) = &doc.meta else { return };
    ui.horizontal(|ui| {
        header(ui, "AGENT NOTES", t.muted);
        ui.with_layout(Layout::right_to_left(Align::Min), |ui| {
            let when = format!("{} · {} ago", meta.agent_id, home::age(c.now - meta.updated_at));
            ui.label(RichText::new(when).size(LABEL).color(t.muted));
        });
    });
    let brief = l.open_brief().map(|(id, d)| (id, d.map(|d| d.brief.question.clone())));
    for (section, items) in note_sections(&doc.base_text) {
        let Some(label) = notes_label(&section) else { continue };
        let rest = items.len().saturating_sub(NOTES_PER_SECTION);
        row(ui, t, label, |ui| {
            for item in items.iter().take(if label == "Goal" { 1 } else { NOTES_PER_SECTION }) {
                let line = |ui: &mut Ui, text: &str, color: Color32| {
                    ui.add(egui::Label::new(RichText::new(text).size(BODY).color(color)).truncate());
                };
                match label {
                    "Goal" => line(ui, item, t.text),
                    "Pending" => {
                        let (glyph, color, text) = match item.split_at_checked(3) {
                            Some(("[x]" | "[X]", rest)) => ("✔", t.green, rest.trim()),
                            Some(("[ ]", rest)) => ("○", t.muted, rest.trim()),
                            _ => ("○", t.muted, item.as_str()),
                        };
                        ui.horizontal(|ui| {
                            ui.spacing_mut().item_spacing.x = 6.0;
                            ui.label(RichText::new(glyph).size(BODY).color(color));
                            line(ui, text, t.text);
                        });
                    }
                    "Doubts" => {
                        ui.horizontal(|ui| {
                            ui.spacing_mut().item_spacing.x = 6.0;
                            ui.label(RichText::new("•").size(BODY).color(t.accent));
                            let on_brief =
                                brief.as_ref().filter(|(id, q)| doubt_on_brief(item, id, q.as_deref())).is_some();
                            if on_brief
                                && ui
                                    .link(RichText::new("brief ▸").size(LABEL).color(t.primary))
                                    .on_hover_text("Open the brief (v)")
                                    .clicked()
                            {
                                acts.push(Act::BriefOpen(l.clone()));
                            }
                            line(ui, item, t.accent);
                        });
                    }
                    "Don't touch" => {
                        ui.horizontal(|ui| {
                            ui.spacing_mut().item_spacing.x = 6.0;
                            ui.label(RichText::new("•").size(BODY).color(t.muted));
                            line(ui, item, t.muted);
                        });
                    }
                    _ => {
                        ui.horizontal(|ui| {
                            ui.spacing_mut().item_spacing.x = 6.0;
                            ui.label(RichText::new("•").size(BODY).color(t.muted));
                            line(ui, item, t.text);
                        });
                    }
                }
            }
            if rest > 0 && label != "Goal" {
                ui.label(RichText::new(format!("+{rest} more")).size(LABEL).color(t.muted));
            }
        });
    }
    ui.add_space(2.0);
    if ui
        .link(RichText::new("All notes ▸").size(LABEL).color(t.primary))
        .on_hover_text("The full notes, beside the agent's terminal")
        .clicked()
    {
        acts.push(Act::Notes(l.clone()));
    }
}

// --- Facts ----------------------------------------------------------------------

fn ci_color(t: &Theme, ci: &str) -> (Color32, &'static str) {
    match ci {
        "green" => (t.green, "passing"),
        "running" | "pending" => (t.yellow, "running"),
        "red" => (t.red, "failing"),
        _ => (t.muted, "none"),
    }
}

fn agent_color(t: &Theme, status: &str) -> Color32 {
    match status {
        "running" => t.yellow,
        "completed" => t.green,
        "waiting_for_user" | "waiting_for_approval" => t.accent,
        "error" | "possibly_hanged" => t.red,
        _ => t.muted,
    }
}

/// A facts row's value, drawn (a link may act).
type Fact<'a> = Box<dyn FnOnce(&mut Ui, &mut Vec<Act>) + 'a>;

fn facts_ui(ui: &mut Ui, c: &LineCtx, l: &Line, acts: &mut Vec<Act>) -> bool {
    let t = c.t;
    let Some(r) = &l.row else { return false };
    let mut rows: Vec<(&str, Fact)> = vec![];
    if let Some(pr) = &r.pr {
        let url = l.url.clone();
        let state = if pr.state == "MERGED" {
            "merged"
        } else if pr.state == "CLOSED" {
            "closed"
        } else if pr.draft {
            "draft"
        } else {
            "ready"
        };
        rows.push((
            "PR",
            Box::new(move |ui, acts| {
                ui.horizontal(|ui| {
                    ui.spacing_mut().item_spacing.x = 6.0;
                    let link = ui.link(RichText::new(format!("#{}", pr.number)).size(BODY).color(t.primary));
                    if let Some(url) = url
                        && link.on_hover_text(&url).clicked()
                    {
                        acts.push(Act::Pr(url));
                    }
                    ui.label(RichText::new(state).size(BODY).color(t.text));
                });
            }),
        ));
        let (color, word) = ci_color(t, &pr.ci);
        let mut text = word.to_string();
        if pr.ci == "red"
            && let Some(failed) = detail::ci_job(c, l)
        {
            text.push_str(&format!(" · {failed}"));
        }
        if let Some(note) = l.ci_note() {
            text.push_str(&format!(" ({note})"));
        }
        rows.push((
            "CI",
            Box::new(move |ui, _| {
                ui.label(job(&[("● ", color, BODY, false), (&text, t.text, BODY, false)]));
            }),
        ));
        let mut review = vec![];
        if let Some(a) = l.approvable() {
            review.push(if a.approved {
                format!("you approved {}", &a.sha[..a.sha.len().min(7)])
            } else {
                "yours to do".to_string()
            });
        }
        let peer = detail::review_words(pr);
        if !peer.is_empty() {
            review.push(peer);
        }
        if let Some(rr) = &r.review_request {
            let mut s = format!("asked of you {} ago", home::age(c.now - rr.requested_at));
            if let Some(team) = &rr.team {
                s.push_str(&format!(" through {team}"));
            }
            review.push(s);
        }
        if !review.is_empty() {
            rows.push(("Review", Box::new(move |ui, _| value(ui, review.join(" · "), t.text))));
        }
    }
    if !r.agents.is_empty() {
        rows.push((
            "Agents",
            Box::new(move |ui, _| {
                for a in &r.agents {
                    let status = humanize(store::status_text(&a.status));
                    let age = home::age(c.now - a.since);
                    ui.label(job(&[
                        (&a.id, t.text, BODY, false),
                        ("  ", t.text, BODY, false),
                        (&status, agent_color(t, &a.status), BODY, false),
                        (&format!(" · {age}"), t.muted, LABEL, false),
                    ]));
                }
            }),
        ));
    }
    if let Some(o) = &r.owner {
        // The orchestrator that owns it (feature hierarchy): its path and
        // title, in its project's colour.
        let (text, color) = match o.path.first() {
            None => ("main".to_string(), t.cyan),
            Some(top) => (format!("{} · {}", o.path.join(" › "), o.title), t.project_color(top)),
        };
        rows.push(("Owner", Box::new(move |ui, _| value(ui, text, color))));
    }
    if let Some(e) = &r.escalated {
        let text =
            if e.via.len() > 1 { format!("by {} · {}", e.by, e.via.join(" › ")) } else { format!("by {}", e.by) };
        rows.push(("Escalated", Box::new(move |ui, _| value(ui, text, t.yellow))));
    }
    if let Some(p) = &r.project {
        rows.push(("Project", Box::new(move |ui, _| value(ui, &p.title, t.project_color(&p.id)))));
    }
    if !r.waits_on.is_empty() {
        let text = r
            .waits_on
            .iter()
            .map(|w| if w.state == "review" { format!("{} (in review)", w.title) } else { w.title.clone() })
            .collect::<Vec<_>>()
            .join(", ");
        rows.push(("Waits on", Box::new(move |ui, _| value(ui, text, t.text))));
    }
    if let Some(tr) = &r.tracker {
        let stale = if tr.stale { format!(" ({} ago)", home::age(c.now - tr.at)) } else { String::new() };
        let text = format!("{}: {}{stale}", tr.key, tr.state);
        rows.push(("Task", Box::new(move |ui, _| value(ui, text, t.text))));
    }
    if let Some(f) = &r.feeder {
        let mut text = f["source"].as_str().unwrap_or("a feeder").to_string();
        if let Some(p) = f["priority"].as_str().filter(|p| *p != "medium") {
            text.push_str(&format!(" · {p} priority"));
        }
        rows.push(("From", Box::new(move |ui, _| value(ui, text, t.text))));
    }
    let said = l.items().iter().any(|i| i.kind == "report") && l.report().is_some();
    if let Some(note) = r.note.as_ref().filter(|_| !said) {
        let text = format!("\"{}\" · {} ago", note.text, home::age(c.now - note.at));
        rows.push(("Agent says", Box::new(move |ui, _| value(ui, text, t.text))));
    }
    if let Some(g) = &r.gesture {
        let text = gesture_text(g, c.now);
        rows.push(("Yours", Box::new(move |ui, _| value(ui, text, t.purple))));
    }
    if rows.is_empty() {
        return false;
    }
    header(ui, "FACTS", t.muted);
    for (label, add) in rows {
        row(ui, t, label, |ui| add(ui, acts));
    }
    true
}

// --- The pane -------------------------------------------------------------------

/// The open card, in the pane on the right of a wide Home; `notes` is the
/// card's agent's notes when it keeps some, and whether they show.
pub(super) fn pane_ui(
    ui: &mut Ui,
    c: &LineCtx,
    line: Option<&Line>,
    notes: Option<(&NotesDoc, bool)>,
    forms: &mut Forms,
    acts: &mut Vec<Act>,
) {
    let t = c.t;
    let Some(l) = line else {
        ui.add_space(24.0);
        ui.label(RichText::new("Open a card (a click, or Enter) to see it here.").color(t.muted));
        ui.label(
            RichText::new("Its brief and options, the CI's failure, the timeline and every action.")
                .small()
                .color(t.muted),
        );
        return;
    };
    egui::Frame::new().inner_margin(egui::Margin { left: 10, right: 16, top: 14, bottom: 20 }).show(ui, |ui| {
        ui.set_width(ui.available_width());
        ui.spacing_mut().item_spacing.y = 4.0;
        head_ui(ui, c, l, false, acts);
        ui.add_space(GAP);
        body_ui(ui, c, l, notes, forms, false, acts);
    });
}

/// Everything under the header, in the pane or on the line's own `page`
/// (there the review card has two columns, with the room for them).
pub(super) fn body_ui(
    ui: &mut Ui,
    c: &LineCtx,
    l: &Line,
    notes: Option<(&NotesDoc, bool)>,
    forms: &mut Forms,
    page: bool,
    acts: &mut Vec<Act>,
) {
    let t = c.t;
    let focus = std::mem::take(&mut forms.focus);
    // Before the next step: what was done, and how closely to look.
    if review::review_ui(ui, c, l, page, acts) {
        ui.add_space(GAP);
    }
    next_ui(ui, c, l, notes, forms, focus, acts);
    if let Some((doc, true)) = notes {
        ui.add_space(GAP);
        notes_ui(ui, c, l, doc, acts);
    }
    ask_ui(ui, c, l, forms, focus, acts);
    ui.add_space(GAP);
    if facts_ui(ui, c, l, acts) {
        ui.add_space(4.0);
    }
    // The skip list: why no agent was sent ([inbox] auto_delegate_skip_checks).
    if let Some(text) = l.row.as_ref().and_then(|r| r.auto_delegate.as_ref()) {
        ui.label(RichText::new(text).size(LABEL).color(t.yellow));
    }
    if let Some(u) = l.approval_unheard() {
        ui.label(RichText::new(&u.text).size(LABEL).color(t.yellow));
    }
    explain_block(ui, c, l);
    owner_block(ui, c, l, forms, focus, acts);
    others_ui(ui, c, l, notes.is_some(), acts);
    forms_block(ui, c, l, forms, focus, acts);
    ui.add_space(GAP);
    let more = detail::more_open(ui, l);
    let id = egui::Id::unique(("home-more", l.sel()));
    let text = if more { "Show less ▾".to_string() } else { format!("Show more ▸  {}", more_words(c, l)) };
    if ui.add(egui::Button::new(RichText::new(text).size(LABEL).color(t.muted)).frame(false)).clicked() {
        ui.data_mut(|d| d.insert_temp(id, !more));
    }
    if more {
        items_block(ui, c, l, forms, acts);
        timeline_block(ui, c, l);
        moved_lines(ui, c, l);
    }
}

/// What "Show more" holds, in words.
fn more_words(c: &LineCtx, l: &Line) -> String {
    let mut words = vec![];
    if l.items().len() > 1 {
        words.push(format!("{} items", l.items().len()));
    }
    if let Some(tl) = c.timelines.get(&l.key).filter(|tl| !tl.entries.is_empty()) {
        words.push(format!("{} since you looked", tl.entries.len()));
    }
    if words.is_empty() {
        words.push("the timeline".to_string());
    }
    words.join(" · ")
}

/// The kind, the zone and age, the title, the summary and the PR's way. On
/// the line's `page` there is no Close: the page has its own way back.
pub(super) fn head_ui(ui: &mut Ui, c: &LineCtx, l: &Line, page: bool, acts: &mut Vec<Act>) {
    let t = c.t;
    let shown = if l.ghost.is_some() { Zone::Deep } else { l.zone };
    let (_, kind, _) = card::icon_of(c, l, shown);
    let full = (!page && l.has_review()).then(|| {
        let key = match (l.v_opens_page(c.decision_view), l.enter_opens_page()) {
            (true, _) => "  (v)",
            (false, true) => "  (Enter)",
            _ => "",
        };
        let mut b = button(format!("Open full page{key}"), Act::PageOpen(l.clone()));
        b.hover = Some("The summary, the critical paths and the questions, with room to read them");
        b
    });
    // A narrow pane has no room for it beside Close: a row of its own.
    let beside = ui.available_width() >= FULL_PAGE_BESIDE;
    ui.horizontal(|ui| {
        let (word, _) = card::status_word(c, l, shown);
        let word = if word.is_empty() { zone_name(shown).to_string() } else { word };
        let tint = kind.gamma_multiply(if dark(t) { 0.2 } else { 0.14 });
        egui::Frame::new().fill(tint).corner_radius(3).inner_margin(egui::Margin::symmetric(6, 2)).show(ui, |ui| {
            ui.label(RichText::new(word.to_uppercase()).size(HEAD).strong().extra_letter_spacing(1.0).color(kind));
        });
        let since = if l.top.is_some() { l.top.as_ref().map_or(l.changed_at, |t| t.since) } else { l.changed_at };
        ui.label(
            RichText::new(format!("{} · {}", zone_name(shown), home::age(c.now - since))).size(LABEL).color(t.muted),
        );
        if page {
            return;
        }
        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
            let close = Button { text: "Close  (Esc)".into(), hover: None, enabled: true, more: false, act: Act::Fold };
            if key_button(ui, t, &close, Look::Quiet).clicked() {
                acts.push(Act::Toggle(l.sel()));
            }
            if let Some(b) = full.as_ref().filter(|_| beside)
                && key_button(ui, t, b, Look::Quiet).clicked()
            {
                acts.push(Act::PageOpen(l.clone()));
            }
        });
    });
    if let Some(b) = full.as_ref().filter(|_| !beside) {
        ui.with_layout(Layout::top_down(Align::Max), |ui| {
            if key_button(ui, t, b, Look::Quiet).clicked() {
                acts.push(Act::PageOpen(l.clone()));
            }
        });
    }
    ui.add_space(6.0);
    ui.add(egui::Label::new(RichText::new(card::title(l)).size(TITLE).strong().color(t.text)).wrap());
    if let Some(s) = summary(l) {
        ui.add(egui::Label::new(RichText::new(s).size(BODY).color(mid(t))).wrap());
    }
    pipeline_ui(ui, t, &pipeline(l), kind);
}

/// The one line under the title: the PR's title, else what the item says.
pub fn summary(l: &Line) -> Option<String> {
    let top = l.top.as_ref()?;
    let label = top.label.trim();
    // "#24201 Skip new callers…": the number is in the facts.
    let label = match label.split_once(' ') {
        Some((n, rest)) if n.starts_with('#') && n[1..].chars().all(|c| c.is_ascii_digit()) => rest,
        _ => label,
    };
    let text = if !label.is_empty() && !label.starts_with("Agent ") && top.kind != "decision" {
        label.to_string()
    } else if !top.detail.is_empty() && !top.detail.starts_with("http") {
        humanize(&top.detail)
    } else {
        return None;
    };
    (text != l.name).then_some(text)
}

/// The next step: a tinted box with its sentence and the actions that do it.
fn next_ui(
    ui: &mut Ui,
    c: &LineCtx,
    l: &Line,
    notes: Option<(&NotesDoc, bool)>,
    forms: &mut Forms,
    focus: bool,
    acts: &mut Vec<Act>,
) {
    let t = c.t;
    let (fill, stroke) = if dark(t) {
        (t.primary.gamma_multiply(0.14), t.primary.gamma_multiply(0.55))
    } else {
        (t.primary.gamma_multiply(0.07), t.primary.gamma_multiply(0.45))
    };
    egui::Frame::new().fill(fill).stroke(egui::Stroke::new(1.0, stroke)).corner_radius(6).inner_margin(12).show(
        ui,
        |ui| {
            ui.set_width(ui.available_width());
            header(ui, "NEXT STEP", t.primary);
            value(ui, next_step(c, l), t.text);
            // An approval's Approve and Deny, a question's answer field.
            answer_block(ui, c, l, forms, focus, acts);
            ui.add_space(6.0);
            let (lead, _) = next_buttons(c, l, notes.is_some());
            if lead.is_empty() {
                return;
            }
            ui.horizontal_wrapped(|ui| {
                ui.spacing_mut().item_spacing = Vec2::new(6.0, 6.0);
                for (i, b) in lead.into_iter().enumerate() {
                    let look = if i == 0 && !l.answered() && is_main(l, &b) { Look::Primary } else { Look::Secondary };
                    if key_button(ui, t, &b, look).clicked() {
                        acts.push(b.act);
                    }
                }
            });
        },
    );
}

/// The line's main action (the first of the bar), not a secondary one
/// the next step adds.
fn is_main(l: &Line, b: &Button) -> bool {
    match b.act {
        Act::BriefOpen(_) | Act::PaneNotes(_) => false,
        Act::OwnerApprove(_) => l.approve_leads(),
        _ => true,
    }
}

/// The next step's buttons (the main action, View brief, Approve, Notes)
/// and the others', every action of the line once.
fn next_buttons(c: &LineCtx, l: &Line, notes: bool) -> (Vec<Button>, Vec<Button>) {
    let mut all = detail::ordered_buttons(c, l);
    // The pane's Notes shows them here; without any, the panel's stays.
    if notes {
        all.retain(|b| !matches!(b.act, Act::Notes(_)));
    }
    let mut lead = vec![];
    let main =
        all.iter().position(|b| !detail::rare(b) && (l.approve_leads() || !matches!(b.act, Act::OwnerApprove(_))));
    // On a line answered above, or with no agent alive, the terminal is no
    // next step.
    let main = main.filter(|i| l.terminal_leads() || !matches!(all[*i].act, Act::Open(_)));
    if let Some(i) = main {
        lead.push(all.remove(i));
    }
    if c.decision_view && l.open_brief().is_some() {
        lead.push(button("View brief  (v)", Act::BriefOpen(l.clone())));
    }
    if notes {
        let mut b = button("Notes  (n)", Act::PaneNotes(l.sel()));
        b.hover = Some("The agent's session notes, here");
        lead.push(b);
    }
    if let Some(i) = all.iter().position(|b| matches!(b.act, Act::OwnerApprove(_))) {
        lead.push(all.remove(i));
    }
    (lead, all)
}

/// What the item asks, in full: the brief and its options, the command, a
/// problem's section (the CI's log), the commits to review.
fn ask_ui(ui: &mut Ui, c: &LineCtx, l: &Line, forms: &mut Forms, focus: bool, acts: &mut Vec<Act>) {
    let t = c.t;
    let Some(top) = &l.top else { return };
    let brief = top.kind == "decision" && l.brief.is_some();
    let ask = l.ask_text().is_some() || top.attestation.is_some();
    let problem =
        l.items().iter().any(|i| detail::Problem::of(&i.kind).is_some()) || detail::Problem::of(&top.kind).is_some();
    let commits = l.review_commits().is_some();
    if !(brief || ask || problem || (commits && !brief)) {
        return;
    }
    ui.add_space(GAP);
    let title = if brief {
        "BRIEF"
    } else if problem {
        "PROBLEMS"
    } else if commits && !ask {
        "TO REVIEW"
    } else {
        "THE ASK"
    };
    header(ui, title, t.muted);
    if brief || ask {
        ask_block(ui, c, l, forms, focus, acts);
    }
    detail::problems(ui, c, l, detail::more_open(ui, l), acts);
}

/// The remaining actions, quiet, with their keys.
fn others_ui(ui: &mut Ui, c: &LineCtx, l: &Line, notes: bool, acts: &mut Vec<Act>) {
    let t = c.t;
    let (_, rest) = next_buttons(c, l, notes);
    if rest.is_empty() {
        return;
    }
    ui.add_space(GAP);
    header(ui, "OTHER ACTIONS", t.muted);
    ui.horizontal_wrapped(|ui| {
        ui.spacing_mut().item_spacing = Vec2::new(6.0, 6.0);
        for b in rest {
            if key_button(ui, t, &b, Look::Quiet).clicked() {
                acts.push(b.act);
            }
        }
    });
}

impl State {
    /// The notes key of a line's agent (its worktree, its agent).
    pub fn line_notes_key(&self, l: &Line) -> Option<NotesKey> {
        Some((l.place.clone()?, l.agent()?))
    }

    /// The line's agent's notes, when it wrote some (not the template).
    pub fn line_notes(&self, l: &Line) -> Option<&NotesDoc> {
        let doc = self.notes.get(&self.line_notes_key(l)?)?;
        doc.meta.as_ref().filter(|m| !m.empty && !m.text.trim().is_empty())?;
        Some(doc)
    }

    /// `n` in the pane, and its Notes button.
    pub fn toggle_pane_notes(&mut self, sel: &str) {
        let open = self.home.pane_notes.as_deref() == Some(sel);
        self.home.pane_notes = (!open).then(|| sel.to_string());
    }

    /// Reads the pane's card's agent notes (once, then on each new rev).
    pub fn fetch_pane_notes(&mut self) {
        if !self.notes_supported() {
            return;
        }
        let Some(l) = self.home.expanded.as_ref().and_then(|k| self.home.get(k)) else { return };
        let Some(key) = self.line_notes_key(l) else { return };
        if self.notes.get(&key).is_none_or(|d| d.wants_fetch()) {
            self.fetch_notes(&key);
        }
    }
}
