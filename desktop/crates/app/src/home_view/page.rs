//! A line on a page of its own, in place of Home's list (Enter or `v` on a
//! line with a review card, or the detail pane's Open full page): the
//! pane's content with room to read it. The header stays; under it, the
//! summary and the verdict beside the critical paths and the questions,
//! then the next step and the rest. The line's keys act on it; Esc goes
//! back to the list, with the line still selected.

use super::*;

/// The content stops growing past this width, in two columns.
const TWO_MAX: f32 = 1600.0;

impl State {
    /// Opens `line`'s page.
    pub fn open_page(&mut self, line: &Line) {
        let sel = line.sel();
        let back = self.home.expanded.replace(sel.clone());
        let h = &mut self.home;
        h.close_form();
        (h.parking, h.item_open) = (None, None);
        h.selected = Some(sel.clone());
        if back.as_ref() != Some(&sel) {
            self.look_at(line);
        }
        self.home.page = Some(home::Page { sel, back });
    }

    /// Back to the list as it was, with the page's line selected.
    pub fn close_page(&mut self) {
        let sel = self.home.page_line().map(Line::sel);
        let h = &mut self.home;
        let Some(page) = h.page.take() else { return };
        h.close_form();
        (h.parking, h.item_open) = (None, None);
        h.selected = sel.or(Some(page.sel));
        h.expanded = page.back;
    }

    /// The page's own keys: Esc closes a form, then the page; Enter answers
    /// a question. The list's keys do nothing here: what they would move or
    /// fold is out of sight.
    pub(super) fn page_key(&mut self, line: &Line, take: &impl Fn(Modifiers, Key) -> bool) -> bool {
        if take(Modifiers::NONE, Key::Escape) {
            if !self.home.close_form() && self.home.item_open.take().is_none() {
                self.close_page();
            }
            return true;
        }
        if self.brief_key(take) {
            return true;
        }
        if take(Modifiers::NONE, Key::Enter) {
            if line.top.as_ref().is_some_and(|t| t.kind == "question") && self.inline_questions() {
                self.open_answer(line);
            }
            return true;
        }
        const SHIFTED: [Key; 3] = [Key::Z, Key::F, Key::M];
        const PLAIN: [Key; 12] = [
            Key::J,
            Key::K,
            Key::ArrowDown,
            Key::ArrowUp,
            Key::Tab,
            Key::F,
            Key::I,
            Key::T,
            Key::Num1,
            Key::Num2,
            Key::Num3,
            Key::Num4,
        ];
        SHIFTED.iter().any(|k| take(Modifiers::SHIFT, *k)) || PLAIN.iter().any(|k| take(Modifiers::NONE, *k))
    }
}

/// The page's key bar: the line's keys that work here, and the way back.
fn page_keys(c: &KeysCtx, line: &Line) -> String {
    let own = line_keys(c, Some(line));
    let mut keys = vec!["Esc Home"];
    keys.extend(own.split(" · ").filter(|k| !k.starts_with("Enter") || *k == "Enter answer"));
    keys.join(" · ")
}

impl App {
    /// Draws the open page; false when there is none, or its line left Home
    /// (then it closes).
    pub(super) fn page_view(&mut self, ui: &mut Ui) -> bool {
        if self.state.home.page.is_none() {
            return false;
        }
        let Some(l) = self.state.home.page_line().cloned() else {
            self.state.close_page();
            self.state.toast(Severity::Info, "The item on the page left Home.");
            return false;
        };
        let (t, now, sel) = (self.state.theme, unix_now(), l.sel());
        // What the pane reads of its card: this line is the open one, and
        // `n` shows its agent's notes here.
        self.state.home.expanded = Some(sel.clone());
        self.state.home.pane_on = true;
        self.state.fetch_pane_notes();
        self.state.fetch_risk();
        let s = &self.state;
        let forms = Forms::of(&s.home);
        let notes = s.line_notes(&l).map(|doc| (doc.clone(), s.home.pane_notes.as_ref() == Some(&sel)));
        let undo = s.undo.as_ref().filter(|u| now - u.at < UNDO_FOR);
        let ctx = s.line_ctx(&t, now, Some(&sel), true);
        let mut forms_out = forms.clone();
        let mut acts: Vec<Act> = vec![];
        let mut back = false;
        egui::Panel::bottom("home-page-keys").frame(egui::Frame::new().inner_margin(6)).show(ui, |ui| {
            if let Some(u) = undo {
                undo_bar(ui, &t, u, now, &mut acts);
            }
            let keys = page_keys(&KeysCtx::of(&ctx), &l);
            ui.add(egui::Label::new(RichText::new(keys).small().color(t.muted)).truncate());
        });
        let margin = |top, bottom| egui::Margin { left: 10, right: 16, top, bottom };
        egui::Frame::new().inner_margin(margin(2, 8)).show(ui, |ui| {
            ui.set_width(ui.available_width());
            ui.spacing_mut().item_spacing.y = 4.0;
            back = ui.button("← Home  (Esc)").clicked();
            ui.add_space(4.0);
            pane::head_ui(ui, &ctx, &l, true, &mut acts);
        });
        ui.separator();
        // Its own scroll per line: another one starts at its top.
        egui::ScrollArea::vertical().id_salt(("home-page", &sel)).auto_shrink([false, false]).show(ui, |ui| {
            egui::Frame::new().inner_margin(margin(8, 20)).show(ui, |ui| {
                let max = if review::points_at_code(&l) { TWO_MAX } else { CONTENT_MAX };
                ui.set_width(ui.available_width().min(max));
                ui.spacing_mut().item_spacing.y = 4.0;
                let notes = notes.as_ref().map(|(n, open)| (n, *open));
                pane::body_ui(ui, &ctx, &l, notes, &mut forms_out, true, &mut acts);
            });
        });
        self.state.home_acts(&forms, forms_out, acts, now);
        if back {
            self.state.close_page();
        }
        true
    }
}
