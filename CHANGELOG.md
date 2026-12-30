# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/),
and this project adheres to [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- Delta reviews: the reviewer agent also reads a ready PR of yours when commits
  of its own come after the head you approved (clean merges of the base alone do
  not count), and only those; and a draft's new head from its last verdict on,
  or whole after a force push. `[review.reviewer] instruction` takes
  `{review.since}` and `{review.previous}`; the verdict keeps `since` and
  `since_kind`, shown by the REVIEWER card and `lazyagent status --why`. Taking
  an `AUTO_OK` as seen on a ready PR is your re-approval of that head
- `status_report` takes `artifact_path` with a summary, instead of
  `artifact_url`: a longer page as one local `.html` file. The engine keeps a
  copy that outlives the worktree, and Home's "Open the artifact" opens it in
  the browser. The desktop opens no other `file://` link
- `review_verdict_report` takes `page_path`: a reviewer's local `.html` page with
  each critical path's diff hunk and its question. The engine keeps a copy as
  long as the verdict (`page_url`), and the REVIEWER card's "Open the review
  page" opens it, only for a verdict on the current head
- New MCP tool `review_feedback`: when you ask for a change after a reviewer's
  verdict, the branch's agent records which critical paths and questions it is
  about, and what it touches outside them. With your approval the verdict also
  keeps `owner_outcome` (`approved_as_is` or `approved_after_changes`), the
  files the branch's own commits changed since, and whether each request agrees
  with them. `lazyagent status --why` shows it; you click nothing
- Risk-based owner review: with `[review.reviewer] enabled = true` and an
  `instruction`, a reviewer agent reads each draft PR of yours once its agent
  has reported a summary, and says how closely you have to look (`AUTO_OK`,
  `FOCUSED`, `FULL`, `NOT_READY`). It runs in the same worktree with a session
  and notes of its own, within `max_concurrent_agents` (global and the
  project's share) but outside `max_spawns_per_day`; a new commit cancels it, and the
  branch's agent gets no messages meanwhile. `lazyagent pr seen <branch|#n>`
  takes an `AUTO_OK` as your approval. `status_report` takes `summary` and
  `artifact_url`; new MCP tool `review_verdict_report`; new facts `pr.verdict`,
  `pr.verdict_paths`, `pr.verdict_sha`, `pr.verdict_stale`, `pr.base_is_project`, `item.summary`;
  protocol feature `owner_review`. Off by default
- The reviewer's verdict in the UI: Home's lines have it as a badge, and their
  details a card with the agent's summary first, then the verdict, the critical
  paths (each opens the diff at its lines) and the questions. "Seen · approve
  this head" (⇧S) takes an `AUTO_OK` as your approval; it shows only when it
  can be taken. The terminal UI shows the summary and the verdict above the PR,
  with the same action on `S`
- Desktop: a full page for reading a review. Enter or `v` on a Home line with a
  summary or a reviewer's verdict (or "Open full page" in the detail pane) opens
  it in place of the list: the summary and the verdict beside the critical paths
  and the questions, then the next step and every action. The line's keys work
  there; Esc goes back
- Desktop: Home's detail pane drags up to 60 % of the window (720 points before),
  and its width is kept per repo
- Desktop: `Ctrl+Shift+=` / `Ctrl+Shift+−` / `Ctrl+Shift+0` zoom the whole window
  (75 % to 200 %), kept per repo. `Ctrl+=` / `Ctrl+−` / `Ctrl+0` are still the
  terminal's font size only
- "Resume last" in a worktree where a reviewer ran resumes the branch's agent's
  conversation, never the reviewer's; when it is not known, it is refused
- A rule of yours can hand its item to the branch's agent: `[rule.delegate]`
  with a `brief` (your text, with facts as `{pr.number}` placeholders) and an
  optional `once` (what it fires once for; the PR's head by default). Opt in
  per repo with `auto_delegate = ["rule:<id>"]`; without it, Delegate (`d`)
  sends the same brief. Same caps, attempts, restore and give-up as
  auto-delegation. The work may take several turns and ask you on the way; the
  row says who has it, that it waits for you, and how it ended. The agent ends
  it with `status_report(delegation="done" | "cannot", note=...)`. It gives the
  agent no new permission. New facts: `item.head_sha`, `pr.url`,
  `pr.last_approval`, `tracker.key`, `tracker.url`, `delegation.rule`,
  `delegation.waits`; protocol feature `rule_delegation`
- Your approval of a PR in Home (⇧A) or with `lazyagent pr approve` reaches the
  branch's agent, so you need not say it again in its terminal: one line with
  the PR, the head and your note, once its turn is over, or when it runs again.
  Several agents: the one whose status report is on the line, else the oldest;
  none: the line says "no agent here to tell". If real commits land first it is
  not told, and the timeline says so. Taking the approval back is told too. The
  toast, the timeline, Why? and the CLI say where it stands. The worker prompt
  and the lazyagent skill explain the line (update an installed skill with
  `lazyagent prompts install`). `[inbox] approvals_to_agent = false` turns it off
- An approval whose agent is not running, or ended with the engine before it was
  told, restores it, then tells it: once per approval, within
  `max_concurrent_agents`, `max_spawns_per_day` and the project's share. When a cap is full nothing is restored and the line says "not
  restored" and which cap; a head that moved restores nobody. Taking an approval
  back restores the agent only if it knew of it. `[inbox] approvals_wake_agent =
  false` keeps the old behaviour: it hears it when you restore it
- An approval that finds no agent, neither running nor to restore, starts a new
  one in the worktree and tells it: the same CLI as the last one there, resuming
  its conversation when known, with the notes it left. Once per approval, within
  the same caps, and not for a head that moved or a PR that ended. While no agent
  will hear an approval, its line in Home says so and why, with "Start agent"
  (row `approval_unheard`; `owner_approve {start_agent}`)
- An orchestrator (main, a project's or a part's) can ask you through Home:
  `request_decision` with its token files a decision brief of its own. It shows
  in the inbox under its project (name, colour, filter chip), or on one of its
  items with `key`, and opens and is answered like any brief; the answer goes to
  its session, or waits until it runs again. It comes straight to you: no
  orchestrator can answer it, whatever `escalate_via_main` says. Explain, a new
  brief, `replaces` and withdraw work as for an agent; the same brief sent twice
  is one; retiring the orchestrator closes them (the dry run lists them,
  `own_briefs`). `status_report` with `needs_user` stays refused for
  orchestrators and now points here. Their prompts and MANDATE.md say that a
  choice for you is a brief, never only a note, and that an item that waits for
  you is released as `returned`, not `done`
- The engine renders existing projects' MANDATE.md again when it starts, so they
  get the rules of the installed version; the owner's section is kept
- With `[hierarchy] enabled`, a project or a part can be retired
  (`orchestrator_retire {id, items_to?, dry_run?, note?}`, MCP and IPC; "Retire…"
  in the menu of a project's card or a part's row in the desktop; `lazyagent orch
  retire <id>` in a terminal, which shows what it does and asks first). Its open
  items move to main, or to the orchestrator you choose (a part's go to its
  project by default), with their briefs, as a move does; its parts retire with
  it; its session stops, with its notes kept, and is not offered to restore. It
  frees its place under `max_projects` and its colour. No folder, branch,
  worktree or worker is touched, so a project whose worktree is gone retires
  too. You may retire any but main, a project its own parts; the main
  orchestrator only proposes it, with a brief you accept. A retired id is not
  reused. The TUI's cards follow `hierarchy.changed` at once
- With `[hierarchy] enabled`, a project's or a part's orchestrator whose
  session is not running (after an engine restart, or an exit) can be
  started like any agent: the desktop offers Start on its card (a part:
  in its row's menu) and "Start a session…" on its page, which open the
  spawn dialog with New, Resume (pick) and Resume the last. The engine's
  `spawn_agent` takes `orch_id` with `kind: "orchestrator"` (the user or
  main only) and starts the session in the project's folder under
  `__orch__:<id>`; resuming the last takes its restorable entry's
  conversation, and a new session gets a first prompt that points it to
  its MANDATE.md, PLAN.md and NOTES.md. The engine still brings none back
  by itself: they stay in the restorable list, as before
- Desktop, with `[hierarchy] enabled`: a project's or a part's card opens
  its orchestrator's terminal (Talk, Enter, a click on its header) under a
  header line with what it is and its counts; a part run as a subagent
  says it has no session. New part is offered for pseudo projects too, and
  the auto-delegation menu offers `base_sync`. Projects keep distinct
  colours (a palette of 8, light and dark) in the sidebar, on Home and in
  the TUI's cards: the engine stores one per project (`color` in
  `orchestrator_list`, the lowest free), where hashed hues put several on
  near-identical yellows. `orchestrator_list`'s nodes carry their session's
  `agents`
- `escalated {by, via}` on a row also when a project's or a part's
  orchestrator hands an item it held back to the user (returned, its hold
  lapsed or its session gone), not only when a brief climbed: a red CI that
  climbs through billing reads "⇡ escalated by billing"
- Desktop Home by owner (`[hierarchy] enabled`): each card names its owner
  path (`billing › api`) and, when its brief climbed a project's or a
  part's orchestrator to you, `⇡ escalated by <orch>`; In flight groups by
  the owner's top-level project instead of the feeder's; a chip per
  project ("only billing") narrows every zone (the keyboard walks only what
  shows); the card's colour is its owner project's, as on the sidebar card;
  the detail pane's FACTS adds Owner and Escalated. A strip of
  orchestrators, folded by default (kept per repo), has one line per
  running one: what it says it does, what it holds, the briefs it answered
  today. Off, Home is as it was
- `status_list` with `[hierarchy] enabled`: rows carry `escalated` (`by`,
  the orchestrator that passed the brief up first, and `via`, its hops) and
  the result carries `orchestrators` (each active one: running or not, its
  last report, its passes and holds, its answers today). A project
  orchestrator may now `status_report` a note too
- Model per agent for Codex and Gemini: `spawn_agent`'s `model` now starts
  them with `codex -m <model>` / `gemini -m <alias>`, from their own
  `[agents.models]` tier lists (defaults: Codex's current model ids, Gemini's
  `flash-lite`, `flash`, `pro`). The `"default"` ceiling reads each CLI's own
  default (Codex's `config.toml` `model`; Gemini's `GEMINI_MODEL`, else
  `model.name` in its settings), and that model (with Codex's reasoning
  effort) is copied into the config home lazyagent starts them with, so
  their default stays the user's. `[agents] model_ceiling` also takes a
  table per provider. A restore relaunches them on the same model.
- Project orchestrators (`[hierarchy] enabled`, off by default):
  `orchestrator_create` (MCP and IPC; the user or the main orchestrator,
  at most `max_projects`) starts an orchestrator of its own for a real
  project (an epic and a base branch, with an integration worktree on it)
  or a pseudo one ("bugs", "misc"). It runs in a project folder in the
  state dir (`MANDATE.md` with the no-repo-edits rule and the owner's
  `small_changes: commit | pr`, `BRIEF.md`, `PLAN.md`, `NOTES.md`,
  `AGENTS.md`) with the repo as an extra directory, next to one
  long-lived project worker for small changes. Its spawns and worktrees
  are the project's, its workers' finished turns are held for it
  (`orch:<id>`), its approvals reach Home, and `restart --restore` brings
  it and its worker back
- Routing and mandate per project (`[hierarchy] enabled`): a worker's brief
  or question, and the finished work the engine holds, go to the
  orchestrator that owns its item (its project's, else the nearest running
  one above it), not to main. Escalation climbs one hop at a time (project,
  then main, then you; `escalate_via_main = false` skips main), on
  `decision_escalate`, past `escalate_after_min` per level, or when the
  holder is gone; the row reads "<project> · looking" and carries `routed`
  (holder, hops, when it climbs), and the brief's timeline and Home detail
  show the path. A project orchestrator answers only within its mandate
  (`[hierarchy.mandate.project] away_allow` shortens it, decision caps per
  orchestrator), acts only on its own items, worktrees and agents, creates
  no orchestrator and never removes a worktree; its worktrees start from
  its base branch
- Part orchestrators (`[hierarchy] enabled`): `orchestrator_create` with
  `level="part"` and `parent` (the user, main, or that project's own
  orchestrator; never a part; at most `max_parts_per_project` per project)
  starts `<project>.<part>`, a session in a folder under its project's
  (`parts/<part>/`: `MANDATE.md` with its scope, `PLAN.md`, `NOTES.md`,
  `AGENTS.md`). A part owns the worktrees it creates (they start from its
  project's base branch) and the workers it spawns, within its project's
  share; it creates no orchestrator and moves nothing; it answers quick
  briefs only by default (`[hierarchy.mandate.part] away_allow`); its
  workers' briefs come to it first and climb to its project after
  `escalate_after_min.part` (5 min) or on `decision_escalate`.
  `restart --restore` brings it back. Experimental: `[hierarchy] part_mode
  = "subagent"` writes a part as a Claude subagent of its project's
  session (`.claude/agents/<part>.md` in the project folder) instead of a
  session; the project answers for it
- TUI sidebar as cards when the orchestrator hierarchy is on and has a
  project: one bordered card per orchestrator (main, then each project
  with its parts inside), the level glyph (◆ ■ ▪) and the project's colour
  on the border, each project's and part's header with its base or kind
  and its session's state. j/k walk the rows as before; no drag, no
  dialogs. Off, the flat list it was
- Per-project shares of the spawn caps (`[hierarchy.shares]`, defaults 6
  running agents and 15 spawns a day; the global caps still bind): a spawn
  into a project's item past one is refused and says which.
  `orchestrator_create`'s `limits` (and the desktop dialog's, which now
  starts at the config's values) are applied and can only lower them.
  `orchestrator_list` gives the shares and a `red` count (red CI or a
  conflict) per node
- Auto-delegation for project items (`[hierarchy] enabled`): a mechanical
  fix (red CI, conflict, dead agent) on an item a project owns runs on
  behalf of its orchestrator. A spawn takes from the project's share as well
  as the global caps (a project at its share waits for a free slot, it is
  never over-spawned) and needs `spawn_worker` in the project's mandate; the
  spawned agent's finished turns are held for the project orchestrator.
  What fails twice is routed to the project orchestrator like a worker's
  brief (it answers or escalates one hop at a time), not straight to you.
  New kind `base_sync` (`[inbox] auto_delegate`): a real project's
  integration branch behind the repo's base gets a brief to its project
  worker to merge the base in and push, with no PR. Main's items, and
  everything with the hierarchy off, are unchanged
- Desktop sidebar as cards when the orchestrator hierarchy is on and has a
  project: one card per orchestrator (main, then projects by recent
  activity), its parts as blocks inside their project's card, the
  integration worktree first. Compact, each line's state as one icon named
  in its tooltip and to screen readers; the project's colour as the card's
  top band; needs-you, red and running counts per card, which folds to its
  header (kept per repo). Actions on hover or keyboard focus. Keys: ↑ ↓
  between rows, Tab between cards, ← → fold, Enter opens; ⇧N opens "New
  project orchestrator" (a part with a project selected), which calls
  `orchestrator_create` and says "not available" on engines without it.
  Off, or with main only, the sidebar is the single list it was
- Moving items between orchestrators (`[hierarchy] enabled`):
  `hierarchy_move` (MCP and IPC) gives a work item another owner, or puts a
  part under another project. You and the main orchestrator move any item
  and any orchestrator but main; a project orchestrator only its own items,
  to itself or one of its parts; a part or a worker nothing. The item's
  open briefs routed to an orchestrator re-route to the new owner ("moved
  to <new>" on the timeline), a hold by the old owner ends, and the
  worker's next finished turn is held for the new owner. A PR on another
  base than the new owner's is reported, never retargeted; `retarget` asks
  the new owner's orchestrator to tell the worker. Each move is a timeline
  step, a line in both orchestrators' notes, and a `hierarchy.changed`
  event (also sent when an orchestrator is created); `dry_run` previews it.
  In the desktop card sidebar, `m` (or "Move to…" in a row's context menu)
  opens "Move to…" for the selected worktree or part, and dragging a
  worktree onto another card (or a part's row) opens the same
  confirmation: the targets you may choose, ⚠ on a base mismatch with
  "ask the worker to retarget", and a note when an open question moves
- Desktop Home's detail pane is a schematic page: a header (the kind as a
  tag, the title large, the PR's title, the PR's way from commits to merge
  with the current step marked), a NEXT STEP box with what to do now and
  its main action, the facts as a label/value grid, and the other actions
  with their keys. `n` there shows the agent's session notes in the pane
  (goal, decisions, doubts, pending, don't touch); `v` opens a brief behind
  the card's top item too
- Desktop Home as cards by zone: each line is a compact card with its
  feeder project's colour on the left edge, the action (or who has it)
  first, the fact and its age, and PR, CI and a running agent as icons
  (named in tooltips and to screen readers); a card's first actions show on
  hover or selection. Focus mode on `f`: one inbox card at a time, open,
  ↑ ↓ (j k) to move, Enter opens, the card's keys act, Esc leaves. Past
  1200 points of width the open card shows in a resizable pane on the
  right. Comfortable density is a toggle. In flight's fold moves to `i`
- Orchestrator hierarchy, first phase (`[hierarchy] enabled`, off by
  default): the engine keeps main, project and part orchestrators and each
  work item's owner (from whoever created its worktree or spawned its first
  agent: an orchestrator, the owner of a spawning agent's item, else main),
  across restarts. `status_list` rows carry `owner {id, level, title, path}`;
  the read-only `orchestrator_list` (MCP and IPC) shows the tree with counts
  per node. Off, rows and files are unchanged
- Model per agent: `spawn_agent` takes a `model`, an alias of the
  provider's ordered `[agents.models]` tier list (Claude: `haiku`, `sonnet`,
  `opus`), started as `claude --model <alias>`. Capped at `[agents]
  model_ceiling` ("default": the CLI's own default at spawn time): above it
  the model is clamped down and the result says so (`clamped_from`); an
  unknown alias is an error. The model is recorded in the restore manifest
  and shown in `list_agents` and `status_list` rows
- `lazyagent prompts install|status|uninstall|diff`: lazyagent's guidance in
  your agent CLIs' prompts (a generated `lazyagent` skill and a short pointer
  in `~/.claude/CLAUDE.md`, `~/.codex/AGENTS.md` or `~/.gemini/GEMINI.md`;
  optional lines in skills you pick), each file's diff approved before it is
  written, with backups and version-stamped markers. Desktop: Agents →
  Prompts…; "Prompts outdated" after an upgrade
- Review requests in Home: a teammate's open PR that asks you (or a team of
  yours) for a review is a Round line, "Review", with no worktree needed; it
  goes once you review, when the request is withdrawn or the PR closes. One
  GraphQL search per repo per PR poll (2 rate-limit points);
  `[status] review_requests = false` turns it off. A feeder's work item whose
  URL or ticket matches the PR joins that line
- Rule facts `pr.mine`, `pr.author` and `pr.review_requested_from_me`
- `[agents] permission_mode` (in `.lazyagent.toml`, or for every repo in
  `~/.config/lazyagent/config.toml`): the mode agents are spawned in, "cli"
  (the CLI's own default), "bypass", or Claude's `--permission-mode` values.
  `spawn_agent` and `restore_agents` take a `permission_mode`; each agent's
  mode is recorded, listed and reused by restores. Desktop: a Permissions
  picker in the spawn dialog, preselected with the configured mode; a tab
  names a mode other than "cli"

### Changed
- `tracker.qa` can come from two sources at once: with a `qa_field` in
  `[jira.qa]`, the status mapping is read too, and `qa_precedence` says which
  wins (default `["status", "field"]`: the status, then the field where the
  status maps to nothing). An entry may be narrowed to one value
  (`"status:tested"`). **Different from before** only for a config with both a
  `qa_field` and status names in `[jira.qa]`: the names used to be ignored. Set
  `qa_precedence = ["field"]` to keep reading only the field
- Auto-delegation leaves alone what is not an agent's to touch: a parked or
  feeder-waiting row, and an item an orchestrator holds or you passed to it.
  The row and Why? say `auto-delegation skipped: <reason>`. An approved PR is
  still delegated (red CI, a conflict): park it to keep it untouched. A spawn
  refused by `max_concurrent_agents` or `max_spawns_per_day` no longer uses up
  an attempt: the row says "auto-delegation waiting for a free agent slot" and
  the attempt runs once the caps have room
- The lazyagent skill: while the user is talking to you in your terminal, ask
  there in plain text, and use `request_decision` when they are away; a brief
  answered in conversation is closed right away with `decision_withdraw`
  (agents cannot `decision_answer` their own); a finished hand-off to the
  user is `needs_user=true`, never `ball="others"`; a new agent's first
  `status_report` replaces an older agent's report on the row. Orchestrators
  and planners: park a work item with `waiting` only when nothing more will
  happen on it, and clear it when work restarts
- A feeder's park (`work_items_upsert` `waiting`) ends when an agent on the
  item's branch starts a new turn after it was set, with a timeline step
  "park by feeder:<source> ended: agent <id> working again". The user's own
  parks, and a feeder park `until agent_stopped`, are untouched
- Workers spawned by an agent (a project agent calling `spawn_agent` from its
  worktree) count as that agent's: `spawned_by` reads `agent:<id>`, their
  finished work ("agent finished", "changes requested") is held for that agent
  and it is woken with the same line the orchestrator gets, instead of landing
  in your Round. The row reads "agent <id> · <note>". The agent releases (or
  renews) only its own holds. If it is gone, the orchestrator holds it; with
  no orchestrator either, it is yours, as before
- The desktop's quick spawn and Delegate → Spawn no longer force "not bypass":
  the configured `[agents] permission_mode` applies (else the CLI's default,
  as before)
- A teammate's PR checked out locally reads as theirs: the built-in Merge and
  "Address review" are for your own PRs, and the README's owner-review recipe
  asks `pr.mine`
- The worktree list shows a ticket ID from the branch name for any project key
  (`TASK-123`, `ENG-42`), not only for one hard-coded prefix

### Fixed
- Desktop: long names no longer push a side panel over its neighbour. The PR
  panel (a long check name) and the sidebar (long worktree, agent and part names)
  grew to their maximum, the PR panel over the worktree; the notes panel's buttons
  ran out of it when narrow. Check names wrap, the sidebar's names end in "…", and
  every panel keeps its width whatever it holds. A long agent tab no longer takes
  the terminal under the PR or notes panel (the tabs scroll sideways), the Diff
  view's toolbar wraps instead of doing the same to the code, and a header with
  no room for its buttons no longer starts the terminal under the sidebar
- Home (desktop): a brief with long options no longer pushes the detail pane
  under the list, where the cards and the toolbar covered it. The options wrap,
  in the pane and in a card opened in place on a narrow window, and the pane
  keeps its width whatever it holds
- With `[hierarchy]` on, a worktree a project's or a part's orchestrator makes with
  the MCP `create_worktree` is its own. The tool did not say who called, so the
  worktree went to main and the orchestrator's `spawn_agent` in it was refused;
  without `base_branch` it now starts from the project's base branch, too. The
  owner is recorded before a custom create command runs, so it holds while a slow
  bootstrap goes on (or fails after making the worktree), and a call with the token
  of a session that is gone is refused instead of giving the worktree to main
- With `[hierarchy] enabled`, a project or part orchestrator can no longer
  read, type into, stop, restore or dismiss agents outside its project over
  MCP. `read_agent_output`, `send_agent_input`, `stop_agent`, `restore_agents`
  and `dismiss_restorable` never said who called, so the engine took it for
  you. The refusal names the owner; `restore_agents` and `dismiss_restorable`
  need `ids` from such an orchestrator. Its own session and its parts' stay
  its to drive. You and the main orchestrator can still act on any agent, and
  the timeline now says which agent or orchestrator stopped or dismissed one,
  not "user"
- With `[hierarchy] enabled`, a call with the token of an agent that is gone no
  longer gets past the scope check: `read_agent_output`, `send_agent_input`,
  `stop_agent`, `restore_agents` and `dismiss_restorable` refuse it, as
  `create_worktree` and `spawn_agent` do. With the hierarchy off, nothing changes
- A project's or a part's orchestrator can write its workers' session notes
  (`notes_append`, `notes_replace_section`), and its parts': only main could. On
  another project's agent it is refused, and the error names the owner
- One approval in Home could show twice on the timeline at the same second
  ("you approved b1c2d3e"): a second press while the PR was still being read was
  recorded too, and Undo then brought back the first. A head already approved is
  not recorded again
- Desktop: a question or an approval in a project orchestrator's terminal shows on
  Home with its project's name and colour, and "Open terminal" opens it (it named
  the line after an internal key and opened nothing)
- A merged or closed PR no longer hides a live question. An open brief, an
  approval, a question (a dialog, or the one a finished turn ends with), a
  `needs_user` said after the PR ended, a failure or a hang, an exit in the
  middle of a turn and an item an orchestrator returned put the row back in the
  inbox; answering takes it back to done. A finished turn, and the dead PR's red
  CI, reviews and conflicts, do not. While an agent works on such a row it reads
  "working · merged" with the ball at the agent, not done. A row you closed opens
  only for something asked after that. Open briefs no longer expire when the PR
  merges while their agent can still get the answer; hidden ones over a day old
  expire at the first start instead of coming back
- Desktop, with `[hierarchy] enabled`: the sidebar cards' 🚩 means what
  Home's inbox means. An agent idle at its prompt raised one too, so it came
  back after every answered question; now a worktree, a part and a card count
  one per work item that is yours (however many agents it has), so a
  dismissed, parked, held or passed one has none, and an agent blocked on a
  question or an approval shows at once, before its row does. A card also
  counts its items with no worktree. An orchestrator idle at its prompt shows
  as idle; one blocked is named on its card. `orchestrator_list` no longer
  counts a parked item as yours, and the TUI shows an agent's question as
  "input", apart from an idle agent's "waiting"
- The engine notices by itself, within a couple of seconds and with no
  client open, when git changes a worktree outside lazyagent: a branch
  switched or created, a HEAD detached, a worktree added or removed. Before,
  it listed the worktrees only at its start, after its own create or remove
  and on a refresh (`r`), so an agent that ran `git switch` went on under
  its old branch, often a merged PR's done row, and what it asked reached
  nobody. As an agent's turn ends its branch is read first, so "agent
  finished", its questions and the orchestrator's holds are on the right
  item. The new branch never shows the old one's PR or CI (its own PR is
  asked for at once), and who spawned the agent, its report, its open briefs
  and the passes and holds on it move to the new item; before, a finished
  worker that had switched was no longer held for its orchestrator. Labels,
  parks and the timeline stay with the branch, whose item reads "worktree
  switched branch" for a day. It reads git's own files and runs `git worktree
  list` only when they changed; new commits on the same branch update the
  list's heads at most every 30 seconds, and when a turn ends
- The engine's `git status` no longer takes the worktree's index lock. It could
  hold it just as an agent ran `git switch`, `add` or `commit` there, which then
  failed with "Unable to create index.lock"
- Nor does reading a worktree's diff: `git diff` rewrote the index, under its
  lock, when a file had a new timestamp and the same content
- An edited `rules.toml` (yours, or a repo's once allowed) applies at once: the
  next status pass, `lazyagent status` and `--why` read it. The engine looked at
  the files only on its one-minute timer, so until then rows and `--why` went on
  with the old rule and its old line. An edit that keeps the file's size and
  timestamp is noticed too, a change of only a rule's outputs, `[review]` or
  `[ci]` now tells clients (`rules.changed`), and a file that cannot be read
  keeps the last good rules, as one that does not parse does. The engine's log
  has a line per reload and one per new error in the files
- A worktree in the middle of a rebase or a bisect keeps its branch and its
  item, instead of one item per commit on the way
- With `[hierarchy] enabled`, a work item no longer goes to main when its
  worktree switches to a new branch: a branch in a project's worker worktree
  stays the project's, and in any other worktree a new branch keeps the
  previous one's owner, also through a rebase and across an engine restart.
  A move, a creator's record and a feeder's project still win; nothing is
  inherited from the default branch, in the main checkout or by a worktree
  made again at the same path. A project's worker item misplaced before
  this corrects itself when the engine starts
- An orchestrator's own session (main's, a project's or a part's) never
  takes a spawn from `[orchestrator] max_concurrent_agents` or
  `max_spawns_per_day`, also when main starts one; only agents in
  worktrees count (a project's worker does)
- `lazyagent engine restore` names a project's or a part's orchestrator
  (`(orchestrator mcp)`) instead of listing it as main's
- Desktop: hovering a project's card no longer pushes its rows down (its
  actions sit in the header's line), so a drag starts on the row aimed at
- A TUI on a separate engine no longer asks for `orchestrator_list` on
  every worktree-list change while the hierarchy is off
- Desktop tests: the notes round trip waits for the engine's file writes
  instead of a fixed deadline (it failed under load)
- Desktop Home's card list fills the width up to the detail pane (or
  Home's edge without it) instead of stopping at 1100 points, which left a
  wide empty gap on large windows. Focus mode's single card keeps the cap.
- An engine restart no longer ends passes and holds silently. A pass to the
  orchestrator and the orchestrator's, the engine's and a project agent's
  holds still end with the engine (they are not kept), but the engine now
  records them on every change, so a crash counts too, and at its next start
  puts on each item's timeline and note "orchestrator's hold ended: engine
  restarted" ("agent <id>'s hold …", "pass to orchestrator …"), or "…
  lapsed while the engine was stopped" when its time had passed. The item
  falls back to its own line, usually your Round; nothing is held again and
  nobody is woken. An item whose worktree is gone is dropped quietly
- Losing and regaining GitHub is visible. The engine logs the recovery at
  warning level too, once, with how long GitHub was down ("GitHub available
  again after 3 min 12 s (N failed attempts)"); before, only the outage was
  in the log. Home shows a banner while GitHub does not answer, "GitHub
  unavailable since HH:MM: PR, CI and review data may be missing or stale",
  and `lazyagent status` prints the same line under its counts; both clear
  when GitHub answers. `status_list.github.since` is also set when `gh` is
  not installed
- The first PR data no longer comes minutes after the engine starts: the PR
  poller's first round runs at start (it waited a full minute, and the
  Actions and review request polls wait for it), and until GitHub has
  answered once the first five retries come a minute apart before the
  backoff doubles. A network that came up two minutes after boot left the
  rows without PR data for four minutes
- A worker's hand-off (`status_report` with `needs_user`) no longer vanishes
  when its agent is stopped or exits: the Round item and its note stay until
  you dismiss it, look at it, take back a gesture on it, answer another agent
  there, or a new agent starts in the worktree; or the item closes
- Stopping an agent and dismissing a restorable one write a timeline step
  with who did it (timeline kind `agent`)
- A notice the engine types into an agent's terminal (a wake of the
  orchestrator, a decision's answer, a delegation, an auto-delegation's brief)
  no longer mixes with what you are typing there, or submits it. It waits while
  your draft is at the prompt or you typed in the last 3 seconds, and goes once
  when the prompt is free; after a minute the row shows "notice waits on the
  prompt". Holds still time out to you. Grey suggestions are not drafts. Codex
  and Gemini: judged from the keys the terminal saw, not the screen. Keys that
  arrive while a line is being submitted go right after it. An auto-delegation's
  brief no longer doubles when its item comes back while the first still waits.
  An explicit `send_agent_input` still goes at once; its result warns if a
  draft was there
- A Claude agent that ends a turn with its own background work running (a
  background shell, a Monitor on a command, a subagent, a pending wake-up) or
  that woke by itself and ended its turn again no longer reads as "agent
  finished": no "Your turn", no hold for the orchestrator, no spent
  auto-delegation attempt, no "possibly hanged". Read from the Stop hook's
  `background_tasks` and `session_crons`. Its `status_report` survives the
  wake-ups. Done and the hold fire once when the turn ends with nothing left;
  with no wake-up for 2 h it falls back to the usual finished state. Questions
  and approvals still reach you
- A freshly spawned or restored agent is no longer reported as finished
  before its first turn. A Claude agent spawned with an instruction is
  `running` ("starting") until that prompt is submitted, instead of `waiting`
  "at its prompt" for a few seconds; a restore, or a spawn with no
  instruction, still waits at its prompt but opens no "Your turn" item and no
  hold for the orchestrator until it has had a turn (new item fact
  `agent.turned`; `agents.idle` counts only agents that have had one).
  Auto-delegation no longer counts an attempt as failed before its agent's
  first turn, so a slow start spends one attempt and sends its brief once

## [0.8.0] - 2026-10-15

### Added
- Claude agents get a predictable session name (`--name <worktree folder>-<agent
  id>`, `<repo>-orchestrator` for the orchestrator), reported as `session_name`
  by `list_worktrees` and `list_agents`. Other Claude sessions reach them with
  Claude Code's built-in `SendMessage`
- The orchestrator prompt teaches `SendMessage` and `notify_when_idle` for
  Claude workers instead of typed input, and tells the orchestrator its own
  session name so workers can report back
- `[agent] cross_session_inbound` (`accept`, `hold` or `refuse`) sets Claude's
  `crossSessionInbound` for spawned agents
- `list_events` MCP tool: a cursor-based log of every agent's status changes
  across all worktrees. It never blocks; `spawn_agent` and `send_agent_input`
  return a `cursor` to read it from. Groups (`idle`, `blocked`, `finished`,
  `not_running`) filter it
- `send_agent_input` now reports whether the agent picked the text up:
  `delivery` is `confirmed` once the agent starts a turn, `unconfirmed` if it
  didn't react within `LAZYAGENT_INPUT_CONFIRM_TIMEOUT` (5 s), or `busy` if it
  was mid-turn. It warns when the text answered a permission prompt or question
  rather than starting a new prompt

### Fixed
- A subagent tool call that Claude Code reports after the agent's turn has
  ended no longer shows the agent as `running` for about a minute. It was seen
  after a turn a `notify_when_idle` subscriber was waiting on
- A Claude agent that has sat idle at its prompt is reported as `waiting`,
  not `waiting_for_user`. Claude's idle reminder was mapped like a dialog, so
  `list_events` put idle agents in the `blocked` group and `send_agent_input`
  warned that the text "answered that dialog"
- Claude agents spawned by lazyagent now actually get lazyagent's MCP server.
  It was written into the `--settings` file, where Claude Code ignores
  `mcpServers`; it now goes in a per-agent file passed with `--mcp-config`
- The per-agent MCP server is named `lazyagent_app` for Claude, Codex and
  Gemini, so a user-registered `lazyagent` server can't shadow it with another
  lazyagent install
- Removing a worktree reports its agents as `exited` in `list_events` instead
  of dropping them silently
- Status changes of hidden or quiet agents arrive within a second; every
  agent's hook log is now polled once a second instead of only when a visible
  agent printed something
- Claude agents now report `running` at the start of every turn, including
  turns that use no tools; before, such a turn never left `waiting`, so nothing
  could tell it had happened
- `send_agent_input` no longer leaves the text sitting unsent in the agent's
  prompt. The text and the Enter that submits it went out as one PTY write, so
  the agent CLI read them as a single chunk and — past ~64 characters — parsed
  the trailing CR as a character inside the message instead of a keypress.
  Short messages submitted, longer ones didn't, which is why it looked random.
  The text is now framed as a bracketed paste (when the agent has asked for
  DECSET 2004) and the submit key is written separately, once the agent has
  shown it read the text. `LAZYAGENT_SUBMIT_ACK_TIMEOUT` and
  `LAZYAGENT_SUBMIT_SETTLE_DELAY` tune that handshake
- Terminal modes (mouse tracking, bracketed paste) are now tracked for hidden
  terminals too — MCP input usually targets an agent the user isn't looking at
- Pasting into a terminal pane forwards the text as a real paste, so embedded
  newlines are content rather than keypresses
- PTY writes are resumed on a short write instead of silently dropping the tail

## [0.7.0] - 2026-09-29

### Added
- Opt-in diagnostic logging for chasing UI freezes and lag. `LAZYAGENT_LOG=1`
  traces startup and shutdown, every timer tick, every background worker, every
  git/`gh` subprocess with its duration, sidebar selection changes, panel and
  shell creation, the whole spawn path from `Ctrl+J` to the agent's first byte
  of output, and PTY start/stop. `LAZYAGENT_LOG_LEVEL=debug` adds the per-chunk
  terminal traces: feed, render and screen-scan durations, plus which repaint
  path each chunk took and over how many rows. A watchdog logs a
  warning with a stack snapshot whenever the event loop stops responding for
  more than 100 ms, which is the trace that names whatever froze the UI.
  Output is JSON lines at `$XDG_STATE_HOME/lazyagent/lazyagent.log`, rotated at
  5 MB with 3 backups; `LAZYAGENT_LOG_FILE` overrides the path. Nothing is
  logged, and no cost is paid, unless it is switched on
- `Alt+G` refreshes the git status of the selected worktree on demand, without
  re-listing worktrees the way `r` does

### Performance
- The Diff tab no longer inlines whole untracked files without limit. A
  worktree holding a few large eval dumps produced 287 MB of "diff", and
  Textual re-measures a Static's content by word-wrapping all of it on every
  layout pass — which is what made opening an agent take over a second, and
  got worse the longer the session ran. Untracked files over 32 KB are now
  listed by name and size, the whole diff is capped at 64 KB, and long lines
  are trimmed. On the affected repo: 287 MB to 65 KB, and the main-thread
  cost of showing it from about a minute to 40 ms
- Moving through the sidebar no longer runs a `git diff` for every worktree
  passed through; like the git status refresh, it waits for the selection to
  settle first
- A pane now repaints only the rows that changed instead of all of them. An
  agent's output arrives in small pieces — a spinner tick, a few streamed
  tokens — and each one used to repaint every visible row: a traced session
  spent 43 seconds rendering against 1.2 seconds parsing, with 95% of those
  repaints caused by chunks under 100 characters. Measured at 9.25 ms to
  1.76 ms per chunk, and 42 rendered rows down to 1.7
- Terminal panes render roughly 7x cheaper per frame: rows are run-length
  encoded into styled segments instead of being built a character at a time,
  and resolved styles are cached per pane
- Scrollback now costs ~2.8 MB per terminal instead of ~91 MB at the 5000-line
  default, and no longer holds GC-tracked objects. Full garbage collections
  with six worktrees' worth of history drop from ~800 ms — a visible freeze of
  the whole UI — to under 20 ms, and no longer grow with the number of
  worktrees that have scrollback, idle or not
- Terminal output parsing is ~3x faster for plain ASCII, which is most of it.
  Each additional streaming agent now costs about a fifth of what it did, so
  several busy worktrees no longer saturate a core

### Fixed
- The periodic git-status refresh no longer freezes the UI. It ran `git status`
  for *every* worktree, serially, on the message pump — about three seconds of
  a completely unresponsive app twice a minute on a repo with 22 worktrees. It
  now runs in a worker thread, polls only the selected worktree, and does so
  once a minute instead of twice. Every worktree still refreshes on `r`, on
  create/remove, and on MCP worktree changes
- Scrolling the sidebar no longer fires a `git status` for every worktree
  passed through — the selection-triggered refresh waits for the selection to
  settle first
- A styled cell in the rightmost column of a terminal is no longer painted with
  its left neighbour's style (visible as a box border or right-aligned badge
  losing its colour)

## [0.6.0] - 2026-07-14

### Added
- Multiple agents per worktree: press `s` to spawn additional agents in the
  selected worktree; each gets its own tab to the left of the Diff tab. `x`
  stops the active agent tab, and the sidebar shows a roll-up status (e.g.
  `waiting (+1)`) when a worktree runs more than one agent
- New `list_agents` MCP tool returning per-agent id/label/status; `spawn_agent`
  now returns the new `agent_id` and no longer rejects a worktree that already
  has a running agent
- `agent_id` is now an optional parameter on `stop_agent`, `get_agent_status`,
  `read_agent_output`, and `send_agent_input` — omit it when a worktree has a
  single agent; supply it (else an error lists the choices) when there are
  several. `list_worktrees` gains an `agents` array alongside the scalar
  `agent_status` roll-up
- Cycle between agent tabs with `Alt+]` (next) and `Alt+[` (previous); `Alt+n`
  and `Alt+p` do the same on terminals that drop the Alt modifier from bracket
  keys

## [0.5.3] - 2026-06-17

### Fixed
- Newly-mounted `WorktreePanel` is now hidden until activated, fixing a phantom pane that stacked under the visible panel when an MCP `spawn_agent` targeted a non-focused worktree

### Performance
- Cut idle CPU and worktree-switch spikes on the navigation hot path: skip no-op terminal resizes, coalesce hidden-terminal stdout, throttle screen scans, and move the selected-diff git subprocess off the message pump

## [0.5.2] - 2026-05-12

### Fixed
- `send_agent_input` now sends a carriage return so the TUI actually submits the input
- Custom `[worktree] create` command runs in the repo root via subprocess and no longer requires a worktree selected in the UI, unblocking MCP-driven orchestration

## [0.5.1] - 2026-05-07

### Fixed
- Add missing MCP tools and wire missing parameters
- Auto-discover IPC socket and add `.mcp.json`
- Filter DCS/CSI escape sequences that pyte 0.8.2 mishandles
- Harden MCP/IPC layer, pyte filter, and PTY capture

## [0.5.0] - 2026-04-24

### Added
- MCP server and IPC layer for orchestrator communication
- Orchestrator UI panel with dedicated sidebar entry
- Orchestrator system prompt wired to MCP
- Pass initial instruction to spawned agents via CLI argument

### Fixed
- Critical bugs and efficiency issues in MCP/IPC layer
- Unified instruction type and fixed brittle test assertions
- Thread socket_path to all providers for IPC spawn

### Changed
- Eliminated orchestrator/worktree code duplication
- New dependency: `mcp>=1.0.0`

## [0.4.0] - 2026-04-04

### Added
- Mouse text selection in terminal panes (double-click word, triple-click line)
- System clipboard copy support for terminal selection
- Session resume support in spawn modal and agent providers

### Fixed
- Terminal cursor visibility by applying cursor style after character styles
- Line ending normalization in terminal
- Improved spawn modal UX

### Changed
- Improved terminal cursor styling and cached resolved default colors for better performance

## [0.3.2] - 2026-03-31

### Fixed
- Terminal cursor visibility by applying cursor style after character styles

### Changed
- Improved terminal cursor styling and cached resolved default colors for better performance

## [0.3.1] - 2026-03-19

### Fixed
- Stale `SENTINEL_SYSTEM_PROMPT` import in test_center_panel causing CI collection failure
- Updated sentinel-based test assertions to match new hooks-based observer approach

## [0.3.0] - 2026-03-19

### Added
- Provider observability: real-time agent lifecycle detection via JSONL log tailing for Claude, Codex, and Gemini
- Claude observer with tool-use hook detection and `--settings` flag support
- Codex and Gemini observers with structured event parsing
- `AgentObserver` base interface and `CompositeObserver` for combining observation strategies
- Rich agent status model with lifecycle confidence levels
- Remove worktree modal with force-removal toggle (`f` key)

### Changed
- Worktree removal now supports `--force` flag for dirty worktrees
- Pending observer events are flushed on PTY disconnect

## [0.2.2] - 2026-03-16

### Fixed
- UnicodeDecodeError when viewing diffs with binary or non-UTF-8 files (e.g. PDFs)

## [0.2.0] - 2026-03-05

### Added
- Agent provider interface: pluggable support for multiple agent CLIs
- Gemini provider support (`--approval-mode=yolo` for dangerous mode)
- Integration tests for app startup and provider configuration

## [0.1.0] - 2026-03-03

### Added
- Textual-based TUI for managing coding agents across git worktrees
- Multi-worktree management (create, remove, navigate)
- Real-time agent output streaming
- Sentinel-based status detection for agent completion and input prompts
- Scrollback buffer with PageUp/PageDown and mouse wheel support
- Diff tab showing working tree changes (tracked + untracked)
- PR/CI status widget per worktree (requires `gh` CLI)
- Embedded terminal pane for direct worktree interaction
- Configurable agent provider (`claude` or `codex`) via `.lazyagent.toml`
- Configurable worktree create/remove commands with placeholders
- `py.typed` marker for type checking support

### Fixed
- Agent session lifecycle: crash on re-spawn, incomplete cleanup, and stale terminal on exit
- Paste handling and visual glitches
- Local environment variables now exported to spawned agents
