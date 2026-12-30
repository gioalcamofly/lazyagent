//! The review card (feature `owner_review`): what the branch's agent says
//! it did, then the reviewer agent's verdict on the PR's head, with the
//! places to look at (each opens the worktree's diff there) and its
//! questions. The summary comes first whatever the verdict: with none, no
//! reviewer runs and nothing can be taken as seen.

use lazyagent_proto::types::{RiskRecord, RiskReview, RiskVerdict, StageOverride};

use super::pane::{BODY, LABEL, header};
use super::*;

/// The verdicts read so far, by work item: the verdict's id, and its record
/// once the engine answered.
pub type RiskRecords = std::collections::HashMap<String, (String, Option<Result<RiskRecord, String>>)>;

/// A verdict's colour, and what it asks of the user.
pub fn verdict_look(t: &Theme, verdict: &str) -> (Color32, &'static str) {
    match verdict {
        "AUTO_OK" => (t.green, "low risk: you can take it as seen"),
        "FOCUSED" => (t.yellow, "read the critical paths"),
        "FULL" => (t.accent, "read all of it"),
        "NOT_READY" => (t.muted, "not ready for your review yet"),
        _ => (t.muted, "the reviewer's verdict"),
    }
}

/// The verdict on the line's current head, for its badge.
pub fn current_verdict(l: &Line) -> Option<&str> {
    let v = l.risk()?.verdict.as_ref()?;
    (!v.stale && !l.done() && l.ghost.is_none()).then_some(v.verdict.as_str())
}

pub(super) fn badge(ui: &mut Ui, t: &Theme, verdict: &str) {
    let (color, what) = verdict_look(t, verdict);
    let tint = color.gamma_multiply(if t.kind == crate::theme::ThemeKind::Dark { 0.2 } else { 0.14 });
    let r = egui::Frame::new()
        .fill(tint)
        .corner_radius(3)
        .inner_margin(egui::Margin::symmetric(5, 1))
        .show(ui, |ui| ui.label(RichText::new(verdict).size(10.0).strong().color(color)))
        .response;
    r.on_hover_text(format!("Reviewer's verdict: {what}"));
}

/// Where the reviewer is, in words; empty with a verdict on this head.
pub fn state_text(risk: &RiskReview, summary: bool, now: f64) -> String {
    let again = risk.verdict.as_ref().is_some_and(|v| v.stale);
    let text = match risk.state.as_str() {
        "verdict" => return String::new(),
        "running" => {
            let since = risk.started_at.map(|at| format!(" · for {}", home::age(now - at))).unwrap_or_default();
            format!("{}{since}", risk.text)
        }
        "failed" => format!("The reviewer failed: {}", risk.text.trim_start_matches("no reviewer: ")),
        "waiting" if !summary => return "No summary yet, so no review.".into(),
        _ => risk.text.clone(),
    };
    match risk.state.as_str() {
        "running" | "waiting" if again => format!("New commit, re-reviewing: {text}"),
        _ => pane::capital(&text),
    }
}

/// `10-40`, `L10–L40`, `42`: the first and last line.
pub fn line_range(text: &str) -> Option<(u32, u32)> {
    let mut numbers = text.split(|c: char| !c.is_ascii_digit()).filter_map(|n| n.parse::<u32>().ok());
    let from = numbers.next().filter(|n| *n > 0)?;
    Some((from, numbers.next().filter(|to| *to >= from).unwrap_or(from)))
}

/// A question's `src/x.py:42`: the file and its lines.
pub fn file_line(text: &str) -> (&str, Option<(u32, u32)>) {
    match text.rsplit_once(':') {
        Some((path, lines)) if !path.is_empty() && line_range(lines).is_some() => (path, line_range(lines)),
        _ => (text, None),
    }
}

/// `draft: ignored here, "not ready" for the team`.
pub fn override_text(o: &StageOverride) -> String {
    let mut text = format!("{}: {} here", o.check, o.stage_value);
    if !o.team_value.is_empty() {
        text.push_str(&format!(", {} for the team", o.team_value));
    }
    text
}

/// `delta since abc1234 (your approval)`; none for a review of the whole PR.
pub fn delta_text(v: &RiskVerdict) -> Option<String> {
    let since = v.since.as_deref().filter(|s| !s.is_empty())?;
    let what = if v.since_kind.as_deref() == Some("approval") { "your approval" } else { "previous verdict" };
    Some(format!("delta since {} ({what})", since.get(..7).unwrap_or(since)))
}

fn small(ui: &mut Ui, text: impl Into<String>, color: Color32) {
    ui.add(egui::Label::new(RichText::new(text.into()).size(LABEL).color(color)).wrap());
}

/// A place in the code: a link to the diff there, or plain text on a line
/// with no worktree.
fn place(ui: &mut Ui, t: &Theme, l: &Line, text: &str, path: &str, lines: Option<(u32, u32)>, acts: &mut Vec<Act>) {
    let shown = RichText::new(text).size(LABEL + 0.5).monospace();
    if l.place.is_none() {
        ui.add(egui::Label::new(shown.color(t.text)).wrap());
        return;
    }
    let link = egui::Label::new(shown.color(t.primary)).sense(Sense::click()).wrap();
    let r = ui.add(link).on_hover_cursor(egui::CursorIcon::PointingHand).on_hover_text("Open the diff here");
    if r.clicked() {
        acts.push(Act::DiffAt(l.clone(), path.to_string(), lines));
    }
}

/// An entry of a list: its marker, then what `add` draws, wrapped.
fn entry(ui: &mut Ui, t: &Theme, marker: &str, add: impl FnOnce(&mut Ui)) {
    ui.horizontal_top(|ui| {
        ui.spacing_mut().item_spacing.x = 6.0;
        ui.label(RichText::new(marker).size(BODY).color(t.muted));
        ui.vertical(|ui| {
            ui.spacing_mut().item_spacing.y = 1.0;
            add(ui);
        });
    });
}

fn record_ui(ui: &mut Ui, t: &Theme, l: &Line, r: &RiskRecord, acts: &mut Vec<Act>) {
    let body = |ui: &mut Ui, text: &str| {
        ui.add(egui::Label::new(RichText::new(text).size(BODY).color(t.text)).wrap());
    };
    if !r.missing.is_empty() {
        ui.add_space(6.0);
        small(ui, "It waits for", t.muted);
        for m in &r.missing {
            entry(ui, t, "•", |ui| body(ui, m));
        }
    }
    if !r.critical_paths.is_empty() {
        ui.add_space(6.0);
        small(ui, format!("Critical paths ({})", r.critical_paths.len()), t.muted);
        for p in &r.critical_paths {
            entry(ui, t, "•", |ui| {
                let text = if p.lines.is_empty() { p.path.clone() } else { format!("{}:{}", p.path, p.lines) };
                place(ui, t, l, &text, &p.path, line_range(&p.lines), acts);
                body(ui, &p.check);
                if !p.gate.is_empty() {
                    small(ui, format!("gate: {}", p.gate), t.muted);
                }
            });
        }
    }
    if !r.questions.is_empty() {
        ui.add_space(6.0);
        small(ui, format!("Questions ({})", r.questions.len()), t.muted);
        for (i, q) in r.questions.iter().enumerate() {
            entry(ui, t, &format!("{}.", i + 1), |ui| {
                body(ui, &q.text);
                if !q.file_line.is_empty() {
                    let (path, lines) = file_line(&q.file_line);
                    place(ui, t, l, &q.file_line, path, lines, acts);
                }
                if q.author_clearable {
                    small(ui, "✔ its agent can clear this one", t.green);
                }
            });
        }
    }
}

/// The width from which a page shows what the reviewer points at beside the
/// summary and the verdict, not under them (points).
pub const TWO_COLUMNS: f32 = 900.0;

/// The verdict of this head points at something (critical paths, questions,
/// what it waits for), read in full or not yet.
pub(super) fn points_at_code(l: &Line) -> bool {
    let v = l.risk().and_then(|r| r.verdict.as_ref()).filter(|v| !v.stale);
    v.is_some_and(|v| v.critical_paths + v.questions > 0 || v.verdict == "NOT_READY")
}

fn card(ui: &mut Ui, t: &Theme, add: impl FnOnce(&mut Ui)) {
    let frame = egui::Frame::new().fill(t.surface).stroke(egui::Stroke::new(1.0, t.border));
    frame.corner_radius(6).inner_margin(12).show(ui, |ui| {
        ui.set_width(ui.available_width());
        ui.spacing_mut().item_spacing.y = 4.0;
        add(ui);
    });
}

/// The card; false when the line has neither a summary nor a review. On a
/// wide `page`, what the reviewer points at is a second card beside it.
pub(super) fn review_ui(ui: &mut Ui, c: &LineCtx, l: &Line, page: bool, acts: &mut Vec<Act>) -> bool {
    if !l.has_review() {
        return false;
    }
    let verdict = l.risk().and_then(|r| r.verdict.as_ref());
    match verdict.filter(|_| page && points_at_code(l) && ui.available_width() >= TWO_COLUMNS) {
        Some(v) => ui.columns(2, |columns| {
            // (A column's own layout stretches every label and link.)
            let left = Layout::top_down(Align::Min);
            columns[0].with_layout(left, |ui| summary_card(ui, c, l, false, acts));
            columns[1].with_layout(left, |ui| {
                card(ui, c.t, |ui| {
                    header(ui, "WHERE TO LOOK", c.t.muted);
                    places_ui(ui, c, l, v, acts);
                });
            });
        }),
        None => summary_card(ui, c, l, true, acts),
    }
    true
}

/// The link to a page an agent attached, or why there is none: only the web
/// and the engine's own copies open.
fn attached(ui: &mut Ui, c: &LineCtx, url: &str, open: &str, what: &str, acts: &mut Vec<Act>) {
    let link = RichText::new(open).size(LABEL).color(c.t.primary);
    if !crate::local_page::opens(url, &c.pages) {
        small(ui, format!("{what} cannot be opened: {url}"), c.t.muted);
    } else if ui.link(link).on_hover_text(url).clicked() {
        acts.push(Act::Pr(url.to_string()));
    }
}

/// The summary, then the verdict (with its `places`, or without).
fn summary_card(ui: &mut Ui, c: &LineCtx, l: &Line, places: bool, acts: &mut Vec<Act>) {
    let t = c.t;
    let (summary, risk) = (l.summary(), l.risk());
    card(ui, t, |ui| {
        header(ui, "SUMMARY", t.muted);
        match summary {
            Some(s) => {
                if let Some(url) = crate::markdown::show(ui, t, &s.text, BODY, &c.pages) {
                    acts.push(Act::Pr(url));
                }
                if let Some(url) = s.artifact_url.as_ref().filter(|u| !u.is_empty()) {
                    attached(ui, c, url, "Open the artifact ▸", "Its artifact", acts);
                }
                let who = s.agent.as_deref().map(|a| format!("agent {a} · ")).unwrap_or_default();
                small(ui, format!("{who}{} ago", home::age(c.now - s.at)), t.muted);
            }
            None => small(ui, "The branch's agent has reported none.", t.muted),
        }
        if let Some(risk) = risk {
            ui.add_space(8.0);
            header(ui, "REVIEWER", t.muted);
            verdict_ui(ui, c, l, risk, places, acts);
        }
    });
}

fn verdict_ui(ui: &mut Ui, c: &LineCtx, l: &Line, risk: &RiskReview, places: bool, acts: &mut Vec<Act>) {
    let t = c.t;
    let state = state_text(risk, l.summary().is_some(), c.now);
    if !state.is_empty() {
        let color = if risk.state == "failed" { t.red } else { t.text };
        ui.add(egui::Label::new(RichText::new(state).size(BODY).color(color)).wrap());
    }
    let Some(v) = &risk.verdict else { return };
    let short = &v.sha[..v.sha.len().min(7)];
    if v.stale {
        // Its places, questions and page are of code that moved: not shown.
        small(ui, format!("Last verdict: {}, of {short}, an older commit", v.verdict), t.muted);
        return;
    }
    ui.horizontal_wrapped(|ui| {
        ui.spacing_mut().item_spacing.x = 6.0;
        badge(ui, t, &v.verdict);
        ui.label(RichText::new(format!("{short} · {} ago", home::age(c.now - v.at))).size(LABEL).color(t.muted));
    });
    if let Some(delta) = delta_text(v) {
        small(ui, delta, t.muted);
    }
    ui.add(egui::Label::new(RichText::new(&v.reason).size(BODY).color(t.text)).wrap());
    if let Some(url) = v.page_url.as_ref().filter(|u| !u.is_empty()) {
        attached(ui, c, url, "Open the review page ▸", "The review page", acts);
    }
    if places {
        places_ui(ui, c, l, v, acts);
    }
    if !v.overrides.is_empty() {
        ui.add_space(4.0);
        let all: Vec<String> = v.overrides.iter().map(override_text).collect();
        small(ui, format!("Stage overrides: {}", all.join(" · ")), t.muted);
    }
}

/// What the verdict points at, once read in full.
fn places_ui(ui: &mut Ui, c: &LineCtx, l: &Line, v: &RiskVerdict, acts: &mut Vec<Act>) {
    let t = c.t;
    match c.risks.get(&l.key).filter(|(id, _)| *id == v.id) {
        Some((_, Some(Ok(record)))) => record_ui(ui, t, l, record, acts),
        Some((_, Some(Err(e)))) => {
            small(ui, format!("Its critical paths and questions could not be read: {e}"), t.yellow);
            if ui.link(RichText::new("Try again").size(LABEL).color(t.primary)).clicked() {
                acts.push(Act::RiskAgain(l.key.clone()));
            }
        }
        _ if v.critical_paths + v.questions > 0 || v.verdict == "NOT_READY" => {
            small(ui, "reading the critical paths and questions…", t.muted);
        }
        _ => {}
    }
}

impl State {
    /// Reads the open card's verdict in full (`rules_explain`), once per
    /// verdict.
    pub fn fetch_risk(&mut self) {
        let Some(l) = self.home.expanded.as_ref().and_then(|k| self.home.get(k)) else { return };
        let Some(v) = l.risk().and_then(|r| r.verdict.as_ref()).filter(|v| !v.stale) else { return };
        let (key, id) = (l.key.clone(), v.id.clone());
        if self.risks.get(&key).is_some_and(|(had, _)| *had == id) {
            return;
        }
        self.risks.insert(key.clone(), (id.clone(), None));
        self.conn.request("rules_explain", json!({"key": key.clone()}), move |s, reply| {
            let record = reply
                .map_err(|e| e.to_string())
                .and_then(|v| {
                    serde_json::from_value::<Option<RiskReview>>(v["risk_review"].clone()).map_err(|e| e.to_string())
                })
                .and_then(|r| r.and_then(|r| r.record).ok_or_else(|| "the engine has no verdict here now".to_string()));
            if let Some(entry) = s.risks.get_mut(&key).filter(|(had, _)| *had == id) {
                // A newer verdict came meanwhile: its row asks again.
                match record {
                    Ok(r) if r.id != id => drop(s.risks.remove(&key)),
                    record => entry.1 = Some(record),
                }
            }
        });
    }

    /// `⇧S`: take the reviewer's `AUTO_OK` of the head shown as the user's
    /// approval (`owner_seen`), with no review of their own.
    pub fn take_seen(&mut self, line: &Line) {
        let Some(sha) = line.seen_sha().map(str::to_string) else {
            self.toast(Severity::Info, why_not_seen(line));
            return;
        };
        self.record_approval(line, sha, "owner_seen");
    }
}

/// Why `⇧S` does nothing on the line.
pub fn why_not_seen(l: &Line) -> String {
    let Some(risk) = l.risk() else {
        return "⇧S takes a reviewer's AUTO_OK as seen: this line has no review.".into();
    };
    if l.summary().is_none() {
        return "No summary yet, so no review: nothing to take as seen.".into();
    }
    match &risk.verdict {
        Some(v) if v.stale => "The verdict is of an older commit: wait for the new one, or review it.".into(),
        Some(v) if v.verdict != "AUTO_OK" => {
            format!("The verdict is {}, not AUTO_OK: review the PR, then approve it (⇧A).", v.verdict)
        }
        Some(_) => "Nothing to take as seen: this head is approved, or no longer waits for you.".into(),
        None => "No verdict yet: wait for the reviewer, or review it yourself.".into(),
    }
}
