//! A Home line as a compact card (docs/design/home-items.md, "Cards by
//! zone"): its project's colour on the left edge; the action first (the
//! verb in the inbox, who has it in flight), the name and the project, the
//! age; then the fact, and PR, CI and a running agent as icons. Every icon
//! says what it is in a tooltip and to a screen reader. Hover or the
//! selection shows the card's first actions, with their keys.

use super::*;

/// The project band's width on a card's left edge (points).
pub const BAND: f32 = 3.0;
/// A card's kind icon column (points): the verb lines up under it.
const ICON_W: f32 = 16.0;
/// At most this many actions on a hovered or selected card.
pub const QUICK_ACTIONS: usize = 3;

/// The title without the PR number (an icon of its own here).
pub(super) fn title(l: &Line) -> String {
    match l.row.as_ref().and_then(|r| r.pr.as_ref()) {
        Some(pr) => l.name.strip_suffix(&format!(" #{}", pr.number)).unwrap_or(&l.name).to_string(),
        None => l.name.clone(),
    }
}

fn zone_color(t: &Theme, shown: Zone) -> Color32 {
    match shown {
        Zone::Now => t.yellow,
        Zone::Deep => t.purple,
        _ => t.accent,
    }
}

fn inbox(shown: Zone) -> bool {
    matches!(shown, Zone::Now | Zone::Round | Zone::Deep)
}

fn delegated(l: &Line) -> Option<&lazyagent_proto::types::Delegation> {
    l.row.as_ref().and_then(|r| r.delegation.as_ref()).filter(|d| d.phase == "on_it")
}

/// Who has an In flight line, in one word.
fn owner(c: &LineCtx, l: &Line, shown: Zone) -> (&'static str, Color32) {
    let t = c.t;
    if l.claim.is_some() || l.hold().is_some() || (l.looking() && c.first_responder) {
        ("orchestrator", t.cyan)
    } else if shown == Zone::Parked && l.parked_needs_you() {
        ("needs you", t.yellow)
    } else if shown == Zone::Parked {
        ("parked", t.muted)
    } else if l.done() {
        ("done", t.muted)
    } else if delegated(l).is_some() {
        ("delegated", t.cyan)
    } else {
        match l.ball.as_str() {
            "agent" if l.running_agent().is_some() => ("working", t.cyan),
            "agent" => ("agent", t.cyan),
            "others" => ("waiting", t.purple),
            "stalled" => ("stalled", t.yellow),
            "you" => ("yours", t.accent),
            _ => ("", t.muted),
        }
    }
}

/// What the line asks of the user (its verb) or who has it.
pub(super) fn status_word(c: &LineCtx, l: &Line, shown: Zone) -> (String, Color32) {
    if inbox(shown) {
        return (l.verb().to_string(), zone_color(c.t, shown));
    }
    let (word, color) = owner(c, l, shown);
    (word.to_string(), color)
}

/// The card's kind: a glyph, its colour and what it is in words.
pub fn kind_icon(t: &Theme, kind: &str, verb: &str, zone: Color32) -> (&'static str, Color32, String) {
    let (glyph, color, what) = match kind {
        "approval" => ("✋", t.yellow, "approval"),
        "question" | "turn_question" => ("❓", t.yellow, "question"),
        "decision" => ("❖", t.purple, "brief"),
        "ci" | "ci_failed" | "ci_policy" => ("✖", t.red, "CI red"),
        "conflict" => ("⇄", t.yellow, "conflict"),
        "review" => ("✏", t.purple, "changes requested"),
        "review_request" => ("✏", t.primary, "review requested"),
        "report" => ("✉", t.accent, "agent report"),
        "attestation_confirm" => ("☑", t.accent, "confirm"),
        _ => ("◆", zone, ""),
    };
    let what = if what.is_empty() { verb.to_lowercase() } else { what.to_string() };
    (glyph, color, what)
}

/// Who has an In flight card, as a glyph.
pub fn owner_glyph(word: &str) -> &'static str {
    match word {
        "orchestrator" => "◉",
        "needs you" | "yours" => "🚩",
        "parked" => "‖",
        "done" => "✔",
        "delegated" => "➜",
        "working" => "●",
        "waiting" => "⏳",
        "stalled" => "⚠",
        _ => "○",
    }
}

pub(super) fn icon_of(c: &LineCtx, l: &Line, shown: Zone) -> (&'static str, Color32, String) {
    let t = c.t;
    if l.ghost.is_some() {
        return ("↳", t.purple, "an item under a quicker line".to_string());
    }
    if inbox(shown) {
        let kind = l.top.as_ref().map(|t| t.kind.as_str()).unwrap_or("");
        return kind_icon(t, kind, l.verb(), zone_color(t, shown));
    }
    let (word, color) = owner(c, l, shown);
    (owner_glyph(word), color, if word.is_empty() { "in flight".to_string() } else { word.to_string() })
}

/// An icon: its glyph drawn, its name in the tooltip and to a screen
/// reader (never only a colour or a shape).
fn icon(ui: &mut Ui, text: RichText, name: &str) -> egui::Response {
    let r = ui.add(egui::Label::new(text).sense(Sense::hover()));
    r.widget_info(|| egui::WidgetInfo::labeled(egui::Role::Label, true, name));
    r.on_hover_text(name)
}

/// The line's state in one short clause: the fact alone, no owner, no
/// agent's tool calls.
fn fact(c: &LineCtx, l: &Line, shown: Zone) -> String {
    if let Some(ghost) = &l.ghost {
        let where_ = if ghost.zone == Zone::Now { "Now" } else { "the Round" };
        let text = match l.top.as_ref().filter(|t| t.kind == "decision") {
            Some(top) => top.label.clone(),
            None => l.state.clone(),
        };
        return format!("under its {} in {where_} · {text}", ghost.verb);
    }
    if inbox(shown) {
        let text = inbox_text(c, l);
        // It climbed the owner chain to you (feature hierarchy).
        return match home::escalated_by(l) {
            Some(by) => format!("{text} · ⇡ escalated by {by}"),
            None => text,
        };
    }
    if let Some(claim) = &l.claim {
        return format!("looking · {} left", left(claim.until - c.now));
    }
    if let Some(hold) = l.hold() {
        return format!("{} · {} left", hold.note, left(hold.until - c.now));
    }
    if l.looking() && c.first_responder {
        return "looking".to_string();
    }
    if let Some(d) = delegated(l) {
        return format!("{} · agent {}", d.fact, d.agent);
    }
    if let Some(s) = l.row.as_ref().and_then(|r| r.suggestion.as_deref()) {
        return s.to_string();
    }
    // A running agent: its report, else its notes' line (the lead word
    // already says "working").
    if let Some(w) = l.working() {
        return w.strip_prefix("working · ").map(str::to_string).unwrap_or_default();
    }
    humanize(&l.state)
}

fn age_of(c: &LineCtx, l: &Line, shown: Zone) -> String {
    let since = if l.ghost.is_some() {
        l.changed_at
    } else if inbox(shown) {
        l.top.as_ref().map(|t| t.since).unwrap_or(l.changed_at)
    } else {
        l.changed_at
    };
    home::age(c.now - since)
}

/// The band's colour: the line's project (with the hierarchy, its owner's
/// top-level project, the sidebar card's colour; else a feeder's), else
/// neutral.
pub(crate) fn band_color(t: &Theme, l: &Line) -> Color32 {
    home::group_of(l).map(|g| t.project_color(g.id())).unwrap_or(t.border)
}

/// What a card names after its title: the owner path (`billing › api`)
/// with the hierarchy on, else the feeder's project. In flight's group
/// header names the project already: a part's path still shows there.
fn project_label(t: &Theme, l: &Line, shown: Zone) -> Option<(String, Color32)> {
    if let Some(o) = home::owner_of(l) {
        let color = t.project_color(o.path.first()?);
        let min = if shown == Zone::Flight { 2 } else { 1 };
        return (o.path.len() >= min).then(|| (o.path.join(" › "), color));
    }
    home::project_of(l).filter(|_| shown != Zone::Flight).map(|p| (p.title.clone(), t.project_color(&p.id)))
}

/// A card's surface: one click target under the widgets it holds (a
/// button inside takes its own click), the project band on its left edge.
/// Hover tints the border with the band; selected, a primary outline.
/// The inner closure gets whether the card is hovered.
pub(super) fn surface<R>(
    ui: &mut Ui,
    c: &LineCtx,
    l: &Line,
    id: impl std::hash::Hash + std::fmt::Debug,
    selected: bool,
    add: impl FnOnce(&mut Ui, bool) -> R,
) -> egui::InnerResponse<R> {
    let t = c.t;
    let band = band_color(t, l);
    let r = ui.scope_builder(egui::UiBuilder::new().id_salt(id).sense(Sense::click()), |ui| {
        let hovered = ui.response().hovered();
        let (fill, stroke) = if selected {
            (t.select_bg, egui::Stroke::new(1.0, t.primary))
        } else if hovered {
            (t.surface, egui::Stroke::new(1.0, band.lerp_to_gamma(t.border, 0.4)))
        } else {
            (t.surface, egui::Stroke::new(1.0, t.border))
        };
        let (y, x) = if c.comfortable { (7, 12) } else { (3, 9) };
        egui::Frame::new()
            .fill(fill)
            .stroke(stroke)
            .corner_radius(6)
            .inner_margin(egui::Margin { left: x + BAND as i8, right: x, top: y, bottom: y })
            .show(ui, |ui| {
                ui.set_width(ui.available_width());
                add(ui, hovered)
            })
            .inner
    });
    let rect = r.response.rect;
    let bar = egui::Rect::from_min_max(rect.min, egui::pos2(rect.min.x + BAND, rect.max.y));
    ui.painter().rect_filled(bar, egui::CornerRadius { nw: 6, sw: 6, ne: 0, se: 0 }, band);
    ui.add_space(if c.comfortable { 3.0 } else { 1.0 });
    let response = r.response.on_hover_cursor(egui::CursorIcon::PointingHand);
    egui::InnerResponse::new(r.inner, response)
}

/// The card's two lines; `cut` is true when the name had to be cut.
pub(super) fn head(ui: &mut Ui, c: &LineCtx, l: &Line, shown: Zone, cut: &mut bool) {
    let t = c.t;
    let pr = l.row.as_ref().and_then(|r| r.pr.as_ref());
    ui.horizontal(|ui| {
        ui.spacing_mut().item_spacing.x = 6.0;
        let (glyph, color, what) = icon_of(c, l, shown);
        ui.allocate_ui_with_layout(Vec2::new(ICON_W, 18.0), Layout::left_to_right(Align::Center), |ui| {
            ui.set_width(ICON_W);
            icon(ui, RichText::new(glyph).color(color), &format!("kind: {what}"));
        });
        let (word, color) = status_word(c, l, shown);
        if !word.is_empty() {
            let word = RichText::new(word).strong().color(color);
            ui.label(if inbox(shown) { word } else { word.small() });
        }
        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
            ui.label(RichText::new(age_of(c, l, shown)).small().color(t.muted));
            if l.unseen(c.look) {
                icon(ui, RichText::new("•").strong().color(t.primary), "changed since you looked");
            }
            let marker = home::priority_marker(&l.priority);
            if !marker.is_empty() {
                let color = if l.priority == "high" { t.yellow } else { t.muted };
                icon(ui, RichText::new(marker).small().color(color), &format!("{} priority", l.priority));
            }
            ui.with_layout(Layout::left_to_right(Align::Center), |ui| {
                // In flight's group header names it already.
                let project = project_label(t, l, shown);
                let font = egui::TextStyle::Small.resolve(ui.style());
                let pw = project.as_ref().map_or(0.0, |(p, _)| {
                    ui.fonts_mut(|f| f.layout_no_wrap(p.clone(), font.clone(), Color32::WHITE).size().x) + 8.0
                });
                let name = title(l);
                let shown_name = fit_name(ui, &name, (ui.available_width() - pw).max(60.0));
                *cut = shown_name != name;
                let r = ui.add(egui::Label::new(RichText::new(&shown_name).strong()).sense(Sense::hover()));
                if *cut {
                    r.on_hover_text(&name);
                }
                if let Some((p, color)) = project {
                    ui.add(egui::Label::new(RichText::new(p).small().color(color)).truncate());
                }
            });
        });
    });
    ui.horizontal(|ui| {
        ui.spacing_mut().item_spacing.x = 8.0;
        ui.add_space(ICON_W);
        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
            // Only an agent that runs: an idle id says nothing at a glance.
            if let Some(a) = l.running_agent() {
                icon(
                    ui,
                    RichText::new(format!("●{}", a.id)).small().color(t.green),
                    &format!("agent {} running", a.id),
                );
            }
            let ci = match (pr.map(|p| p.ci.as_str()), l.ci_note()) {
                // Every failing check is unrelated to the branch: the note
                // says so in its own words.
                (_, Some(note)) => Some(("✖", t.muted, note.to_string())),
                (Some("red"), None) => Some(("✖", t.red, "CI: red".to_string())),
                (Some("green"), _) => Some(("✔", t.green, "CI: green".to_string())),
                (Some("running"), _) => Some(("◌", t.muted, "CI: running".to_string())),
                _ => None,
            };
            if let Some((glyph, color, name)) = ci {
                icon(ui, RichText::new(glyph).color(color), &name);
            }
            if let Some(p) = pr {
                let draft = if p.draft { ", draft" } else { "" };
                let text = if p.draft { format!("🔀{} ◇", p.number) } else { format!("🔀{}", p.number) };
                icon(ui, RichText::new(text).small().color(t.muted), &format!("pull request {}{draft}", p.number));
            }
            ui.with_layout(Layout::left_to_right(Align::Center), |ui| {
                if let Some(verdict) = review::current_verdict(l) {
                    review::badge(ui, t, verdict);
                }
                let mut text = fact(c, l, shown);
                if l.approval_unheard().is_some() {
                    text = format!("⚠ no agent heard your approval · {text}");
                }
                if l.more > 0 {
                    text.push_str(&format!("  +{}", l.more));
                }
                let label = egui::Label::new(RichText::new(text).color(t.muted));
                let r = ui.add(if c.comfortable { label.wrap() } else { label.truncate() });
                if let Some(more) = l.more_text() {
                    r.on_hover_text(more);
                }
            });
        });
    });
}

/// The first actions of a card not open, on hover or when selected: the
/// same buttons (and keys) as its open card.
pub(super) fn quick_actions(ui: &mut Ui, c: &LineCtx, l: &Line, acts: &mut Vec<Act>) {
    let t = c.t;
    let mut buttons: Vec<(String, Act, bool)> = vec![];
    let kind = l.top.as_ref().map(|t| t.kind.as_str()).unwrap_or("");
    if kind == "approval" && c.approvals {
        buttons.push(("Approve  (a)".into(), Act::Approve(l.clone(), true), true));
        buttons.push(("Deny  (⇧D)".into(), Act::Approve(l.clone(), false), false));
    }
    for (i, b) in detail::ordered_buttons(c, l).into_iter().filter(|b| !detail::rare(b)).enumerate() {
        let main = i == 0 && detail::leads(l, &b);
        buttons.push((b.text, b.act, main));
    }
    if buttons.is_empty() {
        return;
    }
    ui.horizontal_wrapped(|ui| {
        ui.add_space(ICON_W);
        for (text, act, first) in buttons.into_iter().take(QUICK_ACTIONS) {
            let text = RichText::new(text).small();
            let button = if first { detail::primary(t, text) } else { egui::Button::new(text) };
            if ui.add(button).clicked() {
                acts.push(act);
            }
        }
    });
}

/// A feeder project's header inside In flight: its colour, title and how
/// many cards.
pub(super) fn project_header(ui: &mut Ui, t: &Theme, p: &lazyagent_proto::types::RowProject, n: usize) {
    ui.add_space(4.0);
    ui.horizontal(|ui| {
        ui.add_space(4.0);
        ui.label(RichText::new("●").small().color(t.project_color(&p.id)));
        ui.label(RichText::new(&p.title).small().strong().color(t.text));
        ui.label(RichText::new(format!("· {n}")).small().color(t.muted));
        if home::continues_while_review(p) {
            ui.label(RichText::new("· continues while in review").small().color(t.muted)).on_hover_text(
                "The orchestrator may start the next task once its dependencies are merged or in review",
            );
        }
    });
}

/// An owner project's header inside In flight (feature `hierarchy`): its
/// colour, its id (the sidebar card's name) and how many cards.
pub(super) fn owner_header(ui: &mut Ui, t: &Theme, id: &str, n: usize) {
    ui.add_space(4.0);
    ui.horizontal(|ui| {
        ui.add_space(4.0);
        ui.label(RichText::new("●").small().color(t.project_color(id)));
        ui.label(RichText::new(id).small().strong().color(t.text));
        ui.label(RichText::new(format!("· {n}")).small().color(t.muted));
    });
}
