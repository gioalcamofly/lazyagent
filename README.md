<!-- Logo/banner placeholder: add a dark/light-mode-ready banner here
<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/banner-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/banner-light.svg">
    <img alt="lazyagent" src="docs/assets/banner-light.svg" width="600">
  </picture>
</p>
-->

<p align="center">
  <strong>A lazygit-inspired workspace for orchestrating coding agents across git worktrees: in the terminal, the browser or a native window.</strong>
</p>

<p align="center">
  <a href="https://pypi.org/project/lazyagent/"><img src="https://img.shields.io/pypi/v/lazyagent?color=blue" alt="PyPI"></a>
  <a href="https://pypi.org/project/lazyagent/"><img src="https://img.shields.io/pypi/pyversions/lazyagent" alt="Python"></a>
  <a href="https://github.com/gioalcamofly/lazyagent/actions"><img src="https://img.shields.io/github/actions/workflow/status/gioalcamofly/lazyagent/ci.yml?branch=main" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/gioalcamofly/lazyagent?color=green" alt="License"></a>
</p>

<!-- Demo GIF placeholder: record with VHS or asciinema and add here
<p align="center">
  <img src="docs/assets/demo.gif" alt="lazyagent demo" width="800">
</p>
-->

---

## Motivation

You have a big feature to ship.
You crack open three terminals, `cd` into three worktrees, and spawn three coding agents.
Ten minutes later you're alt-tabbing through a mess of tabs, trying to remember which agent finished, which one is stuck waiting for approval, and which one silently errored out five minutes ago.

**lazyagent** does for coding agents what **lazygit** did for git:
one screen, full visibility, zero tab-juggling.

## Highlights

- **Multi-agent orchestration** — spawn, monitor, and stop agents across git worktrees, several per worktree
- **Real-time provider-aware status** — know instantly if an agent is running, waiting for approval, idle, or done
- **Multi-provider support** — Claude, Codex, and Gemini out of the box, configurable per repo
- **Three front-ends, one engine** — a TUI, a web UI, and a native desktop app all drive the same engine
- **Agents that outlive the screen** — with a detached engine, closing the UI leaves the agents running; after a crash or reboot they can be restored
- **Attention queue** (web, desktop) — approvals, questions, failures and red CI in one ranked list, with a reply box
- **Diff review** — working-tree changes in every front-end; in web and desktop, comment on lines and send them to an agent as a review
- **PR / CI at a glance** — pull request state, review status, and CI checks per worktree (via `gh`)
- **MCP server** — let a Claude session (lazyagent's own orchestrator, or yours) drive worktrees and agents

## Installation

> **Prerequisites:** Python 3.10+, git, and at least one agent CLI (`claude`, `codex`, or `gemini`).

```bash
uv tool install lazyagent    # recommended
pip install lazyagent        # or
```

This gives you the TUI, the web UI and the engine. Optional extras:

| For | Install |
|---|---|
| PR and CI status | the [GitHub CLI](https://cli.github.com/) (`gh`), logged in |
| The desktop app (Linux) | nothing on x86_64 and aarch64: the `lazyagent` wheel there carries it. Elsewhere, or from a clone of this repo: a Rust toolchain ([rustup.rs](https://rustup.rs), 1.88+), then `cargo install --locked --path desktop/crates/app` (puts `lazyagent-desktop` in `~/.cargo/bin`); `lazyagent desktop` prints the command for your install |
| Desktop notifications from the app | `notify-send` |

## Choosing a front-end

| | TUI | Web UI | Desktop app |
|---|---|---|---|
| Command | `lazyagent` | `lazyagent host` | `lazyagent desktop` |
| Runs in | your terminal | a browser tab on 127.0.0.1 | a native window (Rust, egui on wgpu) |
| Status | stable | experimental | experimental |
| Agent terminals | pyte, inside the TUI | xterm.js | `alacritty_terminal`, own GPU renderer |
| Attention queue, review comments | — | ✅ | ✅ |
| Agents survive closing it | with `--remote` | with `--remote` | always |
| Use it when | you live in a terminal, over SSH | you want a GUI with no build step | you want the fastest GUI (~4 ms key → frame) |

All three are clients of the repo's [engine](#the-engine); on a detached engine several can be open on one repo at once.

## Quick Start

### TUI

```bash
cd your-repo
lazyagent              # or: lazyagent --remote, to keep the agents when you quit
```

1. **Create worktrees** — press `c` to branch off parallel workstreams
2. **Spawn agents** — press `s` to launch a coding agent in the selected worktree (again for a second one: each gets a tab)
3. **Monitor** — watch agent output stream in real time; status badges update automatically
4. **Interact** — press `Ctrl+L` to drop into the embedded terminal for hands-on work
5. **Review** — press `Ctrl+D` to inspect diffs before committing
6. **Clean up** — press `d` to remove worktrees when done

By default lazyagent launches `claude`. Set `provider = "codex"` or `provider = "gemini"` in `.lazyagent.toml` to switch.

### Web UI (experimental)

```bash
lazyagent host your-repo --open        # --remote: quitting leaves the agents running
```

It serves 127.0.0.1 only (`--port` to pick one) and prints a URL with an access token; `--open` opens it in your browser. The page shows a live sidebar of worktrees, agents and PR/CI, every agent and shell in a native browser terminal, and the TUI itself as one more tab. From the page you can spawn, create, stop and remove (custom create commands show in a job drawer), work through the attention queue (`g a`), open the PR/CI panel (`Ctrl+.`), and review a diff (`Ctrl+D`): click a line number to comment, then *Submit review* sends the comments to an agent, now or when it next goes idle. Dark, light or system theme; notifications per kind. Design and measurements: [docs/design/ui-plan.md](docs/design/ui-plan.md) (§8a "As landed").

### Desktop app (experimental)

```bash
lazyagent desktop your-repo                        # the app (see Installation if it is not built)
lazyagent desktop --install                        # add it to the application menu
```

Feature parity with the web UI (sidebar, terminals and shell, actions and job drawer, restore, attention queue with replies, PR/CI panel, notifications, diff viewer with review), and it always runs on a detached engine, starting one if none runs, so agents keep running when it closes. Launched from the menu (or outside a repo) it opens a repo picker with your recent repos; agents started from there get your login shell's environment. `?` in the app lists every key; `lazyagent-desktop --help` lists its options.

**Updates and restarts.** The menu bar's *Help → Check for updates…* compares this install with the latest release on PyPI (and runs `uv tool upgrade` / `pipx upgrade` when one of them made it), or, when lazyagent runs from a git checkout (an editable install, or the app built in `desktop/target/`), fetches the checkout's branch and updates it by fast-forward, then runs `uv sync` when the lock changed and rebuilds the app when `desktop/` changed or the app was built from older code (*Rebuild* when the checkout was pulled by hand); the restart is offered only after that build succeeded. Uncommitted changes stay as they are; when git would overwrite some, nothing is updated and the files are listed. It checks on its own 10 s after start and every 6 h (*Help → Check automatically*). *File → Settings…* edits settings kept in config files (the default permission mode of the agents the engine starts; see [Settings page](#settings-page-desktop)). *File → Restart…* restarts the app, and optionally the engine too (its running agents are listed first, busy ones flagged), restoring the agents it stopped; the app comes back after the restore. The same from a terminal: `lazyagent update check|apply`, `lazyagent engine restart --restore`.

Measured on a laptop, against the web UI: key → frame p50 ~4 ms (web 8.4), 5 MB of output drawn at 57-102 MB/s (web 15-17), idle 0.2% of a core, 35 MB private memory, launch to sidebar 0.12 s with the engine running. Linux only (X11 tested, Wayland built in); building needs no system development packages. Design and measurements: [docs/design/desktop-app.md](docs/design/desktop-app.md).

## The engine

The engine is the process that owns the worktrees' agents, shells and jobs; every front-end is a client of it.

- **Embedded** (the default for `lazyagent` and `lazyagent host`): the engine lives inside the TUI, and quitting stops the agents.
- **Remote** (`--remote`, or `LAZYAGENT_ENGINE=remote`; always for the desktop app): the engine is a detached process per repo, started on demand. `q` only closes the screen; the next `lazyagent --remote` comes back to the same agents.

```bash
lazyagent engine start [repo]      # start it detached (--foreground: in this terminal)
lazyagent engine status [repo]     # pid, agents, socket, log (--json; exit 3: not running)
lazyagent engine stop [repo]       # stop it and its agents (--if-idle: only with none)
lazyagent engine restart [repo]    # stop and start it (new code); --restore brings back
                                   # exactly the agents it stopped
lazyagent engine logs [repo] -f    # its log (-n LINES, --path)
lazyagent engine restore [repo]    # agents an earlier engine left: list them,
                                   # --all / --id ID to bring them back, --dismiss
```

**Restore.** When an engine ends (stopped, crashed, or the machine rebooted) it leaves a manifest of the agents it ran. The next engine offers them: `lazyagent engine restore`, `Shift+R` in any front-end (or *Restore agents* in the TUI's command palette), or the `restore_agents` MCP tool. Set `[engine] restore_on_start = true` to bring them back automatically. A restored Claude agent resumes its conversation (`--resume`) with the same agent id and session name. Design: [docs/design/engine-split.md](docs/design/engine-split.md).

## Features

### Agent Observability

lazyagent doesn't just scrape terminal output. It taps into each provider's native signals for high-confidence state detection:

| Provider | Signal Source | What It Catches |
|----------|--------------|-----------------|
| **Claude** | Hooks (JSONL logs) | Permission prompts, idle states, task completion |
| **Codex** | App Server Events (JSON-RPC) | Turns, approval requests, failures |
| **Gemini** | Telemetry (file export) + screen detection | Activity, session boundaries |

Statuses are normalized into a clear lifecycle:

| Status | Color | Meaning |
|--------|-------|---------|
| `running` | green | Actively working or calling tools |
| `approving` | yellow | Waiting for user approval |
| `waiting` | yellow | Idle or waiting for input |
| `completed` | cyan | Task finished |
| `failed` | red | Error or turn failure |

<!-- Screenshot placeholder: sidebar showing mixed agent statuses -->

### Worktrees, diffs, PR / CI

- Create, remove, and navigate git worktrees without leaving lazyagent. Each worktree gets its agents, a shell, and a diff view. Custom create/remove commands are supported (see [Configuration](#configuration)).
- The diff covers tracked and untracked files. In the web and desktop apps you can also diff against a base branch and switch between unified and split layouts.
- When `gh` is available, each worktree shows its PR state, review decision, and CI checks (linked, in the apps).
  If GitHub stops answering (no network after boot, `gh` logged out), nothing is blanked: every line keeps its last PR, CI and review data, and the PR, Actions and review request polls retry 1, 2, 4, 8, then every 10 minutes until one answers, then go back to their usual minute. Until GitHub has answered once since the engine started, the first five retries come a minute apart instead (the network often comes up a little after the engine), and the PR poller's first round runs as the engine starts, not a minute later. The engine logs both ends of the outage at warning level, one line each: when it began (with `gh`'s error) and "GitHub available again after 3 min 12 s (N failed attempts)". Home shows a banner meanwhile, "GitHub unavailable since HH:MM: PR, CI and review data may be missing or stale", `lazyagent status` prints the same line under its counts, and `status_list` carries `github: {available, since, error, retry_at, pr_data_at}`. A `gh` that is not installed is found once and logged (`since` is when).
  When a workflow ran more than once on the same head (a label workflow per label event, a re-run), the run created last decides its checks, not the one that finished last: re-running an old run replays its old event (its old labels) and must not hide a newer green run. GitHub answers "mergeable: unknown" for a while after a push; the last known value stands for 10 minutes, so a row does not flip between "not mergeable" and "CI green".

### The orchestrator and messaging between Claude agents

The sidebar's first entry is the repo's orchestrator: a Claude session with lazyagent's MCP tools (wired up as `lazyagent_app`), which can create worktrees and spawn and direct workers for you.

Claude agents that lazyagent spawns get a predictable session name — `<worktree folder>-<agent id>`, e.g. `myrepo-fix-login-a1`, and `<repo>-orchestrator` for the orchestrator. `list_worktrees` and `list_agents` report it as `session_name`. The orchestrator uses Claude Code's built-in `SendMessage` with that name to give workers instructions and `notify_when_idle` to be woken when they finish; workers report back the same way. Messages never land in a permission prompt or a half-typed draft, which typed input (`send_agent_input`, still used for Codex and Gemini) can.

Claude Code holds a message from a session in another permission mode until a human approves it. Spawn the orchestrator and its workers in the same mode, or set `cross_session_inbound = "accept"` (see [Configuration](#configuration)). Accepting means any of your local Claude sessions can instruct the agents, including a bypass-permissions one, so turn it on only if that is what you want.

## Key bindings

### TUI

| Key | Action |
|-----|--------|
| `j` / `k` | Move down / up in sidebar |
| `Ctrl+K` | Focus sidebar |
| `Ctrl+J` | Focus agent pane |
| `Ctrl+D` | Focus diff pane |
| `Ctrl+L` | Focus terminal pane |
| `Alt+]` / `Alt+N` | Next agent tab |
| `Alt+[` / `Alt+P` | Previous agent tab |
| `s` | Spawn an agent in the selected worktree (adds a tab) |
| `x` | Stop the active agent tab |
| `R` | Restore the agents an earlier engine ran |
| `S` | Take the reviewer's `AUTO_OK` of the selected worktree's PR as seen: approve its head |
| `c` | Create new worktree |
| `d` | Remove selected worktree |
| `r` | Refresh worktree list (and every git status) |
| `Alt+G` | Refresh git status of the selected worktree |
| `PageUp` / `PageDown`, mouse wheel | Scroll terminal history |
| `?` | Show help |
| `q` | Quit |

### Web UI and desktop app

They share the TUI's keys (`s`, `x`, `c`, `d`, `r`, `Shift+R`, `?`, `j`/`k` outside a terminal; `Ctrl+K`/`J`/`L`, `Alt+N`/`P`, `Alt+G` anywhere), plus:

| Key | Action |
|-----|--------|
| `g a` / `g w` | The attention queue / the worktree view |
| `Ctrl+.` | The worktree's PR and CI panel |
| `Ctrl+D` | The worktree's diff. **Desktop:** `Ctrl+D` is EOF inside a terminal; there, use `Ctrl+Shift+D` |
| `Ctrl+Enter` | Send: the reply box, a dialog's instruction, a diff comment |
| `Esc` | Close a dialog |
| `Ctrl+=` / `Ctrl+−` / `Ctrl+0` | Desktop: terminal font size larger / smaller / default |
| `Ctrl+Shift+=` / `Ctrl+Shift+−` / `Ctrl+Shift+0` | Desktop: zoom the whole window in / out / back to 100 % (75-200 %, kept per repo) |
| `Ctrl+Shift+C` / `Ctrl+Shift+V` | Desktop: copy / paste in a terminal (`Ctrl+C` copies a selection, else sends ^C) |
| `Shift+drag`, `Shift+wheel` | Desktop: select and scroll even when the program uses the mouse |

The desktop app opens on **Home** (`g h`): what needs you (Now, Round, To sit down with), what is in flight, and what you parked. Its keys: `Enter` answer or expand, `v` the brief or the full review page (`Esc` back), `o`/`n`/`p` terminal / notes / PR, `Shift+P` the tracker task (a Jira issue), `x` dismiss, `z` park (1 h, tomorrow 08:00, 1 week, until something changes, indefinitely; `w` the whole work item), `Shift+Z` show parked, `d` delegate to the branch's agent (only what an agent can fix: CI red, a conflict, changes requested, a dead agent), `l` label, `Shift+X` close, `Shift+O`/`u` pass to the orchestrator / take back (not on what only you can do: approve, answer, decide, review, merge, confirm), `m`/`Shift+M` seen / all seen, `Shift+U` revert the orchestrator's decision, `w` why (the rule that put the line there, the facts it read, the rules above it), `f` fold, `?` How lazyagent works (`F1` anywhere). **Guide:** [docs/guides/how-lazyagent-works.md](docs/guides/how-lazyagent-works.md) (zones, the ball, every state, verb and key, your rules, the facts; generated from the rules catalog).

`?` in either shows the full list.

## Configuration

Create a `.lazyagent.toml` in your repository root:

```toml
# Branch to base new worktrees on (default: "master"). When no worktree has it
# checked out, the main worktree's branch is used instead.
default_branch = "main"

[agent]
# Agent CLI to launch: "claude" (default), "codex", or "gemini"
provider = "claude"
# Claude only: what spawned agents do with SendMessage from a session in another
# permission mode — "accept", "hold" or "refuse". Unset keeps Claude Code's
# default, which holds such messages until a human approves them.
# cross_session_inbound = "accept"

[agents]
# A few fixed lines every worker lazyagent spawns gets (when to report with
# status_report, when to write a decision brief with request_decision, keep
# its notes): Claude as an appended system prompt, Codex and Gemini before the
# instruction. Replace the text here, or turn it off with "".
# worker_preamble = ""
# The permission mode agents are spawned in when the spawn names none (also
# read from $XDG_CONFIG_HOME/lazyagent/config.toml, ~/.config by default, for
# every repo; this file wins). "cli" passes nothing: the agent CLI's own
# default, e.g. Claude's `permissions.defaultMode` in your settings (which, as
# "dontAsk", silently denies every tool not on your allowlist). "bypass" is the
# provider's dangerous flag. Claude also takes its --permission-mode values:
# "acceptEdits", "plan", "dontAsk", "auto", "default"; Codex and Gemini start
# in their own default for those. Any other value is ignored with a warning.
# Unset: the desktop spawns with "cli"; MCP's spawn_agent (the
# orchestrator) with "bypass", as before. A restore brings an agent back in the
# mode it ran in. See "Permission modes" below.
# permission_mode = "acceptEdits"
# The highest model tier spawn_agent's `model` may ask for. "default" (the
# default): the CLI's own default model at spawn time (Claude Code:
# ANTHROPIC_MODEL, else the `model` in your Claude settings; Codex: `model`
# in its config.toml; Gemini CLI: GEMINI_MODEL, else `model.name` in its
# settings); an alias pins it. A table sets it per provider (one it leaves
# out: "default"). See "Model per agent" below.
# model_ceiling = "sonnet"
# model_ceiling = { claude = "sonnet", codex = "gpt-6.2-sol" }

[agents.models]
# Per provider, its model aliases, lowest tier first. The order lives here,
# so a newer model is added here, not in code. Defaults:
# claude = ["haiku", "sonnet", "opus"]
# codex = ["gpt-6-luna", "gpt-6.1-terra", "gpt-6.1-sol", "gpt-6.2-sol", "gpt-6.2-astra"]
# gemini = ["flash-lite", "flash", "pro"]

[status]
# A branch's ticket key, which links a feeder's work item (work_items_upsert)
# to its branch: a regex, its first group or else the whole match. Default:
# the generic ABC-123 key.
# ticket_pattern = "(?i)\\b[a-z]+-\\d+"
# Open work items per feeder source; a new one past it is refused (0: no cap).
# max_open_per_source = 50
# The open PRs where someone asked you (or a team of yours) for a review, as
# Round lines: one GraphQL search per repo at the PR poll's pace (2 points of
# GitHub's 5000 an hour). false turns it off.
# review_requests = true
# GitHub Actions runs on the worktrees' branches: one conditional REST call
# per repo (`gh api`, answered by a 304 when nothing changed) this often, in
# seconds (at least 15). A red run on a branch's head with no PR is an inbox
# item; a red PR's item names the workflow and the failed job. 0 turns it off.
# actions_poll_s = 60

[inbox]
# "To sit down with" (decision briefs, changes requested, a finished branch to
# review) shows its count against this; nothing is refused over it.
# deep_max = 5
# Open decision briefs per agent; a third one is refused (0: no limit).
# max_briefs_per_agent = 2
# Opt-in auto-delegation of stalled items to the branch's owner agent (a live
# one gets a fixed brief, a dead one is restored, else one is spawned), or to
# the orchestrator as a claim. Kinds: "conflict_with_base", "agent_dead", and
# "ci_red" (a red GitHub Actions run on the branch's head; its brief carries
# the failed log's tail). At most 2 attempts per item, never on the default
# branch or a teammate's; after 2 failures the item becomes a brief in To sit
# down with (one per item; it closes itself once the item clears, or when the
# agent files a brief of its own). Nothing is sent, and no attempt counted,
# while the branch's agent runs or holds the ball by its own status_report; an
# attempt whose agent ends its turn waiting on you (a brief, a question, an
# approval), or has not had its first turn yet, is waiting, not failed. A parked
# or feeder-waiting row, or one an orchestrator holds or you passed to it, is
# skipped ("auto-delegation skipped: parked" in Home and Why?). An approved PR is
# not: park it to keep it untouched while it waits to be merged. A spawn refused
# by the [orchestrator] caps uses up no attempt; it runs once a slot frees. The
# desktop writes these keys too. With [hierarchy] enabled, a project's item is
# fixed on behalf of its orchestrator: a spawn takes from the project's share
# (and needs spawn_worker in its mandate), the agent's finished turns are held
# for it, and what fails twice goes to it first (then one hop at a time up to
# you). "base_sync" (hierarchy only): a real project's integration branch that
# fell behind the repo's base gets a brief to its project worker to merge the
# base in and push (no PR). "rule:<id>": a rule of yours with [rule.delegate]
# hands its item to the branch's agent with your own brief (see "A rule that
# hands work to the agent"); auto_delegate_target does not apply to it.
# auto_delegate = []
# auto_delegate_target = "owner"   # or "orchestrator"
# auto_delegate_max_per_day = 10
# Failing checks auto-delegation leaves alone: check, workflow or job names,
# fnmatch globs, any case. A red made only of these is not delegated (Home
# and Why? say "auto-delegation skipped: eval-suite is on the skip list"); with
# other failing checks too, the agent is told to leave these alone. The
# desktop's Auto-delegation menu shows the list. A check that fails at random
# can instead be listed in rules.toml's `[ci] nondeterministic`: off this list,
# its brief asks the agent to investigate and attest (see "Nondeterministic
# suites: attestations"); on both, this list wins and it stays yours.
# auto_delegate_skip_checks = ["eval-suite", "label-*"]
# The permission mode of an agent auto-delegation has to spawn (no agent ran
# on the branch): the worktree's last recorded agent's mode when there is one,
# else this (true: permission prompts bypassed, as spawn_agent's default;
# false: [agents] permission_mode, unless that is "bypass", else "cli").
# auto_delegate_skip_permissions = true
# An agent at work with no output for this long reads "agent may hang" (at
# least 60 s). On Linux it is not while its process tree used CPU since the
# last check, a minute ago (a long build or eval suite in the foreground), nor
# while a Claude agent waits on its own background work (docs/guides/home.md).
# Also read from the global $XDG_CONFIG_HOME/lazyagent/config.toml's [inbox]
# (every repo; this file wins; an invalid value there is ignored with a
# warning). Unset in both: $LAZYAGENT_HANG_SECONDS (the engine's environment),
# else 600. The desktop's Settings page writes it in either file.
# hang_seconds = 600
# When you approve a PR's head in Home or with `lazyagent pr approve` (or take
# that back), its branch's agent is told, once its turn is over. false: it is
# only recorded.
# approvals_to_agent = true
# When that agent is not running, restore it to hear the approval, or start a
# new one when there is none to restore: once per approval, within
# [orchestrator]'s max_concurrent_agents and max_spawns_per_day. false: it
# hears it when you restore it.
# approvals_wake_agent = true

[review.reviewer]
# A reviewer agent reads each draft PR of yours once its agent has reported a
# summary, and says how closely you have to look. See "Risk-based owner
# review" below.
# enabled = false
# What it is started with; none, no reviewer. Placeholders: {pr.number}
# {pr.url} {pr.head_sha} {pr.base} {item.branch}
# instruction = "/review-risk {pr.number}"
# A model alias or a full model id, given to the CLI as it is ("default": the
# CLI's own; [agents] model_ceiling does not apply).
# model = "claude-sonnet-5-5"
# Stopped without a verdict after this many minutes.
# timeout_min = 30

[orchestrator]
# Caps on spawns made with an agent token (0 turns one off). A reviewer
# ([review.reviewer]) counts as a running agent, never as a spawn of the day.
# max_spawns_per_day = 30
# max_concurrent_agents = 8
# Pass to orchestrator: how long a claim lasts (seconds).
# claim_ttl_s = 7200
# The finished work (agent done after a turn, changes requested) of agents the
# orchestrator spawned is held for it this long first, then comes to you as
# "orchestrator did not respond" (minutes; 0 turns it off).
# hold_spawned_ttl_min = 60
# First responder: a worker's brief or question goes to a running orchestrator
# first; it answers within its mandate or escalates. Unanswered after this many
# minutes, the item goes to you.
# escalate_after_min = 10
# You count as present while a client reported input this recently; with no UI
# connected you are away. Present: it answers only small reversible things.
# away_after_min = 15
# Its own answers per item and per day; past one, items come to you.
# max_decisions_per_item_day = 3
# max_decisions_day = 20
# These can only shorten its mandate (merging to the default branch,
# publishing, force-pushing, deleting unpushed work and closing PRs are never
# its to do alone). Actions: answer_quick, answer_reversible, answer_partly,
# relay, restore_owner, ci_rerun, rebase_via_owner, spawn_worker,
# next_project_task, attest_ci.
# away_allow = ["answer_quick", "relay"]
# allow_outward = ["tracker", "github_comment", "pr_create"]

[worktree]
# Custom command templates for worktree management. They run in the repo root,
# and their output shows in a log under the worktree view while they run.
# Available placeholders: {branch}, {name}, {base}, {path}, {repo}, {force}, {extra}
create = "git worktree add -b {branch} ../{name} {base}"
remove = "git worktree remove ../{name}"

[engine]
# Bring back, when the engine starts, the agents the previous one ran when it
# ended (stopped, crashed, or the machine rebooted). Default: only offer them
# (lazyagent engine restore).
# restore_on_start = true

[hierarchy]
# Orchestrators by project (proposal 0015), being built in phases. Today: each
# work item gets an owner orchestrator (status_list rows carry `owner`; the
# orchestrator_list tool shows the tree), kept in the engine's state dir, and
# the user or the main orchestrator can start project orchestrators
# (orchestrator_create), each a session in its project folder that answers its
# own workers' briefs within its mandate, and parts of a project
# (orchestrator_create level="part": by the user, main or that project), each a
# session in a folder under its project's that owns its own worktrees. The TUI's
# and the desktop's sidebars group the rows in one card per orchestrator, and
# the desktop's Home groups by owner project, with a filter chip per project and
# a strip of orchestrators. hierarchy_move (and `m` or a drag in the desktop's
# card sidebar) gives an item another owner: its open briefs follow it.
# orchestrator_retire ("Retire…" in a card's menu, or `lazyagent orch retire
# <id>`) ends a project or a part: its open items go to main or to the one you
# choose, its folder, notes, branches and worktrees stay. Off (the
# default): no owner on the rows, nothing is recorded, and everything routes to
# main as before.
# enabled = false
# max_projects = 6
# max_parts_per_project = 2
# Where project folders live (MANDATE.md, BRIEF.md, PLAN.md, NOTES.md,
# AGENTS.md): default the engine's state dir; a private notes repo works too.
# projects_dir = "~/notes/lazyagent-projects"
# One long-lived worker per project for small changes (a real project's in its
# integration worktree, a pseudo project's in a worktree of its own).
# project_worker = true
# Routing: a worker's brief or question, and the finished work the engine holds,
# go to the orchestrator that owns its item (its project's, else the nearest
# running one above it). Escalation climbs one hop: project, then main, then
# you; false sends a project's escalation straight to you.
# escalate_via_main = true
# How long a project (part) orchestrator holds a routed brief before it climbs
# on its own (minutes); main's is [orchestrator] escalate_after_min. Each
# orchestrator has its own max_decisions_per_item_day / max_decisions_day.
# escalate_after_min = { project = 10, part = 5 }
# How a part runs: "session" (its own, restored after a restart) or
# "subagent" (experimental: a Claude subagent file in its project's folder,
# run by the project orchestrator; no session, row or terminal of its own).
# part_mode = "session"

[hierarchy.shares]
# Each project's share of the [orchestrator] spawn caps (those still bind),
# applied to spawns into its items made with an agent token: running agents in
# its worktrees (its long-lived worker counts as one) and spawns a day. A spawn
# past one is refused and says which. Reviewers count as running agents only.
# A project's own limits (the create
# dialog, orchestrator_create `limits`) can only lower them. 0 turns one off.
# max_concurrent_agents = 6
# max_spawns_per_day = 15

[hierarchy.mandate.project]
# Shortens, for project orchestrators, what [orchestrator] away_allow leaves.
# A project orchestrator acts only on its own items, worktrees and agents,
# creates no orchestrator, and never merges, publishes or removes a worktree.
# away_allow = ["answer_quick", "relay"]

[hierarchy.mandate.part]
# Shortens it again for part orchestrators. Default: the project's list
# without answer_reversible and answer_partly (a part answers quick briefs
# only). A part creates no orchestrator and moves nothing.
# away_allow = ["answer_quick", "relay", "spawn_worker"]
```

### Permission modes

Every spawn resolves one mode, in this order:

1. `permission_mode` given to the spawn (MCP and IPC `spawn_agent`);
2. `skip_permissions` given to the spawn: `true` is `"bypass"`; `false` means
   "not bypass": the configured mode unless that is `"bypass"`, else `"cli"`
   (the TUI's and the desktop's spawn and create dialogs send one or the
   other: their **Skip permissions** box starts checked only when the
   configured mode is `"bypass"`);
3. `[agents] permission_mode` (the repo's `.lazyagent.toml`, else the global
   `config.toml`);
4. the spawning path's own default: `"bypass"` for MCP's `spawn_agent` and a
   bare IPC call (unchanged for orchestrators), `"cli"` for the desktop's
   quick spawn and Delegate → Spawn (the IPC parameter
   `default_permission_mode` names it).

The mode is recorded per agent: `list_agents`, `list_worktrees` and
`list_restorable` show it as `permission_mode`, the desktop's agent tab shows
it when it is not `"cli"`, and a restore (or an auto-delegation spawn in the
same worktree) reuses it. `restore_agents` takes a `permission_mode` to bring
them all back in another one. An agent an older engine recorded has only
"bypass or not": not bypass resolves as `skip_permissions = false` above.

### Model per agent

`spawn_agent` (MCP and IPC) takes an optional `model`: an alias of the
provider's `[agents.models]` list, or `"default"` / nothing for the CLI's own
default (no flag, as before). The engine never picks a model: the caller
does, and the engine checks it.

| Provider | Default tiers, lowest first | Started as |
|---|---|---|
| Claude Code | `haiku`, `sonnet`, `opus` | `claude --model <alias>` |
| Codex | `gpt-6-luna`, `gpt-6.1-terra`, `gpt-6.1-sol`, `gpt-6.2-sol`, `gpt-6.2-astra` | `codex -m <model>` |
| Gemini CLI | `flash-lite`, `flash`, `pro` | `gemini -m <alias>` |

Codex has no model aliases, so its tiers are full model ids, ordered from
its models page (most efficient first). Model lists change with each CLI
release: set your own in `[agents.models]`.

- **Ceiling**: `[agents] model_ceiling`, one value for every provider or a
  table per provider. `"default"` is the CLI's default at spawn time:
  - Claude Code: `ANTHROPIC_MODEL` (from the spawn's environment), else the
    `model` in your Claude settings (`$CLAUDE_CONFIG_DIR/settings.json`,
    else `~/.claude/settings.json`).
  - Codex: the top-level `model` in `$CODEX_HOME/config.toml` (else
    `~/.codex/config.toml`).
  - Gemini CLI: `GEMINI_MODEL`, else `model.name` in its user settings
    (`$GEMINI_CLI_HOME/.gemini/settings.json`, else
    `~/.gemini/settings.json`).

  lazyagent starts Codex and Gemini with a config home of its own (it holds
  the lazyagent MCP server), so it copies that model there, and Codex's
  `model_reasoning_effort` too: the CLI default stays yours. A full model id
  counts as the tier its name contains (`claude-sonnet-…` is `sonnet`,
  `gemini-2.5-flash-lite` is `flash-lite`). A default the CLI picks itself
  (nothing set; Gemini's `auto`) maps to no tier. An alias pins the
  ceiling.
- **Above the ceiling**: clamped down, never refused; the result says so
  (`"model": "sonnet", "clamped_from": "opus"`). A ceiling that maps to no
  tier clamps nothing, and the result's `model_note` says so.
- **Unknown alias**: an error listing the valid ones.
- **Recorded**: the manifest keeps each agent's model, so a restore starts it
  on the same one (an alias no longer in `[agents.models]` is restored on
  the CLI's default, with a `model_note` and a warning, never a failure); `list_agents`, `list_worktrees`, `list_restorable` and
  `status_list` rows show it as `model` (absent: the CLI's default).

### Settings page (desktop)

*File → Settings…* in the desktop app edits settings that live in config
files, by section; each option says what it does, its scope and which file
holds it. Today it has two: **Default permission mode for agents the engine
starts**, `[agents] permission_mode` above, the mode used whenever a spawn
names none (Home's quick spawn, Delegate → Spawn, auto-delegation spawns when
no agent was recorded in the worktree, restores of agents with no recorded
mode; `cli` reads as "CLI default (your agent CLI's own setting)"), and
**Seconds without output before an agent counts as hung**, `[inbox]
hang_seconds` above (a whole number, at least 60).

Pick the scope, **Global** (`$XDG_CONFIG_HOME/lazyagent/config.toml`, created
when missing) or **This repo** (`.lazyagent.toml`), then the value and
**Save**; **Remove from this file** drops it there, so the other file's value
(or the default) applies. The page shows the value in force and where it
comes from; the repo's wins over the global one. The engine writes the file,
replacing only that key's line (comments and every other key stay), and
applies it at once, no restart. The same from any client: the IPC methods
`settings_get` and `settings_set {key, scope, value}` (feature `settings`).
Details: [docs/guides/settings.md](docs/guides/settings.md).

### Issue trackers (optional)

The engine can read the status of the issue linked from a branch name and the
issues assigned to you, read-only, and show them in `lazyagent status` (and the
inbox). Nothing changes until an adapter is enabled in
`~/.config/lazyagent/trackers.toml` (`$XDG_CONFIG_HOME`). A repo's
`.lazyagent/trackers.toml` may override only the `[<adapter>.status]` and
`[<adapter>.qa]` tables.

| Adapter | Branch key | Credentials | Status |
|---|---|---|---|
| `github_issues` | the issue number (`fix-123-login`; not the `12` of `SHOP-12`) | `gh`'s own login | stable |
| `jira` (Jira Cloud) | the issue key (`SHOP-123-login`, `feat/SHOP-123-x`; with `projects`, also `shop-123-fix`) | email + API token, by reference | **experimental** (tested against recorded responses; check yours with `lazyagent trackers check jira`) |

```toml
[jira]
enabled = true
base_url = "https://example.atlassian.net"   # your site, https only
email_env = "JIRA_EMAIL"                     # or email = "you@example.com"
token_env = "JIRA_TOKEN"                     # or keyring = "lazyagent/jira" (user "token")
# cloud_id = "…"                             # only for an API token *with scopes* (see below)
# projects = ["SHOP"]                        # only these keys, in any case (shop-12-fix)
# jql_assigned = "assignee = currentUser() AND statusCategory != Done"
# poll_s = 300
# max_calls_per_min = 30

[jira.status]   # Jira status name (or its category: "To Do", "In Progress", "Done")
"In Review" = { ball = "others", state = "code review" }
"QA"        = { ball = "others", state = "in QA" }
"Reopened"  = { ball = "you", level = "round", state = "returned" }
```

A status mapped with a `level` opens an inbox item when the issue enters it
and clears it when the issue leaves. The token (an
[Atlassian API token](https://id.atlassian.com/manage-profile/security/api-tokens))
is never written by lazyagent and is sent only to the API: `base_url`, or,
with `cloud_id`, Atlassian's gateway `https://api.atlassian.com/ex/jira/<cloud_id>`.

- **Which token.** A classic token (no scopes) works against `base_url`. A
  token *with scopes* works only through the gateway: set `cloud_id` (the
  check prints your site's) and give the token `read:jira-work` and
  `read:jira-user`. Tokens expire (at most a year): a 401 later means a new
  one.
- **Branch keys.** Without `projects`, an upper-case key anywhere after a
  separator (`SHOP-12-x`, `feat/SHOP-12`, `feat_SHOP-12`). With `projects`,
  only those projects' keys, in any case (`shop-12-fix` is `SHOP-12`;
  project keys with `_` need `projects`). A branch can carry a GitHub issue
  number and a Jira key at once (`SHOP-12-fix-123`): each adapter reads its
  own; the row shows the first one found, in `trackers.toml`'s order.
- **The link.** A linked row's `tracker.url` is `<base_url>/browse/<KEY>`:
  `Shift+P` (or its button) on Home opens it, and `lazyagent status --links`
  prints it under the row.
- **Limits.** A 429 waits `Retry-After` (else `X-RateLimit-Reset`) and keeps
  the last good value; `max_calls_per_min` (30) caps calls before Jira does.
- **The config is read when the engine starts**: after editing
  `trackers.toml`, `lazyagent engine restart --restore`.

**First run: `lazyagent trackers check jira`.** Read-only and without an
engine, it reads `trackers.toml` (and the repo's overrides) and reports
parse errors, unknown keys, and a `token = …` pasted into the file (never
read). Then it checks the credentials (it says where they come from, never
the token), your site's cloudId, who you are signed in as (`/myself`), one
`jql_assigned` search (the first five issues and their statuses), and every
status name of your `projects` (or the site) with its category, marking
those `[jira.status]` / `[jira.qa]` map and warning about mapped names that
do not exist. With `qa_field`, it checks the field exists. Exit status 0
when nothing failed.

```text
$ lazyagent trackers check jira
ok   ~/.config/lazyagent/trackers.toml: [jira] enabled
     [jira.status]: 3 mapped; [jira.qa]: 2 mapped
ok   site https://example.atlassian.net; API https://example.atlassian.net
     projects: SHOP
ok   credentials: email from $JIRA_EMAIL, token from $JIRA_TOKEN (not shown)
ok   signed in as Alex Doe (accountId 5b10…)
ok   jql_assigned: 2 issue(s): SHOP-12 [In Review], SHOP-40 [To Do]
     statuses (name · category; mapped ones marked):
       Done · Done
       In Review · In Progress   ← [jira.status]
       QA passed · In Progress   ← [jira.qa]
       Reopened · To Do   ← [jira.status]
warn [jira.status] 'QA' is not a status (or category) of these projects
```

**QA.** A `[<adapter>.qa]` table gives your rules the `tracker.qa` fact
(`tested` · `not_required` · `pending` · `failed`; anything not mapped is
unknown, and an unknown never matches). Without one, nothing changes.

```toml
[jira.qa]                        # Jira status name (or its category) → QA
"QA passed"     = "tested"
"Ready to ship" = "tested"
"No QA"         = "not_required"
"In QA"         = "pending"
"QA failed"     = "failed"
# a field read as well as the status:
# qa_field = "customfield_10042"
# qa_field_values = { "Tested" = "tested", "Not required" = "not_required" }
# which one wins when both say something (this is the default):
# qa_precedence = ["status", "field"]

[github_issues.qa]               # issue labels → QA
"qa-failed" = "failed"
"qa-passed" = "tested"
"no-qa"     = "not_required"
"qa"        = "pending"
```

**Two sources, one value.** With a `qa_field`, both the status mapping and
the field are read, and `qa_precedence` says which wins: the first entry
that has a value. By default that is the status, then the field: a "QA
required = No" field gives `not_required` until the issue reaches a status
you mapped to `tested` or `failed`. An entry can be narrowed to one value:
with `["status:tested", "status:failed", "field", "status"]` the field also
wins over a status mapped to `pending`. A source left out is not read:
`["field"]` reads only the field. (Before `qa_precedence`, a `qa_field`
silenced the status mapping; a config with both that relied on it says
`qa_precedence = ["field"]`.)

`qa_field` takes the field's text, a select's option, or a multi-select's
options. When an issue has several mapped labels (or options), the most
conservative wins: `failed`, then `pending`, `tested`, `not_required`, so a
stale "qa-passed" never hides "qa-failed".

### Feeding work items (a planner, a script)

Anything that tracks work elsewhere (a planner with its own board, a
script over an issue tracker) can tell the engine about it with the MCP
tools `work_items_upsert` and `work_items_close` (or the engine methods of
the same names). lazyagent never starts a task on its own: it shows them.

- **One item per URL.** Upserting the same URL again replaces it; optional
  fields left out go back to their defaults, so send the whole item each
  time. At most `[status] max_open_per_source` (50) open items per
  `source`; `expires_at` (Unix time) forgets one on its own.
- **Jira keys and links.** With the `jira` adapter on, `url` may be the
  issue's link (`https://example.atlassian.net/browse/SHOP-12`) or the bare
  key (`"SHOP-12"`, stored as its link; `work_items_close` takes it too), and
  `ticket` any case: either way the item joins the branch the adapter
  links to `SHOP-12` (`shop-12-fix` too, with `projects`), and an issue
  both fed and assigned to you counts once in "not started".
- **Not started, then a row.** While no local branch carries its ticket key
  (given, or read from the URL: a tracker adapter's link first, else
  `[status] ticket_pattern`), the item
  adds to Home's "N not started" (with the trackers' assigned issues, once
  per URL). Once a branch such as `SHOP-12-checkout` exists, it joins that
  row with its title, priority and project. A review someone asked of you
  needs no branch: an item whose `url` is the PR's, or whose ticket key is
  in the PR's head branch or title, joins the review request's line.
- **Priority** (`high` · `medium` · `low`) orders the row and its inbox
  items inside their level, after "blocks a live agent".
- **Waiting.** `waiting: {reason?, until?}` parks the row in Parked as
  "waiting (<source>)" or "waiting: <reason>", until `until` (a time,
  `tomorrow`, or a park event) or your next upsert without it. The user's own
  park or unpark wins until you send a different `waiting`.
- **Tracker facts.** For a tracker lazyagent has no adapter for,
  `facts: {"tracker.qa": "tested", "tracker.status": "Ready to ship"}`
  gives your rules `tracker.qa` and `tracker.status` on the linked row
  (and makes `tracker.linked` true). No other names are accepted; when an
  adapter also reads the row's task, the adapter's value wins.
- **Projects.** `project: {id, title, policy?}` groups In flight;
  `depends_on` shows "waits on <title>". With
  `policy.continue_while_review = true`, the engine wakes the orchestrator
  once when a task's dependencies are all merged or in review; it starts it
  within its mandate (away) or proposes it (present). The plan and the
  next-task choice stay with you or your skill.

```python
# From a Claude session with lazyagent's MCP server:
work_items_upsert(
    url="https://tracker.example.com/browse/SHOP-12",
    title="Checkout flow",
    source="planner",
    priority="high",
    project={"id": "shop", "title": "Checkout revamp",
             "policy": {"continue_while_review": True}},
    depends_on=["https://tracker.example.com/browse/SHOP-11"],
)
work_items_upsert(url="https://tracker.example.com/browse/SHOP-14",
                  title="Refunds", source="board",
                  waiting={"reason": "design review"})
work_items_upsert(url="https://tracker.example.com/browse/SHOP-15",
                  title="Gift cards", source="planner",
                  facts={"tracker.qa": "not_required"})
work_items_close(url="https://tracker.example.com/browse/SHOP-11")
```

### Your rules (rules.toml)

Every Home row is decided by a catalog of rules over facts the engine
computes (`pr.review`, `ci.state`, `agents.running`, `tracker.linked`, …):
first match wins, and an unknown fact never matches. The built-in catalog
is today's behaviour; your own files can replace, narrow, add, move or turn
off rules. Rules are data: a small expression language with no functions of
your own, no loops, no I/O and caps (2000 characters, depth 32, 256 parts
per expression; 200 rules and 256 KB per file).

| File | Applies |
|---|---|
| `~/.config/lazyagent/rules.toml` (`$XDG_CONFIG_HOME`) | always: it is yours |
| `<repo>/.lazyagent/rules.toml` | only once you allow its content hash; a changed file stays on its last allowed version until you allow it again |

Order: a locked prefix (merged and closed rows, your park, the inbox queue,
the orchestrator's pass, hold and delegation) that no file can replace or
precede, then the repo's new rules, the global new rules, then the
built-ins. A rule with a built-in's `id` replaces it in place; `and_when`
adds a condition to the rule it replaces; `before` / `after` move a rule;
`disabled = true` turns a non-locked one off. A rule that puts the ball with
you (`ball = "you"`) is an inbox item you can dismiss or park; so is the
built-in Merge. Parking a whole work item (`z` then `w`) parks every open
item on it and the ones that come later (CI, conflicts, briefs the engine
writes), so none of them reaches Round or To sit down with; only a Now item
(an agent blocked on an approval or a question) takes the row out of Parked
until you answer it. `actionables_list {include_hidden: true}` lists the
hidden ones with the work item's park.

`actionables_list` lists what Home shows you: while the orchestrator holds a
work item (`orchestrator_hold`, or the engine's hold on its own worker's
finished work) or you passed the item to it, its items are left out, except
tool approvals and the questions and briefs left to you. They come back when
the hold or pass ends (released, returned, or lapsed).
`actionables_list {include_held: true}` lists them too, each with `held_by
{holder, note, until}`.

Who else can act on an item: `delegable` (Delegate, `d`, hands it to the
branch's agent) and `passable` (Pass, `Shift+O`, to the orchestrator). They
default by the verb: Fix CI, Sync, Address review, Resolve conflict,
Relaunch, Check agent, Fix job and Update task are delegable; Approve,
Answer, Decide, Review, Merge and Confirm are not passable; a verb of your
own is neither delegable nor kept from the orchestrator. A rule's `then`
may say either (`delegable = true`); the engine refuses a delegate or a pass
where it is false, and Home does not offer it.

Delegate sends **every** delegable item of the row to its agent in one
letter, a numbered list (the button reads "Delegate all (2)" when there are
several; an item about the agent itself, its own Hanged?, is left out); in
the expanded line, **Delegate this one** on an item's own section sends it alone.
A letter goes once the agent's turn is over and no one has text at its
prompt. Until then the row says why it waits ("waiting for a5 to be free
(possibly hanged)", "(unsent text at its prompt)"), and after a minute
the expanded line offers **Send anyway** (typed at once, whatever the agent
is doing). Delegating again on the same row adds the new items to the letter
still waiting, or sends them in a follow-up once it went: nothing pending is
dropped. Each item comes back on its own when the agent finishes with it
still true ("agent a5 finished; still CI red"); the others cleared.

**The ball principle.** An item the branch's agent can resolve (conflict,
CI red, Sync with base) does not reach your inbox while that agent has the
ball: it runs, or its `status_report` holds it (`ball: "agent"`, or
`"others"` with an `until`; the fact `place.agent_holds`). The row reads
`agent a5 · conflict · <note> · until 14:05` in flight, and the item comes
back when the until lapses, the agent dies or exits, or it asks you
(`request_decision`, a question). Approvals, questions, briefs, your Review
and Merge, review requests and `needs_user` reports interrupt as before.

**A hand-off outlives its agent.** A worker that ends with
`status_report(needs_user=true, note="PR up, ready for your review")` and is
then stopped (by the orchestrator, by you) or exits keeps its Round item and
its note. It goes when you act on it: dismiss it, open the line or mark it
seen, take back a gesture on it, send input to another agent there, or start
or restore an agent in that worktree; and when the item is merged, closed or
its worktree removed. A park hides it until the park ends. Stopping an agent
and dismissing a restorable one are steps on the item's timeline, with who
did it ("agent a2 stopped by orchestrator").

An agent whose turn ends with a question to you in prose ("Should I fix it
in this PR, or open a separate task?") gets an **Asks you** item (verb
Answer, Enter opens its terminal): it is in the inbox queue, so it leads the
row above every rule of yours and the built-in PR rules, and it goes when
you send the agent input or it starts a new turn. A question in a code
block, a table or a quote does not count (Claude Code agents: read from the
turn's last message; other CLIs do not say it yet). The agents lazyagent starts are
told to send a brief (`request_decision`) for a choice instead; a brief
stands for the question its turn ends with.

A team whose "ready to merge" means "approved, CI green, and QA tested it or
it needs none" (`tracker.qa` comes from the trackers' `[<adapter>.qa]`
mapping, or a feeder's `facts`):

```toml
# ~/.config/lazyagent/rules.toml
version = 1

[[rule]]
id = "merge"                     # replaces the built-in "merge"
says = "Merge when approved, CI is fine and QA is done."
when = '''
pr.state == "open" and pr.review == "approved" and pr.mergeable == "mergeable"
and (ci.state in ["green", "none"] or ci.unrelated or ci.only_nongating)   # red only for reasons not the branch's, or checks that do not gate
and tracker.qa in ["tested", "not_required"]
'''
[rule.then]
ball = "you"
level = "round"
verb = "Merge"
action = "open_pr"
state = "merge: approved, QA ok"

[[rule]]
id = "waiting_for_qa"            # without it, such a PR would fall through to the rules below
after = "merge"
when = '''
pr.state == "open" and pr.review == "approved"
and tracker.qa not in ["tested", "not_required", "failed"]
'''
[rule.then]
ball = "others"
state = "approved · waiting for QA"

[[rule]]
id = "qa_failed"
after = "waiting_for_qa"
when = 'pr.state == "open" and tracker.qa == "failed"'
[rule.then]
ball = "you"
level = "round"
verb = "Review"
action = "open_tracker"
state = "returned by QA"
```

A branch with no tracker task, or whose status is not mapped, has an unknown
`tracker.qa`: neither `merge` nor `waiting_for_qa` matches it, and the
built-ins below decide (approved and green with no QA known reads
"approved, CI green", stalled). A team where some branches have no task adds
`or not tracker.linked` to the QA condition. Narrowing the built-in for one
repo:

```toml
# <repo>/.lazyagent/rules.toml
version = 1

[[rule]]
id = "merge"
and_when = 'item.branch != "release" and tracker.linked'
```

**Owner review → human peer review → QA → merge.** When your agents push
and open PRs as you, GitHub never shows your own approval: the PR stays a
draft while you review (looping with the agent), and the agent marks it
ready for review when you approve. A peer then reviews (looping too), QA
tests it if needed, and you merge. lazyagent keeps your approval itself
(never on GitHub): when you tell the agent you approve, it calls
`owner_approve`; in Home, ⇧A approves the line's PR at the head shown; from
a terminal, `lazyagent pr approve <branch|#n>`. `pr.review == "approved"` is not enough
for the peer step, since an app can approve; the recipe reads these facts:

| Fact | What it is |
|---|---|
| `pr.mine` | the PR is yours: its author is the account `gh` is logged in as (unknown until the engine has read it) |
| `pr.draft` | the PR is a draft |
| `pr.human_approvals` | reviewers whose latest review (comments aside) approves: a later "changes requested" or a dismissal cancels it; apps (`Bot` accounts, `…[bot]`), the PR's author and the logins in `[review] not_human` do not count |
| `pr.commits_after_ready` | commits and force pushes since the PR was last marked ready for review; 0 for a draft; a PR opened ready counts from its opening. Clean merges of the base branch are left out (see below) |
| `pr.commits_after_owner_approval` | the same count from the newer of the ready event and your approval of a head: approving a PR that is already ready (after a CI fix, say) brings it to 0 without a round trip through draft, and a PR opened ready stops counting from its opening. If the commit you approved is gone (a force push), it counts from the ready event again; while the engine has not counted yet, unknown |
| `pr.owner_approved`, `pr.owner_approved_sha` | you approved a commit still in the PR's history; the commit you approved (empty: none) |
| `pr.verdict` | the reviewer agent's verdict on the PR's head: `AUTO_OK`, `FOCUSED`, `FULL` or `NOT_READY`; `""` when there is none, or it is of an older head (see "Risk-based owner review"). Upper case, as written here: `"auto_ok"` never matches |
| `pr.verdict_paths` | how many critical paths that verdict names; 0 when there is none, or it is of an older head |
| `pr.verdict_sha`, `pr.verdict_stale` | the commit of the PR's newest verdict (empty: none); that commit is not the head |
| `pr.base_is_project` | the PR's base branch is the one a project orchestrator records as its own (`[hierarchy]`), whatever it is called; false with the hierarchy off |
| `item.summary` | the branch's agent reported a summary of its work |
| `pr.base_merges_after_ready` | the clean merges of the base branch since then (those that differ only in `[review] generated_paths` included), which `pr.commits_after_ready` left out: for a state text such as `state_expr = 'pr.base_merges_after_ready > 0 ? "base merged since, not counted" : "waiting for peer review"'` |
| `pr.labels` | the label names, lower case: `"qa:skip" in pr.labels` |

```toml
# ~/.config/lazyagent/rules.toml: owner review, peer review, QA, merge
version = 1

[review]
not_human = ["my-review-app"]      # accounts that review but are not people

[[rule]]
id = "merge"
says = "Merge when a person approved what you approved, CI is fine and QA is done."
when = '''
pr.state == "open" and pr.mine and not pr.draft and pr.commits_after_owner_approval == 0
and pr.human_approvals >= 1
and (ci.state in ["green", "none"] or ci.unrelated or ci.only_nongating)
and pr.mergeable == "mergeable" and tracker.qa in ["tested", "not_required"]
'''
[rule.then]
ball = "you"
level = "round"
verb = "Merge"
action = "open_pr"
state = "merge: peer approved, QA ok"

[[rule]]
id = "owner_review"
after = "label"                     # your own label still wins
when = 'pr.state == "open" and pr.mine and pr.draft and agents.running == 0'
[rule.then]
ball = "you"
verb = "Review"
action = "open_pr"
state = "draft · your review"

[[rule]]
id = "owner_review_again"
after = "owner_review"
when = '''
pr.state == "open" and pr.mine and not pr.draft and pr.commits_after_owner_approval > 0
and agents.running == 0
'''
[rule.then]
ball = "you"
verb = "Review"
action = "open_pr"
state = "new commits since your approval"

[[rule]]
id = "waiting_for_peer"
after = "owner_review_again"
when = '''
pr.state == "open" and pr.mine and not pr.draft and pr.human_approvals == 0
and agents.running == 0
'''
[rule.then]
ball = "others"
state = "waiting for peer review"

[[rule]]
id = "waiting_for_qa"
after = "waiting_for_peer"
when = '''
pr.state == "open" and pr.mine and not pr.draft and pr.human_approvals >= 1
and pr.commits_after_owner_approval == 0 and tracker.qa == "pending" and agents.running == 0
'''
[rule.then]
ball = "others"
state = "waiting for QA"
```

While an agent works on the branch the built-in "agent at work" line
decides (each rule asks `agents.running == 0`), and the inbox (changes
requested, CI red, conflicts) still comes first. Pushes after your approval
bring the review back to you even if the agent forgets to turn the PR back
into a draft. A **clean merge of the base branch** ("Update branch", or
`git merge origin/main` with no conflicts) does not count: a merge commit
with one parent on the base (`origin/<base>` or `<base>`) whose tree is
exactly the automatic merge of its parents, checked with local git
(`git merge-tree --write-tree` on git 2.38 or later, a temporary index
below it; never your working tree). A conflict resolved by hand, an extra
edit in the merge, a merge of another branch, or any other commit counts;
so does a force push, unless it changed the branch only by such merges. A
merge GitHub made is fetched once (`git fetch origin <sha> <base>`, which
also moves `origin/<base>`); when it cannot be checked, it counts. The timeline
orders commits by their date, so a commit made before the PR was marked
ready and pushed after it is caught only while the engine is running (it
notices the head move). With `[review] generated_paths` (path globs, `**`
across directories, matched from the repo root), a merge of the base whose
tree differs from the automatic merge only in those paths counts as clean
too: its conflicts were confined to generated files, resolved by merging
them per key or regenerating them, with no other edit. Both git paths find
them (a path the automatic merge left conflicted counts as differing), and
Why? says `base merge, only generated files differ`:

```toml
[review]
generated_paths = ["**/generated-map.json", "docs/api/*.lock"]
```

These facts are unknown when the PR could not be
read: none of these rules matches then, and the built-ins below decide.
`pr.labels`, `pr.human_approvals`, `pr.last_approval`, `pr.commits_after_ready` and
`pr.commits_after_owner_approval` cost one more GitHub query per PR poll (1 point of the rate limit for up to 25
branches), made only while one of your rules reads them.

**Recording your approval.** Say "approved" to the agent (its prompt
asks it to call `owner_approve` then), press ⇧A on the line in Home (on
your own open PR, a draft or a line one of these rules decides; refused
when the head moved since the line was drawn; Ctrl+Z undoes it), or run
`lazyagent pr approve feat-x` (`--revoke` takes it back). It is the PR's
head at that moment; the orchestrator cannot record one. The line's
timeline says "you approved <sha>", and Why? (`w`, `lazyagent status --why`)
shows the approval, what the count starts from, and Revoke. A later real
commit brings "new commits since your approval" back; a clean merge of the
base does not.

An approval from Home or the command line also reaches the branch's agent,
as one line with the PR, the head, your note and what it is: your approval,
the same as saying it in its terminal. So it goes on with what your
instructions tell it to do then. It gets it once its turn is over. An agent
that is not running (also one that ended with the engine before it was
told) is restored to hear it, once per approval and within the
`[orchestrator]` caps; when a cap is full, or with `[inbox]
approvals_wake_agent = false`, it gets it when you restore it (the line says
"not restored" and which cap). With several agents on the
branch, the one whose status report is on the line gets it, else the oldest.
With none, neither running nor to restore (you stopped it, or its session
ended), a new agent is started in the worktree to hear it, on the same terms:
the same CLI, resuming the last agent's conversation when it is known, with
the notes left there. When no agent will hear it (a cap is full, it could not
start, waking is off), the line in Home says "your approval of <sha> reached
no agent" and why, with **Start agent**: it starts one there, outside the
caps, and tells it. If a real commit lands before the agent is told, it is not
told: approve the new head. Taking an approval back (Undo, Revoke, `--revoke`) is told too, when
the agent knew (it is restored for that too). `[inbox] approvals_to_agent = false` turns this off.

Every rule asks `pr.mine`: checking out a teammate's branch (to try it,
or for your review) must not read "waiting for peer review" when you are
the peer. While `pr.mine` is unknown (the engine has not read your login
yet) none of them matches.

**A rule that hands work to the agent.** A `[rule.delegate]` table gives the
rule's item to the branch's agent, with a brief you write. Two switches: the
rule (in `rules.toml`) and the opt-in per repo, by its id, in
`.lazyagent.toml`. For example, after a person approves the PR: have the
agent verify it, cover what it can, then ask you before it moves the task on.

```toml
# ~/.config/lazyagent/rules.toml: verify after a person's approval
version = 1

[[rule]]
id = "verify"
after = "label"
says = "A person approved it: verify it before the task moves on."
when = '''
pr.state == "open" and pr.mine and not pr.draft and pr.human_approvals >= 1
and tracker.status == "In review"
'''
[rule.then]
ball = "you"
verb = "Verify"
state = "approved: verify it"
[rule.delegate]
brief = '''
PR #{pr.number} ({pr.url}) was approved by a person, at {pr.head_sha}.
1. Run the verification steps in docs/verify.md on branch {item.branch}.
2. Cover what is missing and can be checked locally, then run them again.
3. Ask me with request_decision, with the results as evidence: move task
   {tracker.key} ({tracker.url}) to "Testing", or straight to "Ready to merge"?
   Change nothing in the tracker before I answer.
4. Do what I chose, then say you are done.
'''
```

```toml
# <repo>/.lazyagent.toml
[inbox]
auto_delegate = ["rule:verify"]
```

- **The brief** is your text. `{pr.number}` puts a fact in (any fact of the
  list in [How lazyagent works](docs/guides/how-lazyagent-works.md), on one
  line; `(unknown)` when it is); `{{` and `}}` are plain braces. A name that
  is no fact is an error of the rules file. At most 4000 characters. A task's
  key, a branch name or a status is other people's text: it goes in as is.
- **Once.** The rule fires once per head commit of the PR (else of the
  worktree). `once` names another key, a text expression: `once =
  'pr.last_approval'` fires once per approval, `once = 'pr.head_sha + " " +
  pr.last_approval'` for a new commit or a new approval. That is a
  reviewer's approval on GitHub; your own, from Home, is
  `pr.owner_approved_sha`: with it the agent gets the approval line, then the
  brief. The agent's own commits, made before it ends the work, do not fire it
  again.
- **The limits** are auto-delegation's: at most 2 attempts,
  `auto_delegate_max_per_day`, the spawn caps, never the default branch or a
  teammate's, nothing on a parked, held or passed row. It waits for the agent
  to be idle; a stopped agent is restored, else one is spawned.
- **Meanwhile** the row is in flight, over as many turns as it takes: `rule
  verify: agent a5 is on it`, or `agent a5 waits for you` when it asked you
  something (the brief is in your inbox, and the answer goes to the agent).
- **It ends**, and the row says how, when the agent says so
  (`status_report(delegation="done", note="…")`): the rule then stops matching
  for that key and your rules below it decide the row; when its turn ends and
  the rule no longer matches; when it cannot (`delegation="cannot"`) or two
  turns end with no result: the item is yours again, with a brief of what was
  tried; or when you take it back (`u`).
- Without the opt-in nothing is sent by itself: the item is yours, and
  Delegate (`d`) sends the agent the same brief.
- **It widens nothing.** The agent gets your text and its usual permissions.
  Merging to the default branch, publishing, force-pushing, deleting unpushed
  work and closing or reopening a PR stay yours, and the letter says so. As for
  any agent, the hard stop for an outside tool is its permission settings.

**Reviewing others' PRs.** A teammate who asks you (or a team you are in)
for a review gets a Round line of its own, "Review" ·
"review requested by <author>", with the PR's title and the time it was
asked; `p` opens the PR. It needs no branch or worktree: the engine
searches the repo's open PRs (`review-requested:@me`, drafts left out) at
the PR poll's pace. The line goes when you submit a review (approve,
request changes or comment), when the request is withdrawn, or when the PR
closes or merges; asked again, it comes back. A worktree on that branch
gets the line instead of a second one, and the built-ins read a teammate's
PR as theirs (`pr.mine` false: no Merge, no "PR has no reviewer"; dismissed
or parked, the request reads "review requested · set aside"). Your rules
can read `pr.review_requested_from_me` and `pr.author`;
`[status] review_requests = false` turns the search off.

**CI red, but not the branch's fault.** A check that is red on the branch
counts as **unrelated** only when its failing *tests* all fail on the base
too, at the commit the branch is compared with: the same test ids, not the
same red check. A branch that fails one more test than the base, or other
tests, is related and keeps **Fix CI**, which names the new tests. A check
with no test data (no `tests_from`, no artifact, a parser that could not
match the runner's own count, a build or lint failure, another CI's check),
a check that exists only on the branch, or a base with no run at exactly
that commit: related. Suites whose results vary run to run (LLM evals,
noisy benchmarks) are never compared this way: they stay related unless an
agent attests them (below).

```toml
# rules.toml (global or repo): where each check's failing-test ids come from
[ci.check."unit-tests"]                    # a job name (matrix values aside), a job name with them, or "<workflow file>/<job>"; * and ? work
tests_from = ["junit:junit-*", "log:pytest"]   # the first that gives a known set

[ci.check."e2e"]
tests_from = ["log:regex"]
test_regex = '^✗ (?P<test>\S+)'            # RE2 syntax only
total_regex = '(?P<total>\d+) failing'     # the runner's own count, checked

[ci.check."summary"]                       # a job that `needs:` the test jobs and fails when they do
aggregate = true                           # unrelated when the run's other failing jobs all are

[ci_unrelated]
compare_to = "build_base"                  # default: the commit the failing run built on
base_fetches_per_poll = 3                  # Sync's lazy reads of a newer red base run

[ci_unrelated.project."checkout-redesign"]   # a feeder's project id (stacked branches)
compare_to = "origin/main"                 # main's run at the newest main commit under the build base
```

| Key | Meaning |
|---|---|
| `[ci.check."<name>"] tests_from` | `junit:<artifact glob>` (the run's artifacts, every `*.xml`; a matrix job takes the artifact naming its values), `log:pytest`, `log:jest`, `log:vitest`, `log:go`, `log:cargo`, `log:junit-console` (Maven, Gradle), `log:regex` (with `test_regex` and `total_regex`) |
| `[ci.check."<name>"] aggregate` | `true`: an aggregate job (a `summary` / `all-green` that waits on the test jobs and has no tests of its own); `false`: never one; unset: not one, unless `detect_aggregates` is on. Takes no `tests_from`. The first `[ci.check]` whose name matches a job is the one read, so put it before a `*` |
| `[ci_unrelated] compare_to` | `build_base` (default): a `pull_request` run's merge-ref base parent, a `push` run's single merge-base with `origin/<base>`; else a ref, compared at its newest commit that is an ancestor of the build base. A project's `compare_to` wins over the repo file's, which wins over the global one |
| `[ci_unrelated] base_fetches_per_poll` | 3 |
| `[ci_unrelated] detect_aggregates` | `false` (default). `true`: a job with no `aggregate` key may be taken for one from the run's jobs (see below). The repo file's wins over the global one |
| `[ci.check."<name>"] gating` | `true` (default). `false`: not a merge gate (an eval suite that fails on the base too and your repo's own fan-in job does not require, a "branch sync" check a fast base never lets pass): its red alone raises no Fix CI; the row in flight says `eval-suite red · not gating`. With `tests_from`, a failing test that passes at the base point makes it gate again (the PR's own failure still reaches you); with test data unknown it stays non-gating, which is the trade-off of setting it |
| `[ci.check."<name>"] policy` | `true`: a process check (a label policy). Not in Round until the merge is next: a person approved the PR (`pr.human_approvals >= 1`: an app's approval does not count), it is mergeable, and no gating check is red; then **Fix** `Fix label-check`. `gating = true` beside it is an error |

```toml
# rules.toml (global or repo): checks that are not merge gates
[ci.check."eval-suite"]
tests_from = ["junit:eval-results-*"]      # optional: a failing test of the branch's own makes it gate again
gating = false

[ci.check."label-check"]
policy = true
```

The facts: `ci.gating_failures` (the related failing checks that gate the
merge: Fix CI reads it), `ci.policy_failures`, `ci.first_policy` and
`ci.only_nongating` (red, and no failing check gates: each is non-gating,
policy or unrelated). A merge rule then reads `(ci.state in ["green",
"none"] or ci.unrelated or ci.only_nongating)`. Three lists, three jobs:

| List | The red check's item | Auto-delegated |
|---|---|---|
| `[ci.check] gating = false` / `policy = true` | none (policy: Fix once the merge is next) | never: no item |
| `[ci] nondeterministic` | Fix CI, until an attestation explains it | yes, to investigate and attest |
| `[inbox] auto_delegate_skip_checks` | Fix CI | no: it stays yours |

**Which checks gate: branch protection.** You need not keep the gating list
by hand: GitHub already knows which checks a merge requires. For each red
PR's base, the engine reads the base's protection (`gh api
repos/{owner}/{repo}/branches/<base>`: `required_status_checks`, which a
user with read access may read, unlike `.../protection`) and its rulesets
(`.../rules/branches/<base>`, rule `required_status_checks`). A base that
requires nothing (a project branch, typically) borrows the default
branch's set, since that is where the code lands. Then a red check that is
not required, **while every required check has passed** on the head, counts
as non-gating, as if its table said `gating = false`; until then (a
required check still running or missing), every red gates. Names are
matched as the PR's checks name them: the job name with its matrix values
(`unit-tests (3.12)`), `<workflow> / <job>`, or a commit status's context,
without case.

- An explicit `[ci.check."<name>"] gating = true` or `false` always wins
  over the derived set; `policy = true` stays yours alone.
- Each set is cached per branch for 6 hours, read only while a PR on that
  base is red (two calls; three more the first time a base borrows the
  default branch's), through the Actions hub's caps and only while GitHub
  answers.
- When the protection cannot be read (GitHub refuses, or has not answered
  yet), nothing changes: every red gates unless your tables say otherwise.
- The fact `ci.required_source` says where the gating came from:
  `protection`, `default_branch`, `config` (your `[ci.check]` tables alone)
  or `none`; `ci.required_checks` is the set. Why? (`w`, `lazyagent status
  --why`, `rules_explain`'s `ci_required`) lists the required checks and
  their source: `Required checks (branch protection of main): build, lint;
  red but not gating: eval-suite.`

**Infrastructure failures: re-run by the engine.** A job whose runner went
away (a spot runner reclaimed, a host that lost its connection) says
nothing about the branch. The engine re-runs it itself, `gh run rerun
--job <id>`, while the run's attempt is below `rerun_infra_max_attempts`
(3; a re-run gets a new attempt and new job ids, so the cap holds across
polls, and each attempt is tried once). This is the one CI write the engine
makes on its own, a deliberate exception: everything else on GitHub is
yours or an agent's. A job counts when its run concluded `failure` (a
lost runner leaves it so), the job concluded `failure` or `cancelled` with
no failing step, and its annotations say "The runner has received a
shutdown signal" or "lost communication with the server", or no step
concluded at all. A run cancelled on purpose (the Cancel button, `gh run
cancel`, `concurrency: cancel-in-progress`) concludes `cancelled` and is
never re-run; "The operation was canceled" alone is not a runner loss. Only
the runs on the head (the PR's head, else the branch's) count: a run on an
older head is ignored. Never re-run: a job
with a failing step, a timed-out job, a run with any other real failure
(a matrix's `fail-fast` cancels the siblings of a failing job), an eval
(a check in `[ci] nondeterministic`, or one whose name says `eval`), a
`policy = true` check. While the re-run is pending, the row's CI reads
running, not red, so no Fix CI and no auto-delegation for that red; the
timeline says `re-ran unit-tests (3.12) (runner lost), attempt 2`, and the
engine's log says it at INFO.

```toml
# rules.toml (global or repo)
[ci]
gating_from_protection = true    # default; false: only your [ci.check] tables decide
rerun_infra = true               # default; false: the engine never re-runs a job
rerun_infra_max_attempts = 3     # default (1 to 10): no re-run once the run reaches this attempt
```

When every failing check is unrelated, Fix CI clears and the row carries
`CI red · unrelated (base also red: 2 tests)` (`status_list {fields:
["ci_note"]}`; the CLI and MCP tables add it to the state). If the base's
newest run of that workflow then passes (or no longer fails those tests),
**Sync** asks for the base to be merged in. `lazyagent status --why <key>`
lists each failing check with what decided it, or what was missing. Rules
read `ci.unrelated`, `ci.unrelated_checks`, `ci.related_failures`,
`ci.failing_tests`, `ci.base_point`, `ci.base_failing_tests`,
`ci.base_fixed`, `ci.unrelated_summary` and `ci.failing_tests_of("<check>")`.
Nothing is read until a check has `tests_from`; then, only while a head is
red, one artifact list and download (or the failed log) per failing job and
run attempt, and the same once per base commit, inside the Actions caps.

*Aggregate jobs.* A job that fails because the jobs it `needs:` failed is
unrelated when every other failing job of its run (not an aggregate) is
unrelated, else related naming the first that is not (`summary: waits on
unit-tests (3.12), related: 1 failing test not failing on main at 3f2a9c1`);
with no other failing job in its run (they were cancelled or skipped), it is
related. GitHub's jobs list has no `needs`, so the workflow file is not read:
the run's other failing jobs stand in, which is stricter, and the row's
verdict is the same since they are failing checks too. A job is an
aggregate only when its check says `aggregate = true`: a job wrongly taken
for one could be called unrelated and let a real failure merge. With
`[ci_unrelated] detect_aggregates = true`, a job with no `aggregate` key is
also taken for one when it has no `tests_from`, started only after every
other failing job of its run had ended, and runs at most two steps of its
own; set `aggregate = false` on a job that looks like that and is not.

*Large reports.* A JUnit artifact (at most 20 MB zipped) is read from its
zip one file at a time, however many files it has: a file with no
`<failure` and no `<error` is only scanned for its `<testsuite>` counts,
the others are parsed, and the failures and errors found must add up to the
files' own counts (when every file has them). It stays unknown past 512 MB
of XML, a 32 MB file, 64 MB of failing XML, 50 000 failing cases or 30
seconds. A failed log is streamed: each job keeps its first 1 MB and its
last 4 MB (16 MB a run, reading stops at 256 MB), so the summary and the
totals at the end of a long log are read. When the middle was dropped, only
`pytest`, `jest` and `vitest` (one totals line at the end) are trusted; the
parsers that add totals up over the log (`go`, `cargo`, `junit-console`,
`regex`) say the log was cut. Colour codes are stripped in either form,
the ESC byte or the `^[` that `gh` writes into a pipe.

**Nondeterministic suites: attestations.** A suite whose pass rate varies
run to run cannot be compared by test ids. For the checks you list as
nondeterministic, an agent that has read the suite's history on the base and
run it on its own head files an **attestation** (MCP `ci_attest`): its
evidence, which the engine checks as far as it can, and which your config
decides on. Merging stays yours.

```toml
# rules.toml (global or repo)
[ci]
nondeterministic = ["eval-suite"]          # pass rate varies run to run; attestations are refused for any other check
accept_attestation_for = ["eval-suite"]    # an accepted attestation explains the check (else: recorded, no effect)
attestation_ttl = "72h"                    # also expires on a new commit and when the check's base point moves
min_base_runs = 5                          # defaults for every check
min_repetitions = 3
max_drop = 0.05

[ci.check."eval-suite"]
confirm = "user"                           # default: you confirm each one; "none" accepts a valid one at once
min_base_runs = 8                          # a check's own keys win over [ci]'s
```

| Key | Meaning |
|---|---|
| `[ci] nondeterministic` | Check names (job, job without matrix values, or `<workflow file>/<job>`; `*` and `?` work) whose red may be attested |
| `[ci] accept_attestation_for` | The checks an accepted attestation takes out of `ci.related_failures` |
| `[ci] attestation_ttl` | `"72h"` (default), `"3d"`, or seconds |
| `[ci] gating_from_protection` | `true` (default): a red check the base's protection (or rulesets, or the default branch's) does not require does not gate once every required check passed; see "Which checks gate" above |
| `[ci] rerun_infra`, `rerun_infra_max_attempts` | `true`, `3` (defaults): the engine re-runs a job whose runner was lost; see "Infrastructure failures" above |
| `min_base_runs`, `min_repetitions`, `max_drop` | In `[ci]` or per check: base runs cited (5), runs on the head (3), how far below the base's lowest pass rate the branch's lowest may be (0.05) |
| `[ci.check."<name>"] confirm` | `"user"` (default) or `"none"`; an attestation whose method is not `range` always asks you |

What the engine checks: the check is red on the head and listed; `sha` is
the head; enough runs; every `run_id` is a run of that check's workflow with
that job, base runs on the base branch and the agent's own on the head; pass
rates are counts. It recomputes the range and refuses an attestation whose
own numbers contradict it. Runs the agent made locally are recorded as its
claim and shown as such.

A worked example. CI is red on `9be01d4`: `unit-tests` (2 failing tests) and
`eval-suite`. You press `d` on Fix CI. Mechanism A finds both unit tests
failing on main too; the agent reads 5 runs of `eval-suite` on main (71-78
%), runs it 3 times on its head (74-76 %) and calls `ci_attest`. A
**Confirm** item takes Fix CI's place in Round: `agent a2 says eval-suite's
failure is unrelated: base 5 runs 71-78 %, branch 3 runs 74-76 %; drop 0
points vs max 5`, and the delegation ends `CI failures unrelated (base also
red: 2 tests; eval-suite attested)`. **Accept**: every failing check is
explained, the row carries `CI red · unrelated (base also red: 2 tests;
eval-suite attested by agent a2)`, and your Merge rule (with `ci.unrelated`)
shows **Merge**. **Reject** (with a comment): the comment goes to the agent
(`Attestation att1 for eval-suite rejected by the user: …`) and Fix CI comes
back as `CI red: eval-suite (attestation rejected)`. A new commit expires it:
`CI red: eval-suite (attestation expired)`. Why? (`w`) lists the standing
attestations with **Revoke**. Rules read `ci.attested`,
`ci.attestation_pending` and `ci.first_attestation_pending`.

Auto-delegation (`[inbox] auto_delegate = ["ci_red"]`) of a red listed here
asks the agent to investigate, never to edit the test: read the base's runs,
run the suite on the head (if its instructions define a slot or lock for
running this suite, it requests it before each run and releases it after),
then fix a real regression or attest. A check also on `[inbox]
auto_delegate_skip_checks` is skipped instead: the skip list wins. The
orchestrator may attest only within its mandate (`attest_ci`, while you are
away).

```sh
lazyagent rules check     # errors with file and line (exit 1), and what is in force instead
lazyagent rules show      # the effective rules in order, and where each comes from
lazyagent rules allow     # print the repo file and its hash; then: lazyagent rules allow <hash>
lazyagent rules doc       # "How lazyagent works" as Markdown (--effective: with yours; --write: the repo's docs/guides copy)
lazyagent status --why <branch>   # the rule behind a row: file, line, facts, the rules above it
```

The engine re-reads the files when they change. A file that does not parse
keeps its last good version (also across restarts); a bad rule is skipped
alone and what it replaced stays in force. Home shows one line while there
are errors, naming the rule, its file and line. The MCP tools
`rules_explain` and `rules_catalog` let the orchestrator answer "why is X
in Round?" from the engine.

### Risk-based owner review

Not every draft needs the same look. With a reviewer agent on, a second agent
reads each draft PR of yours before you do and says how closely to look. It
also reads what is pushed after you approved.

```toml
# .lazyagent.toml
[review.reviewer]
enabled = true
instruction = "Review PR {pr.number} ({pr.url}) at {pr.head_sha}, base {pr.base}. End with review_verdict_report."
```

**1. The worker reports a summary**: `status_report(summary="...")`, markdown
of at most 1500 characters (what changed, why, how it was checked), with an
optional longer page: `artifact_url` for a hosted one, or `artifact_path` for a
local self-contained `.html` file (at most 5 MB). lazyagent copies the file to
`~/.local/state/lazyagent/artifacts/`, where it outlives the worktree (180 days),
and Home opens the copy in your browser. It stays on the line. The worker prompt asks for it
while the reviewer is on; a `worker_preamble` of your own has to ask for it too.

**2. The engine starts a reviewer** in the same worktree, as another agent tab
with a new session and notes of its own, when the PR is an open draft of
yours (or a ready one with new commits after the head you approved), there is a
summary, the head has no verdict and no approval of yours,
no agent there is working (or says it works on in the background), and the
worktree is clean and at the PR's head. Files your reviewer writes in the
worktree must be ignored by git, or the tree is no longer clean. It counts as a
running agent (`max_concurrent_agents`, the global one and its project's share),
and waits for a slot when that is full; it neither counts in nor is stopped by
`max_spawns_per_day`. When it cannot start, the line says why.

- While it runs, lazyagent sends the branch's agent nothing: messages wait.
- A new commit stops it, and its verdict is no longer accepted. So do your own
  approval, taking back the approval it counts from, and a PR that no longer
  waits for you: closed, merged, or marked ready with nothing new since you
  approved.
- It is stopped once its verdict is in, or after `timeout_min`. One that ends
  without a verdict is tried once more on that head; one you stop is not.
- Its token can only read, keep its own notes and report its verdict. That is
  lazyagent's side only: its terminal runs in the worktree's permission mode,
  so its instruction must say not to edit or push.

**A second look reads only what is new** (a delta review):

- On a **ready PR**, the commits after the head you approved. Clean merges of
  the base alone start no review, as in `pr.commits_after_owner_approval`; nor
  does a force push that dropped the approved head.
- On a **draft**, the commits after the newest verdict on an ancestor of the
  head, whatever it said. After a force push, or when that commit is not in your
  local repository, the whole PR is reviewed.

The engine tells the reviewer so in its system prompt. An `instruction` of yours
can use `{review.since}` (the commit) and `{review.previous}` (the path of the
previous verdict, a JSON file that goes when the run ends); both are empty when
there is none. The verdict keeps `since` and `since_kind` (`approval` or
`verdict`), and the desktop and `lazyagent status --why` say "delta since".

**3. It reports a verdict** on that one commit, with `review_verdict_report`:

| Verdict | You |
|---|---|
| `AUTO_OK` | can take it as seen, with no review of your own |
| `FOCUSED` | read the `critical_paths` |
| `FULL` | read all of it |
| `NOT_READY` | wait: `missing` says for what. That head is not reviewed again |

```json
{"pr": 123, "head_sha": "<sha>", "verdict": "FOCUSED", "reason": "one line",
 "ceiling": "FOCUSED",
 "gates": [{"gate": "billing", "reason": "touches invoices", "ceiling": "FOCUSED"}],
 "critical_paths": [{"path": "src/x.py", "lines": "10-40", "gate": "billing", "check": "the rounding"}],
 "questions": [{"id": "Q1", "file_line": "src/x.py:42", "text": "Why 2 decimals?", "author_clearable": true}],
 "missing": [],
 "overrides": [{"check": "draft", "team_value": "not ready", "stage_value": "ignored"}],
 "audit_path": "reviews/123.md", "page_path": "/tmp/review-123.html",
 "model": "claude-sonnet-5-5"}
```

`page_path` (optional) is a page to read beside the verdict: one local
self-contained `.html` file with each critical path's hunk as the diff shows it
(removed and added lines, with context) and its question. lazyagent copies it as
it does a summary's `artifact_path`, with the same limits, and keeps the copy as
long as the verdict. A page it cannot take refuses the report, and the reviewer
can send it again.

`ceiling` (`AUTO_OK_POSSIBLE`, `FOCUSED`, `FULL`) is the lightest verdict the
gates allow: a lighter one is refused. `overrides` names the team's own checks
that this earlier stage judged differently. Only the reviewer the engine started for
that PR can report, once, while its commit is still the head.
`lazyagent status --why <branch>` shows the verdict, what to look at and the
questions.

**4. You take an `AUTO_OK` as seen** with `lazyagent pr seen <branch|#n>`: your
approval of that head, marked as given on the verdict, told to the agent like
any other. On a ready PR it is your re-approval; nothing changes on GitHub. It
is refused unless the head's verdict is `AUTO_OK`, there is a summary, the
reviewer is on and, for a delta since your approval, that approval stands. Any other verdict: review, then approve. Any
new head, a merge of the base too, makes a verdict stale.

In the desktop's Home the line has the verdict as a badge, and its details a
card: the summary first, then the verdict, each critical path (a click opens
the diff at those lines) and the questions, with those the branch's agent can
clear marked. "Open the review page" opens the reviewer's page, if it attached
one, in your browser; a stale verdict's is not shown. "Seen · approve this head" (⇧S, Undo 5 s) is there only when it
can be taken. The terminal UI shows the summary and the verdict above the PR,
and `S` takes it after a confirmation.

**Resume last** in a worktree where a reviewer ran resumes the branch's agent's
own conversation, not the reviewer's. When lazyagent does not know which one
that is, it says so instead: pick it, or start a new one.

Verdicts are kept for 180 days in lazyagent's state directory, after the
worktree is gone too, each with what you did on that head: seen, approved,
review comments sent to the agent, approval taken back.

**What you made of a verdict** is kept with it too, so you can tell later which
checks were worth your time. You click nothing:

- `feedback`: when you ask for a change after a verdict, the branch's agent
  reports it with `review_feedback` before it changes code: your request, the
  critical paths and questions it is about (`changed: false` for one answered
  with no code change), and what it touches outside them. The worker prompt asks
  for it while the reviewer is on; a `worker_preamble` of your own has to ask
  for it too.
- `owner_outcome`: `approved_as_is` when the head you approve is the verdict's,
  or has only clean merges of the base since; else `approved_after_changes`.
  The first approval after the verdict decides; taking it back, or asking for
  another change, clears it until you approve again. When that head is not in
  your local repository there is none.
- `changed_files`: what the branch's own commits changed between the two, merges
  and the base's commits left out. A `feedback` entry is `consistent` when they
  include a file it names, or when it only has questions that needed no change.

`lazyagent status --why <branch>` shows them under the review.

In `rules.toml` the verdict is a fact like any other. For example, lines that
say how closely to look, for PRs into a project's branch:

```toml
version = 1

[[rule]]
id = "auto-ok"
says = "A reviewer found nothing that needs your own review."
when = '''
pr.state == "open" and pr.mine and pr.draft and pr.base_is_project
and item.summary and pr.verdict == "AUTO_OK" and pr.commits_after_owner_approval != 0
'''

[rule.then]
ball = "you"
level = "round"
state = "AUTO_OK: take it as seen"
```

### Agent prompts (lazyagent prompts)

The agents lazyagent starts get a short preamble; your own sessions and
skills do not. `lazyagent prompts install` adds lazyagent's guidance to your
agent CLIs: a **lazyagent skill** (status reports, decision briefs, notes,
working under an orchestrator, how rules and Why? work), rendered for the
installed version, and a short **pointer** to it at the end of your
instructions file (`~/.claude/CLAUDE.md`, `~/.codex/AGENTS.md`,
`~/.gemini/GEMINI.md`), for the CLIs it finds. `--skills a,b` also adds one
line to skills of yours (an orchestrator or planner skill).

```sh
lazyagent prompts status      # per target: installed, outdated, modified or absent
lazyagent prompts diff        # what install would change
lazyagent prompts install     # each file's diff, then y / n / q (--dry-run, --yes)
lazyagent prompts uninstall   # remove it again, file by file
```

Nothing is written without your approval of each file's diff; a file that
changed since its diff was shown is refused. Blocks sit between
version-stamped markers, so an update replaces only the block and a block you
edited is shown, not overwritten. Every write is atomic and backed up first
under `$XDG_STATE_HOME/lazyagent/prompts/backups`. `--scope repo` writes the
repo's `CLAUDE.md` / `AGENTS.md` / `GEMINI.md` instead (never the default). In
the desktop: Agents → Prompts…. Details: [docs/guides/agent-prompts.md](docs/guides/agent-prompts.md).

### Environment variables

| Variable | Effect |
|---|---|
| `LAZYAGENT_ENGINE=remote` | Same as `--remote` |
| `LAZYAGENT_ENGINE_SOCKET` | Use this engine socket (no discovery, no auto-start) |
| `LAZYAGENT_ENGINE_AUTOSTART=0` | Never start an engine |
| `LAZYAGENT_DESKTOP_BIN` | The desktop binary `lazyagent desktop` runs (else the one inside the installed wheel, then `lazyagent-desktop` on PATH, then `desktop/target/release/` in a source checkout, rebuilt first with `cargo build --release` when a file under `desktop/` is newer than it); `lazyagent desktop --help` shows which one runs |
| `LAZYAGENT_DESKTOP_PRESENT` | Desktop present mode: `fifo` (vsync), `immediate`, `mailbox`, `novsync` (default), `auto` |
| `LAZYAGENT_DESKTOP_ALL_GPUS=1` | Desktop: keep an idle offload NVIDIA GPU's Vulkan driver loaded (by default it is left out, saving ~1% of a core) |
| `LAZYAGENT_DESKTOP_NO_NOTIFY` | Desktop: no desktop notifications |
| `LAZYAGENT_DESKTOP_FONT`, `LAZYAGENT_DESKTOP_FONT_SIZE` | Desktop terminal font (default DejaVu Sans Mono, 13) |

Logging variables are under [Diagnostic logging](#diagnostic-logging).

## MCP integration

lazyagent ships an MCP server (`lazyagent mcp`) that exposes its worktree and agent tools:

| Tool | What it does |
|---|---|
| `list_worktrees` | Worktrees with their agents, statuses and session names |
| `create_worktree` | New worktree and branch; without `base_branch` it uses `default_branch` when a worktree has it checked out, else the main worktree's branch (a project orchestrator's or its agents': the project's base branch) |
| `remove_worktree` | Remove a worktree (`force` for a dirty one) |
| `spawn_agent` | Start a new agent (instruction, permission mode, resume mode, label) |
| `list_agents` / `get_agent_status` | A worktree's agents / one agent's status |
| `read_agent_output` / `send_agent_input` | Read an agent's screen / type into it |
| `stop_agent` | Stop an agent |
| `list_events` | Status changes since a cursor (to wait on agents) |
| `list_restorable` / `restore_agents` / `dismiss_restorable` | The agents an earlier engine left: list, bring back, stop offering |
| `review_verdict_report` | A reviewer agent's verdict on a draft PR ("Risk-based owner review"); refused to any other agent |
| `review_feedback` | What you asked to change after a reviewer's verdict: the critical paths and questions it is about, and what it touches outside them. Only for the agent's own item |
| `review_reply` | An agent's answer to a review comment or question from the desktop Diff view (the `comment_id` its prompt gave); shown under the code. Only the agent the comment was sent to may answer it |

Agents that lazyagent itself spawns (worktree agents and the orchestrator) get the server wired up automatically, under the name `lazyagent_app` and running the same lazyagent as the app, so a `lazyagent` server you register yourself can't shadow it. To drive lazyagent from a `claude` session you start by hand, register it once at user scope:

```bash
claude mcp add --scope user lazyagent -- lazyagent mcp
cd /tmp && claude mcp list | grep lazyagent      # verify
```

`python3 -m lazyagent.mcp_server` works too, with the interpreter that installed lazyagent (if `claude mcp add` swallows `-m`, separate args with `--`). The tools talk to a running lazyagent over a Unix socket under `/tmp/lazyagent-<pid>/` and return `No running lazyagent instance found` if none is running.

In an agent lazyagent spawned, both servers are there, and both know which agent is calling: the engine puts the agent's token and socket (`LAZYAGENT_AGENT_TOKEN`, `LAZYAGENT_SOCKET`) in the agent's own environment, and Claude starts every MCP server with it. So `notes_read()` with no arguments reads the caller's own notes on either one (as long as your `lazyagent` server runs a lazyagent recent enough to read the token).

A lazyagent server in the repo's own `.mcp.json` (any entry that runs `lazyagent.mcp_server` or `lazyagent mcp`) is turned off in the agents lazyagent spawns, by name (`disabledMcpjsonServers` in the agent's settings): they have `lazyagent_app` already, and the repo's other servers still run. A user-scope one stays, since settings cannot turn it off for one session; `/mcp disable lazyagent` in a project turns it off there.

## Development

```bash
git clone https://github.com/gioalcamofly/lazyagent.git
cd lazyagent
uv sync --group dev   # also what this repo's .mcp.json runs: .venv/bin/python
uv run pytest
```

| Tests | Run | Notes |
|---|---|---|
| Unit, integration, contract | `uv run pytest` | What CI runs |
| Python matrix (3.10, 3.11, 3.12) | `UV_PROJECT_ENVIRONMENT=.venv-3.10 uv run --python 3.10 --group dev pytest`, and the same with 3.11 / 3.12 | What CI's `test` jobs run; a venv per version keeps `.venv` (3.12, from `.python-version`) as it is. `uvx vermin -t=3.10- --violations --eval-annotations src tests` checks nothing needs more than 3.10 |
| Browser E2E (`e2e` marker) | `uv sync --group dev --group e2e`, then `uv run pytest -m e2e` | Playwright; local only, skipped without Playwright or a Chromium (Playwright's own, else system Chrome) |
| Performance (`perf` marker) | `uv run pytest -m perf` | Deselected by default; checks the [ui-plan](docs/design/ui-plan.md) §7d budgets; local only |
| Desktop app | `cd desktop && cargo test` | Real-engine tests use the repo's `.venv` (or `LAZYAGENT_PYTHON`) and are skipped without it; `cargo test -- --ignored` runs the benches. CI also runs `cargo fmt --check` and `cargo clippy --all-targets -- -D warnings` |

Docs: [docs/](docs/README.md) holds the design docs (how things are built) and proposals (what could come next).

### Diagnostic logging

Off by default. To capture a trace of a freeze or of general lag:

```bash
LAZYAGENT_LOG=1 lazyagent              # lifecycle, timers, workers,
                                       # subprocesses, spawn path, watchdog
LAZYAGENT_LOG_LEVEL=debug lazyagent    # ...plus per-chunk terminal traces
```

The log is JSON lines — one object per event, each with a millisecond
timestamp, level, logger, thread, and a `duration_ms` where something was
timed. It goes to `$XDG_STATE_HOME/lazyagent/lazyagent.log`
(`~/.local/state/lazyagent/` by default), rotated at 5 MB with 3 backups.
A detached engine has its own log: `lazyagent engine logs`.

| Variable | Effect |
|---|---|
| `LAZYAGENT_LOG` | `1` to enable, or a level name (`debug`, `info`, …) |
| `LAZYAGENT_LOG_LEVEL` | Level, overriding the above |
| `LAZYAGENT_LOG_FILE` | Write somewhere else (also enables logging) |
| `LAZYAGENT_LOG_WATCHDOG_MS` | Event-loop stall threshold, default `100` |

The watchdog is the useful part when the UI freezes: a thread outside the event
loop notices when the loop stops responding and records `loop.blocked` with a
stack snapshot of what the main thread was doing *while it was still stuck*.

Aggregating afterwards, e.g. the slowest subprocesses:

```bash
jq -r 'select(.event=="subprocess") | [.duration_ms, .cmd] | @tsv' \
  ~/.local/state/lazyagent/lazyagent.log | sort -rn | head
```

## Acknowledgements

- [lazygit](https://github.com/jesseduffield/lazygit) — the inspiration for the UX and workflow
- [Textual](https://github.com/Textualize/textual) — the TUI framework powering the interface
- [pyte](https://github.com/selectel/pyte) — terminal emulation for agent output capture
- [xterm.js](https://xtermjs.org/), [Preact](https://preactjs.com/) — the web UI's terminals and components
- [alacritty_terminal](https://github.com/alacritty/alacritty), [egui](https://github.com/emilk/egui), [wgpu](https://wgpu.rs/) — the desktop app's terminals, UI and rendering

## License

[AGPL-3.0](LICENSE)
