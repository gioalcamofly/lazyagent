//! The little Markdown an agent's summary uses, drawn with egui's own
//! labels (egui has no Markdown widget): headings, bullets, numbered lists,
//! fenced code, and in a line `**bold**`, `*italic*`, `` `code` `` and
//! `[links](https://…)`, to the web or to a page the engine keeps
//! (local_page.rs). Anything else shows as it was written.

use std::path::Path;

use eframe::egui::{self, Color32, RichText, Ui};

use crate::theme::Theme;

#[derive(Debug, Clone, PartialEq)]
pub enum Block {
    Heading(String),
    /// Its depth (0: not nested), its marker (`•`, `2.`) and its text.
    Item(usize, String, String),
    Code(Vec<String>),
    Text(String),
}

#[derive(Debug, Clone, PartialEq)]
pub enum Span {
    Text(String),
    Bold(String),
    Italic(String),
    Code(String),
    /// Its text and its URL, one that opens (`local_page::opens`).
    Link(String, String),
}

/// `- x`, `* x`, `2. x`: the marker shown and the rest.
fn item(line: &str) -> Option<(String, &str)> {
    if let Some(rest) = ["- ", "* ", "+ "].iter().find_map(|m| line.strip_prefix(m)) {
        return Some(("•".into(), rest));
    }
    let (n, rest) = line.split_once(". ")?;
    (!n.is_empty() && n.len() <= 3 && n.bytes().all(|b| b.is_ascii_digit())).then(|| (format!("{n}."), rest))
}

pub fn blocks(text: &str) -> Vec<Block> {
    let mut out: Vec<Block> = vec![];
    let mut fence: Option<Vec<String>> = None;
    // A blank line ends the paragraph (or the item) above it.
    let mut open = false;
    for raw in text.lines() {
        let line = raw.trim();
        if line.starts_with("```") {
            match fence.take() {
                Some(code) => out.push(Block::Code(code)),
                None => fence = Some(vec![]),
            }
            open = false;
            continue;
        }
        if let Some(code) = fence.as_mut() {
            code.push(raw.trim_end().to_string());
            continue;
        }
        let hashes = line.bytes().take_while(|b| *b == b'#').count();
        if line.is_empty() {
            open = false;
        } else if (1..=6).contains(&hashes) && line[hashes..].starts_with(' ') {
            out.push(Block::Heading(line[hashes..].trim().to_string()));
            open = false;
        } else if let Some((marker, rest)) = item(line) {
            let indent = raw.len() - raw.trim_start().len();
            out.push(Block::Item((indent / 2).min(3), marker, rest.trim().to_string()));
            open = true;
        } else {
            match out.last_mut() {
                Some(Block::Text(t) | Block::Item(_, _, t)) if open => {
                    t.push(' ');
                    t.push_str(line);
                }
                _ => out.push(Block::Text(line.to_string())),
            }
            open = true;
        }
    }
    // A fence the clip (or the agent) left open.
    if let Some(code) = fence.filter(|c| !c.is_empty()) {
        out.push(Block::Code(code));
    }
    out
}

/// `(text, rest)` of what `open` starts at the head of `s`, up to `close`.
fn enclosed<'a>(s: &'a str, open: &str, close: &str) -> Option<(&'a str, &'a str)> {
    let (inner, rest) = s.strip_prefix(open)?.split_once(close)?;
    let tight = !inner.is_empty() && !inner.starts_with(' ') && !inner.ends_with(' ');
    tight.then_some((inner, rest))
}

fn link<'a>(s: &'a str, pages: &Path) -> Option<(Span, &'a str)> {
    let (text, rest) = enclosed(s, "[", "](")?;
    let (url, rest) = rest.split_once(')')?;
    crate::local_page::opens(url, pages).then(|| (Span::Link(text.into(), url.into()), rest))
}

pub fn spans(text: &str, pages: &Path) -> Vec<Span> {
    let mut out: Vec<Span> = vec![];
    let mut plain = String::new();
    let mut rest = text;
    while let Some(c) = rest.chars().next() {
        // `*` and `_` inside a word (snake_case, 2*3) are no emphasis.
        let starts = !plain.chars().next_back().is_some_and(char::is_alphanumeric);
        let found = match c {
            '`' => enclosed(rest, "`", "`").map(|(t, r)| (Span::Code(t.into()), r)),
            '[' => link(rest, pages),
            '*' | '_' if starts => {
                let one = c.to_string();
                let two = one.repeat(2);
                enclosed(rest, &two, &two)
                    .map(|(t, r)| (Span::Bold(t.into()), r))
                    .or_else(|| enclosed(rest, &one, &one).map(|(t, r)| (Span::Italic(t.into()), r)))
                    .filter(|(_, r)| !r.starts_with(char::is_alphanumeric))
            }
            _ => None,
        };
        match found {
            Some((span, after)) => {
                if !plain.is_empty() {
                    out.push(Span::Text(std::mem::take(&mut plain)));
                }
                out.push(span);
                rest = after;
            }
            None => {
                plain.push(c);
                rest = &rest[c.len_utf8()..];
            }
        }
    }
    if !plain.is_empty() {
        out.push(Span::Text(plain));
    }
    out
}

/// One line of text, wrapped; the URL of a link that was clicked.
fn inline(ui: &mut Ui, t: &Theme, text: &str, size: f32, color: Color32, strong: bool, pages: &Path) -> Option<String> {
    let mut clicked = None;
    ui.horizontal_wrapped(|ui| {
        ui.spacing_mut().item_spacing = egui::Vec2::new(0.0, 2.0);
        for span in spans(text, pages) {
            let plain = |s: &str| {
                let r = RichText::new(s).size(size).color(color);
                if strong { r.strong() } else { r }
            };
            match span {
                Span::Text(s) => drop(ui.label(plain(&s))),
                // No bold face in egui's fonts: the strong colour.
                Span::Bold(s) => drop(ui.label(plain(&s).strong().color(t.strong()))),
                Span::Italic(s) => drop(ui.label(plain(&s).italics())),
                Span::Code(s) => {
                    ui.label(RichText::new(s).size(size - 1.0).monospace().color(color).background_color(t.panel));
                }
                Span::Link(s, url) => {
                    if ui.link(RichText::new(s).size(size).color(t.primary)).on_hover_text(&url).clicked() {
                        clicked = Some(url);
                    }
                }
            }
        }
    });
    clicked
}

/// `text` drawn in the width there is; the URL of a link that was clicked.
/// `pages`: where the engine keeps the local pages a link may open.
pub fn show(ui: &mut Ui, t: &Theme, text: &str, size: f32, pages: &Path) -> Option<String> {
    let mut clicked = None;
    ui.vertical(|ui| {
        ui.spacing_mut().item_spacing.y = 4.0;
        for block in blocks(text) {
            let got = match block {
                Block::Heading(s) => inline(ui, t, &s, size, t.strong(), true, pages),
                Block::Text(s) => inline(ui, t, &s, size, t.text, false, pages),
                Block::Item(depth, marker, s) => {
                    ui.horizontal_top(|ui| {
                        ui.spacing_mut().item_spacing.x = 6.0;
                        ui.add_space(depth as f32 * 14.0);
                        ui.label(RichText::new(marker).size(size).color(t.muted));
                        ui.vertical(|ui| inline(ui, t, &s, size, t.text, false, pages)).inner
                    })
                    .inner
                }
                Block::Code(lines) => {
                    egui::Frame::new().fill(t.panel).corner_radius(3).inner_margin(egui::Margin::symmetric(8, 4)).show(
                        ui,
                        |ui| {
                            ui.set_width(ui.available_width());
                            let code = RichText::new(lines.join("\n")).size(size - 1.0).monospace().color(t.text);
                            ui.add(egui::Label::new(code).wrap());
                        },
                    );
                    None
                }
            };
            clicked = clicked.take().or(got);
        }
    });
    clicked
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn blocks_of_a_summary() {
        let text = "# What\nRetries the\nexport.\n\n- one\n  goes on\n  - nested\n2. two\n```sh\nmake test\n```\nEnd";
        assert_eq!(
            blocks(text),
            [
                Block::Heading("What".into()),
                Block::Text("Retries the export.".into()),
                Block::Item(0, "•".into(), "one goes on".into()),
                Block::Item(1, "•".into(), "nested".into()),
                Block::Item(0, "2.".into(), "two".into()),
                Block::Code(vec!["make test".into()]),
                Block::Text("End".into()),
            ]
        );
        // Clipped inside a fence: its lines still show.
        assert_eq!(blocks("```\ncut…"), [Block::Code(vec!["cut…".into()])]);
        assert_eq!(blocks("#7 is no heading"), [Block::Text("#7 is no heading".into())]);
    }

    #[test]
    fn spans_of_a_line() {
        assert_eq!(
            spans("a **b** `c*d*` *e* [f](https://example.test/x).", Path::new("")),
            [
                Span::Text("a ".into()),
                Span::Bold("b".into()),
                Span::Text(" ".into()),
                Span::Code("c*d*".into()),
                Span::Text(" ".into()),
                Span::Italic("e".into()),
                Span::Text(" ".into()),
                Span::Link("f".into(), "https://example.test/x".into()),
                Span::Text(".".into()),
            ]
        );
        // Not markup: words with underscores, products, an open marker, a
        // link that is not to the web.
        for plain in ["max_retry_count and 2*3*4", "**open", "a * b * c", "[x](file:///etc/passwd)", "é [ü] ñ"] {
            assert_eq!(spans(plain, Path::new("")), [Span::Text(plain.into())], "{plain}");
        }
    }

    #[test]
    fn a_link_to_a_kept_page_is_a_link() {
        let tmp = tempfile::tempdir().unwrap();
        let page = tmp.path().join("page.html");
        std::fs::write(&page, "x").unwrap();
        let url = format!("file://{}", page.display());
        let text = format!("[p]({url})");
        assert_eq!(spans(&text, tmp.path()), [Span::Link("p".into(), url)]);
        assert_eq!(spans(&text, &tmp.path().join("other")), [Span::Text(text.clone())]);
    }
}
