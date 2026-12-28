//! The web page's design tokens (app.css `:root` / `[data-theme=light]`),
//! applied to egui.

use eframe::egui::{self, Color32, CornerRadius, FontFamily, FontId, Stroke, TextStyle, Visuals};
use lazyagent_term::Palette;

use crate::store::Tone;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ThemeKind {
    Dark,
    Light,
}

#[derive(Debug, Clone, Copy)]
pub struct Theme {
    pub kind: ThemeKind,
    pub bg: Color32,
    pub surface: Color32,
    pub panel: Color32,
    pub hover: Color32,
    pub border: Color32,
    pub text: Color32,
    pub muted: Color32,
    pub primary: Color32,
    pub accent: Color32,
    pub current_bg: Color32,
    /// Home's selected line: not orange, which is the user's ball.
    pub select_bg: Color32,
    pub green: Color32,
    pub yellow: Color32,
    pub cyan: Color32,
    pub red: Color32,
    pub purple: Color32,
    /// The projects' stored colours (`orchestrator_list`'s `color`), kept
    /// here so every view reads them through [`Theme::project_color`].
    pub projects: ProjectColors,
}

/// The projects' palette (the record's `color` indexes it): hues far
/// apart, away from the orange of "needs you" and the red of errors; each
/// a band and text on its theme's background.
pub const PROJECT_PALETTE_DARK: [Color32; 8] = [
    hex(0x5b9cf5), // blue
    hex(0xec7cbf), // pink
    hex(0x3fc4b1), // teal
    hex(0xab8ef7), // violet
    hex(0xa8c84e), // lime
    hex(0xef8f72), // coral
    hex(0xc49a6c), // tan
    hex(0x8fb39a), // sage
];
pub const PROJECT_PALETTE_LIGHT: [Color32; 8] = [
    hex(0x1d64c8),
    hex(0xb8327f),
    hex(0x0f7f71),
    hex(0x6a43c4),
    hex(0x5c7a12),
    hex(0xb54a2a),
    hex(0x8a5a2b),
    hex(0x4c7a5a),
];

/// Project id → palette index, for the projects `orchestrator_list` gave a
/// colour (a fixed table, so the theme stays `Copy`).
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct ProjectColors {
    slots: [(u32, u8); 16],
    len: u8,
}

impl ProjectColors {
    /// From `(id, color)` pairs; the ones past the table's room keep the hue.
    pub fn new<'a>(pairs: impl IntoIterator<Item = (&'a str, u8)>) -> Self {
        let mut out = ProjectColors::default();
        for (id, c) in pairs {
            if (out.len as usize) < out.slots.len() {
                out.slots[out.len as usize] = (fnv(id), c);
                out.len += 1;
            }
        }
        out
    }

    pub fn get(&self, id: &str) -> Option<u8> {
        let h = fnv(id);
        self.slots[..self.len as usize].iter().find(|s| s.0 == h).map(|s| s.1)
    }
}

/// FNV-1a: stable across runs and platforms (no RandomState).
fn fnv(id: &str) -> u32 {
    let mut h: u32 = 0x811c_9dc5;
    for b in id.bytes() {
        h = (h ^ b as u32).wrapping_mul(0x0100_0193);
    }
    h
}

const fn hex(v: u32) -> Color32 {
    Color32::from_rgb((v >> 16) as u8, (v >> 8) as u8, v as u8)
}

impl Theme {
    /// Text that stands out from the body's.
    pub fn strong(&self) -> Color32 {
        match self.kind {
            ThemeKind::Dark => Color32::WHITE,
            ThemeKind::Light => Color32::BLACK,
        }
    }

    pub const DARK: Theme = Theme {
        kind: ThemeKind::Dark,
        bg: hex(0x121212),
        surface: hex(0x1e1e1e),
        panel: hex(0x262626),
        hover: hex(0x333333),
        border: hex(0x333333),
        text: hex(0xe0e0e0),
        muted: hex(0x8a8a8a),
        primary: hex(0x0178d4),
        accent: hex(0xffa62b),
        current_bg: hex(0x2b2416),
        select_bg: hex(0x1d2a38),
        green: hex(0x4ebf71),
        yellow: hex(0xffcc4d),
        cyan: hex(0x4fc1e9),
        red: hex(0xe5534b),
        purple: hex(0xb083f0),
        projects: ProjectColors { slots: [(0, 0); 16], len: 0 },
    };

    pub const LIGHT: Theme = Theme {
        kind: ThemeKind::Light,
        bg: hex(0xf6f6f6),
        surface: hex(0xffffff),
        panel: hex(0xececec),
        hover: hex(0xe2e2e2),
        border: hex(0xd0d0d0),
        text: hex(0x1f1f1f),
        muted: hex(0x5f5f5f),
        primary: hex(0x0063b1),
        accent: hex(0xa35a00),
        current_bg: hex(0xfbefdc),
        select_bg: hex(0xdde9f5),
        green: hex(0x1a7f37),
        yellow: hex(0x8a5a00),
        cyan: hex(0x0b6e82),
        red: hex(0xc4262e),
        purple: hex(0x7c4dcc),
        projects: ProjectColors { slots: [(0, 0); 16], len: 0 },
    };

    pub fn of(kind: ThemeKind) -> Theme {
        match kind {
            ThemeKind::Dark => Theme::DARK,
            ThemeKind::Light => Theme::LIGHT,
        }
    }

    /// `kind`'s tokens with the same project colours.
    pub fn with_kind(&self, kind: ThemeKind) -> Theme {
        Theme { projects: self.projects, ..Theme::of(kind) }
    }

    pub fn palette(&self) -> Palette {
        match self.kind {
            ThemeKind::Dark => Palette::dark(),
            ThemeKind::Light => Palette::light(),
        }
    }

    pub fn tone(&self, tone: Tone) -> Color32 {
        match tone {
            Tone::Running => self.green,
            Tone::Waiting => self.yellow,
            Tone::Done => self.cyan,
            Tone::Bad => self.red,
            Tone::Idle => self.muted,
        }
    }

    /// A project's colour: its stored palette entry (distinct from the
    /// other projects', H8), else its id hashed to a hue (a feeder's
    /// project, an older engine). Saturation and value per theme keep the
    /// hue readable as a band and as text on both backgrounds.
    pub fn project_color(&self, id: &str) -> Color32 {
        if let Some(i) = self.projects.get(id) {
            let palette = match self.kind {
                ThemeKind::Dark => &PROJECT_PALETTE_DARK,
                ThemeKind::Light => &PROJECT_PALETTE_LIGHT,
            };
            return palette[i as usize % palette.len()];
        }
        let hue = (fnv(id) % 360) as f32 / 360.0;
        let (s, v) = match self.kind {
            ThemeKind::Dark => (0.55, 0.85),
            ThemeKind::Light => (0.75, 0.62),
        };
        egui::ecolor::Hsva::new(hue, s, v, 1.0).into()
    }

    pub fn apply(&self, ctx: &egui::Context) {
        let mut v = match self.kind {
            ThemeKind::Dark => Visuals::dark(),
            ThemeKind::Light => Visuals::light(),
        };
        v.panel_fill = self.surface;
        v.window_fill = self.surface;
        v.extreme_bg_color = self.bg;
        // Fields must stand out from the main area, which is `bg` too.
        v.text_edit_bg_color = Some(self.panel);
        v.faint_bg_color = self.panel;
        v.override_text_color = Some(self.text);
        v.hyperlink_color = self.primary;
        v.selection.bg_fill = self.primary.linear_multiply(0.5);
        v.selection.stroke = Stroke::new(1.0, self.text);
        v.window_stroke = Stroke::new(1.0, self.border);
        v.widgets.noninteractive.bg_stroke = Stroke::new(1.0, self.border);
        v.widgets.noninteractive.fg_stroke = Stroke::new(1.0, self.text);
        for w in [&mut v.widgets.inactive, &mut v.widgets.hovered, &mut v.widgets.active, &mut v.widgets.open] {
            w.corner_radius = CornerRadius::same(4);
        }
        v.widgets.inactive.weak_bg_fill = self.panel;
        v.widgets.inactive.bg_fill = self.panel;
        v.widgets.hovered.weak_bg_fill = self.hover;
        v.widgets.hovered.bg_fill = self.hover;
        ctx.set_visuals(v);
        ctx.all_styles_mut(|s| {
            s.text_styles.insert(TextStyle::Body, FontId::new(13.0, FontFamily::Proportional));
            s.text_styles.insert(TextStyle::Button, FontId::new(13.0, FontFamily::Proportional));
            s.text_styles.insert(TextStyle::Small, FontId::new(11.0, FontFamily::Proportional));
            s.text_styles.insert(TextStyle::Monospace, FontId::new(12.0, FontFamily::Monospace));
            s.text_styles.insert(TextStyle::Heading, FontId::new(15.0, FontFamily::Proportional));
            s.spacing.item_spacing = egui::vec2(6.0, 4.0);
            s.spacing.button_padding = egui::vec2(8.0, 3.0);
        });
    }
}
