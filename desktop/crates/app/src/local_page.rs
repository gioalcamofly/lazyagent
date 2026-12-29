//! The local pages an agent attaches to its summary, or a reviewer to its
//! verdict: the engine keeps its copies in `$XDG_STATE_HOME/lazyagent/artifacts` (artifact_pages.py), and a
//! `file://` link opens only when it is one of them. A summary is an agent's
//! text, so any other file it names stays plain text.

use std::path::{Component, Path, PathBuf};

use lazyagent_proto::discovery::Env;

pub fn dir(env: &Env) -> PathBuf {
    crate::persist::state_dir(env).join("artifacts")
}

/// `%41` → `A`; None when it is not valid.
fn decoded(s: &str) -> Option<String> {
    let mut out = vec![];
    let mut bytes = s.bytes();
    while let Some(b) = bytes.next() {
        out.push(match b {
            b'%' => {
                let digit = |b: Option<u8>| char::from(b?).to_digit(16);
                (digit(bytes.next())? * 16 + digit(bytes.next())?) as u8
            }
            _ => b,
        });
    }
    String::from_utf8(out).ok()
}

fn kept(url: &str, pages: &Path) -> Option<()> {
    // No host, query or fragment: the engine writes none.
    let path = url.strip_prefix("file://").filter(|p| p.starts_with('/') && !p.contains(['?', '#', '\\']))?;
    let path = PathBuf::from(decoded(path)?);
    let plain = path.components().all(|c| matches!(c, Component::RootDir | Component::Normal(_)));
    let real = path.canonicalize().ok()?;
    let html = |p: &Path| p.extension().is_some_and(|e| e == "html");
    let inside = real.starts_with(pages.canonicalize().ok()?);
    (plain && inside && html(&path) && html(&real) && real.is_file()).then_some(())
}

/// Whether a link of an agent's text may open: to the web, or to a page kept
/// in `pages`.
pub fn opens(url: &str, pages: &Path) -> bool {
    let web = url.starts_with("https://") || url.starts_with("http://");
    !url.contains(char::is_whitespace) && (web || kept(url, pages).is_some())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_the_web_and_the_kept_pages_open() {
        let tmp = tempfile::tempdir().unwrap();
        let root = tmp.path().canonicalize().unwrap();
        let pages = root.join("state dir/artifacts");
        let item = pages.join("abc/repo-feat");
        std::fs::create_dir_all(&item).unwrap();
        std::fs::create_dir_all(root.join("state dir/artifacts-not")).unwrap();
        for f in [item.join("p.html"), item.join("p.txt"), root.join("out.html")] {
            std::fs::write(f, "x").unwrap();
        }
        std::fs::write(root.join("state dir/artifacts-not/p.html"), "x").unwrap();
        std::fs::create_dir(item.join("dir.html")).unwrap();
        std::os::unix::fs::symlink(root.join("out.html"), item.join("link.html")).unwrap();
        std::os::unix::fs::symlink(&root, item.join("up")).unwrap();
        std::os::unix::fs::symlink(item.join("p.txt"), item.join("txt.html")).unwrap();

        let base = format!("file://{}/state%20dir/artifacts", root.display());
        let good = format!("{base}/abc/repo-feat/p.html");
        for url in ["https://example.test/x", "http://example.test", &good] {
            assert!(opens(url, &pages), "{url}");
        }
        for url in [
            format!("{base}/abc/repo-feat/p.txt"),
            format!("{base}/abc/repo-feat/dir.html"),
            format!("{base}/abc/repo-feat/gone.html"),
            // Out of the directory: `..` (plain, encoded), a symlink, a namesake.
            format!("{base}/../../out.html"),
            format!("{base}/%2e%2e/%2E%2E/out.html"),
            format!("{base}/abc/repo-feat/link.html"),
            format!("{base}/abc/repo-feat/up/out.html"),
            format!("{base}-not/p.html"),
            format!("file://{}/out.html", root.display()),
            // Inside, but not as the engine writes it.
            format!("{base}/abc/../abc/repo-feat/p.html"),
            format!("{base}/abc/repo-feat/txt.html"),
            format!("{good}?x=1"),
            format!("{good}#x"),
            good.replace("file:///", "file://host/"),
            good.replace("file://", "FILE://"),
            good.replace("%20", " "),
            good.replace("%20", "%2"),
            "file:///etc/passwd".into(),
            "javascript:x".into(),
            String::new(),
        ] {
            assert!(!opens(&url, &pages), "{url}");
        }
        assert!(!opens(&good, &root.join("none")), "no such directory yet");
    }
}
