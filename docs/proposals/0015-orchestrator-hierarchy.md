# 0015. Orchestrator hierarchy: main, project and part-of-project orchestrators

- **Status:** Accepted (owner, 2026-12-07). Every design question is decided (see "Decided by the owner"):
  - divide by project (D1), with an upgraded engine auto-delegation for mechanical fixes and no service orchestrators;
  - the hybrid architecture;
  - orchestrators never edit the repo, and each project keeps one long-lived worker;
  - a card sidebar;
  - Home as cards by zone, with focus mode and a detail pane.

  Two technical checks remained for phase H2; their results are under "Open questions". Design only: no product code in this round.
- **Design refs:** [0013](0013-inbox-and-status.md) "The orchestrator", [inbox-plan.md](../design/inbox-plan.md) §5c (mandate, routing, holds, agent-spawned workers, projects I6), [0011](0011-session-notes.md) (notes, agent token), [0009](0009-restore-after-reboot.md) (restore), [desktop-app.md](../design/desktop-app.md) (sidebar), `engine/orchestrator.py`, `engine/claims.py`, `engine/methods.py` (`spawn_agent`, `SpawnCaps`), `engine/work_items.py` (`project`).

## Problem

- **One orchestrator does not scale to several projects at once.** The user runs several projects in parallel (a feature project with its own base branch, a stream of unrelated bug fixes, small chores). Today there is one orchestrator session (`__orchestrator__`, in the repo root). Its context mixes every project; it compacts often; a question about project X is answered by an agent that has just read about project Y.
- **The user ends up talking to workers.** A worker's brief goes to the single orchestrator first, and from there to the user. With 10-20 workers across projects, the orchestrator's 10-minute window and daily caps run out and the user reads briefs from workers whose project context they must rebuild themselves.
- **Projects already exist, half-way.** Work items carry `project {id, title, policy}` and `depends_on` (I6), In flight groups by project, and an agent may spawn workers whose finished work is held for it (`spawned_by: agent:<id>`, holder `agent:<id>`). But a "project agent" is an ordinary agent: no mandate of its own, no ownership of worktrees, no place in the routing of briefs, nothing in the sidebar that says which worktrees are its, and nothing that survives a restart except its conversation.
- **The sidebar is flat.** Orchestrator row, then every worktree. With 6 projects and 20 worktrees, which worktree belongs to which project is in the user's head.

## Today's workaround

- A project skill runs in an ordinary agent session started "for project X", reads a dependency DAG, creates worktrees and spawns workers through MCP; the user remembers which session is the project's and talks to it directly.
- Bugs and chores are passed to the main orchestrator one by one (Pass to orchestrator, 2 h).
- Model choice per worker is the CLI default; the user sometimes restarts a worker by hand with a cheaper model.

## Goals

1. **Three levels at most**, counting the main: **main** → **project** → **part-of-project** ("part"). Workers are leaves under any of them.
2. **Only an orchestrator creates an orchestrator, one level down**: main → project; project → part; a part creates none (only worktrees and workers). The user can create any of them from the app.
3. **Limits**, all configurable in `.lazyagent.toml`: up to **6** projects; **2** parts per project by default; per-project shares of the spawn caps.
4. **Real and pseudo projects** in one model: a real project has a tracker epic, a brief and a base branch (some changes, e.g. database migrations, still go to the default branch); a pseudo project ("bugs", "misc") has none and its PRs target the default branch.
5. **Ownership and moving**: every worktree and agent has one owner orchestrator. The user can move any item or re-parent an orchestrator; an orchestrator moves only items it owns down its own subtree.
6. **Routing and escalation**: a worker's brief or question goes to its owner orchestrator first; what it cannot resolve goes up one level at a time, then to the user. Mandates narrow, never widen, going down.
7. **Model choice per spawn**, capped at the model in use at that moment (the ceiling). Claude first; Codex and Gemini follow.
8. **Lifetime**: a project orchestrator lives for days and survives engine restarts and reboots (restore), tied to its epic when there is one.
9. **The user talks to orchestrators**, not workers, except when they choose to.
10. **Desktop first**: the sidebar shows the hierarchy (a card per orchestrator), and Home groups and routes by orchestrator.

## Non-goals

- A fourth level, or orchestrators created by workers.
- Orchestrators that edit the repo, at any level, even for a one-line doc or config change (decided by the owner; see "Orchestrators never edit the repo"). They plan, spawn, answer, verify and hold; workers make every code change in a worktree.
- An Edit/Write deny on the repo for orchestrator sessions. The owner chose not to add one: the rule rests on the prompt and the mandate.
- Merging alone. `NEVER_ALONE` (merge to the default branch, publish, force-push shared, delete unpushed work, close/reopen a PR) stays the user's at every level.
- Cross-repo projects (one engine per repo, as today).
- The TUI in the first phases (see "UI").
- A visible cost dashboard (0006 covers cost; this proposal only records the model per agent).

## Concepts

### Levels and identity

| Level | Name | Created by | Creates | Lives | Runs in (A) |
|---|---|---|---|---|---|
| 0 | **Main** | the user (as today) | projects | always while lazyagent runs | repo root (as today) |
| 1 | **Project** | the user or main | parts, worktrees, workers | days to weeks; ends when its epic closes or the user retires it | its project folder |
| 2 | **Part** | the user or its project | worktrees, workers | hours to days | its part folder (A) / inside the project session (B) |
| — | Worker | any orchestrator, or the user | nothing (may spawn helpers as today, held for it) | one task | its worktree |

An orchestrator is a record `orch:<id>`: `{id, level, parent, title, kind: project | pseudo, epic?, base_branch?, folder, mandate, limits, model?, created_by, created_at, state: active | paused | retired}`. The main is `orch:main` and is the root. Ids are short slugs (`billing`, `bugs`, `billing.api`).

### Ownership

- Every **work item** (`repo:branch`, and `ext:<url>` records) has one **owner** orchestrator. Default: the creator's (the orchestrator whose token created the worktree or spawned its first agent), else main. A feeder record with `project.id` equal to a project orchestrator's id is owned by it.
- Every **agent** is owned through its worktree; `spawned_by` keeps who spawned it (unchanged), so a worker's finished work is held for its spawner as today.
- The **subtree** of an orchestrator is itself, its descendants, and every item any of them owns. All scope checks below are "is X in the caller's subtree".
- Ownership is stored (it is not derivable) and survives restarts.
- An owner follows its worktree when the branch changes (see "Owner follows its worktree as built").

### Real vs pseudo projects

| | Real project | Pseudo project |
|---|---|---|
| Examples | "billing rework" (tracker epic) | "bugs", "misc", "docs" |
| Epic / brief | `epic` (tracker URL or key); `BRIEF.md` in the folder | none |
| Base branch | `base_branch`, named after the epic, created from the default branch | none: PRs target the default branch |
| Integration worktree | yes: a worktree on `base_branch`, owned by the project (sync with default, base merges, final PR to default) | none |
| Exceptions | `policy.to_default`: kinds of change that go to the default branch anyway (e.g. "database migrations"); the orchestrator picks the base per task | n/a |
| Ends | when the base branch is merged to the default branch and the epic is closed (proposed to the user, never alone) | when the user retires it |

The engine stores `base_branch` and uses it only for defaults (a worktree created by the project bases on it unless told otherwise) and for one warning (an item moved between projects whose PR targets the other base). Which change goes where is in the project's mandate file, read by its orchestrator.

### Project folder (both architectures)

Every project and part has a **folder**: the file system as its context, read by progressive disclosure.

```
<projects_dir>/<repo>/<project-id>/
  MANDATE.md     what this orchestrator may decide, what it escalates, its limits (rendered from config + user edits)
  BRIEF.md       real projects: the project brief (goal, scope, acceptance)
  PLAN.md        the task DAG: tasks, dependencies, owner part, base branch, state
  NOTES.md       decisions and doubts (session notes, kept across restarts)
  CLAUDE.md      → AGENTS.md (one file, the CLI-specific name is a symlink)
  AGENTS.md      how to orchestrate this project: conventions, where things go
  parts/<part-id>/ the same files for each part (MANDATE, PLAN, NOTES)
```

- Default `projects_dir`: the engine's state dir (`$XDG_STATE_HOME/lazyagent/projects/`), so private briefs never land in the repo. `[hierarchy] projects_dir` can point to a private notes repo the user versions.
- The orchestrator's session runs with the folder as its working directory and the repo as an extra directory (Claude Code `--add-dir`), so the nearest `AGENTS.md`/`CLAUDE.md` is the project's and the repo's own files are still found. `--add-dir` gives the session access to the repo; it does **not** make the repo read-only. The rule that orchestrators do not edit it rests on the prompt and the mandate (next sections).
- The engine writes only `MANDATE.md` (rendered, with a "do not edit: from config" header above a user section) and reads `PLAN.md` only if a later phase decides to (it does not parse it in this proposal).

### Mandate per level

The table stays code (`AWAY_ACTIONS`, `PRESENT_ACTIONS`, `NEVER_ALONE`); each level gets a **scope** and a **subset**:

| Action | Main | Project | Part |
|---|---|---|---|
| answer quick / reversible / partly (briefs of its subtree) | ✓ (as today) | ✓ | quick only by default |
| relay, restore owner, CI re-run, rebase via owner, attest CI | ✓ | ✓ | ✓ |
| spawn worker, create worktree | ✓ | ✓ (its share of the caps) | ✓ (its project's share) |
| next project task (`continue_while_review`) | ✓ | ✓ | ✓ (its part's tasks) |
| create orchestrator one level down | projects | parts | — |
| move items | anywhere | within its subtree | within its subtree (between its own worktrees: rarely useful) |
| retire orchestrator | projects (propose) | its parts | — |
| merge a task PR into its **own** project base branch | — | **propose** (config may allow) | **propose** |
| edit files in the repo (any worktree, any branch, docs and config included) | never | never | never |
| write its own folder files (`PLAN.md`, `NOTES.md`, the user section of `MANDATE.md`) | ✓ | ✓ | ✓ |
| `NEVER_ALONE` | never | never | never |

- A child's allow-list is always a subset of its parent's (`[hierarchy.mandate.project] away_allow`, `[hierarchy.mandate.part] away_allow` only shorten). The engine checks the caller's level and scope on every method it owns (answers, spawns, worktree create/remove, holds, moves).
- Presence (present / away) is the user's and applies at every level, as today.
- A pass (Pass to orchestrator ⇧O) can target any orchestrator: the menu lists the item's owner chain.

### Orchestrators never edit the repo (decided by the owner, 2026-12-07)

- **No orchestrator at any level (main, project, part) edits the repo.** Every code change, including docs and config, is made by a worker in a worktree. Orchestrators write only their own folder files (`PLAN.md`, `NOTES.md`, the user section of `MANDATE.md`) and act within their mandate: answers, holds, worktrees, spawns, moves.
- **What enforces it.** The prompt per level and `MANDATE.md` state it; the engine's own methods never edit files for an orchestrator. `--add-dir` gives the session access to the repo but does not make it read-only, and the owner chose **not** to add an Edit/Write deny on the repo: the rule rests on the prompt and the mandate, like the rule against calling `gh` to merge directly (see Risks).
- **Rejected: a "trivial edits" exception** (an orchestrator may fix a typo in a doc or a config value itself). It breaks the separation exactly in the cases that only seemed trivial: a "small" config change that needs a test, a doc edit on the wrong branch, an uncommitted change in a worktree a worker is using.
- **What keeps small changes cheap** (both adopted): a **long-lived project worker** for small tasks (next section), and **mechanical fixes to the engine's auto-delegation** (see "Mechanical fixes: auto-delegation, not an orchestrator"), never to a worker the orchestrator spawns for the purpose.

### Small changes: the long-lived project worker (decided by the owner)

Each project orchestrator may keep **one long-lived worker** for small changes, so it does not spawn a fresh worker for each one.

| | Real project | Pseudo project |
|---|---|---|
| Worktree | the **integration worktree** (`<repo>-<project-id>` on `base_branch`) | a **dedicated worktree** (`<repo>-<project-id>-worker`) created with the project |
| A small change lands | per the project's `small_changes` mode (decided by the owner): `commit` = a commit on the base branch, reviewed in the project's final PR; `pr` = a short branch off base and a PR into base (see below) | on a short branch cut from the default branch in that worktree, one at a time, with its own PR (unchanged) |
| Also does | base syncs and base merges (auto-delegation sends the mechanical ones to it, as the integration worktree's owner agent) | — |

- **How it gets work**: the project orchestrator sends it a small task with `SendMessage` (or `send_agent_input` for providers without it). Its finished turn is held for the orchestrator, as any spawned worker's is today (`spawned_by`, holder `orch:<id>`).
- **Caps**: it counts as **one running agent** in the project's share (`[hierarchy.shares] max_concurrent_agents`) and one spawn when it starts, not one per task. The orchestrator may stop it when it has been idle for a long time; the next small task restores it.
- **Notes**: it keeps its session notes like any worker, with one line per task (what, commit or PR, state), so a restored worker and its orchestrator both see what it did; the orchestrator mirrors task state in `PLAN.md`.
- **Restore**: it is a manifest entry like any agent, with its worktree, `orch_id` and `model`; restore brings it back with its conversation, next to its orchestrator.
- **Sidebar**: it sits on the project's integration row (real) or first in the project group (pseudo), marked `worker`; it is not a separate group and is never an orchestrator.

#### Commit or PR: the owner's mode per project (decided by the owner, 2026-12-07)

In a real project the long-lived worker stays on the project base branch, in the integration worktree. Whether a small change is a direct commit to base or goes through a PR is **the owner's choice, per project, and it can change over time**: some projects, or some periods of a project, accept direct commits; others need a PR for every change.

- **The mode** lives in the project's `MANDATE.md`, in the owner's section: `small_changes: commit | pr`. The owner sets it in the create dialog and switches it at any time, from the project's dialog or by editing that section. The engine renders the dialog's value into MANDATE.md; the file is the truth the orchestrator reads.
- **Per-task override**: the owner, or the orchestrator relaying the owner's instruction for that task ("this one as a PR"), can override the mode for a single task. The orchestrator writes the override and who asked for it in the task's line in `PLAN.md`.
- **Never the orchestrator's call**: the orchestrator never switches the mode or overrides it on its own. If it thinks a change deserves a PR in `commit` mode, it asks the owner (a brief), and it may hold the task meanwhile.
- **`pr` mode, without clashing with base merges**: the integration worktree has one worker, and that worker does one thing at a time, so base merges and small changes are serialized by construction:
  1. From an up-to-date base, the worker cuts a short branch (`<base>--<slug>`), commits and pushes it, opens a PR into the base branch, and checks base out again before it takes anything else (a base merge, an auto-delegated fix, the next small task).
  2. Review fixes: the worker checks the short branch out again, pushes the fix, and goes back to base.
  3. Merging the PR into base follows the mandate (the project orchestrator proposes, the owner approves: decided); after the merge the worker pulls base and deletes the short branch.
  4. A small change that must not wait on review is a reason for the owner to override to `commit`, never for the worker to decide.
- **Home item lifecycle (kept light)**: work items are keyed by branch. While the worker is on the short branch, that branch is the integration worktree's row; once it returns to base, the row is base again and the short branch's PR is followed as a PR without a worktree (as review requests no worktree holds are today), until it merges or closes. H2 must check that such a PR row keeps its CI, review and the project's ownership; if not, the fallback is one short-lived worktree per open small PR, removed on merge.
- **Pseudo projects**: unchanged (a short branch off the default branch, one at a time, with its own PR).
- **When the orchestrator still spawns a separate worker**: tasks that can run in parallel with the project worker's, large tasks (more than a short session's work, or anything that needs a plan), and anything that is not a small change but needs its own branch or PR in a real project (a task PR into the base branch, a change that goes to the default branch under `policy.to_default`, e.g. a database migration).
- **Model**: the orchestrator picks it per start (`spawn_agent` + `model`, within the ceiling); a cheaper tier suits most small changes, and the orchestrator can restart it on a higher tier for a harder one.
- **Parts** do not get their own; they send small changes to their project's worker through the project orchestrator, or spawn a worker when the change is theirs alone.

### Routing and escalation

```
worker brief / question
   → owner orchestrator (part or project)     window: escalate_after_min[level]
   → its parent (project, then main)          one hop at a time; each hop adds a one-line note
   → the user (Home, tagged with the path "billing › api › a3")
```

- **First responder = owner.** `route()` sends a new brief to the nearest **alive** orchestrator on the owner chain (owner, else its parent, …), not to main. A dead or paused one is skipped (and the timeline says so).
- **Escalate one hop.** `decision_escalate` hands the brief to the holder's parent with a note and an optional suggestion; main's escalation goes to the user as today. Each hop's window is per level (`escalate_after_min = {part = 5, project = 10, main = 10}`), so the worst case is bounded (25 min) and shown on the row ("billing · looking · 3 min left, then main").
- **Skip rules** (straight to the user, tagged with the owner path): `reversible: no` (as today), tool-permission approvals (never routed, as today), and anything whose item the user keeps (`kept for you`).
- **Optional: skip main for project content.** Main has no project context; a project's escalation can go to the user directly with `[hierarchy] escalate_via_main = false`. Default **true** (the owner's chain; decided by the owner, with this switch to skip main).
- **Caps per level**: `max_decisions_per_item_day` and `max_decisions_day` apply per orchestrator; past one, that orchestrator escalates at once.
- **Upward questions from an orchestrator** (a project orchestrator asks something itself) follow the same chain from its parent. The user can always talk to any orchestrator's terminal.
- **Holds** generalize: holder `orch:<id>` (and `agent:<id>` as today). Fallback when the holder is gone: its parent orchestrator with the same `until`, up to main, then the user (today: agent → orchestrator → user).

### Moving

| Who | May move | Where |
|---|---|---|
| User | any item, any orchestrator except main | anywhere valid (an item to any orchestrator; a part to another project; a project never under another project) |
| Main | items and orchestrators | anywhere in the tree |
| Project | items it (or its parts) owns | to itself or one of its parts |
| Part | items it owns | to itself only (no-op): parts cannot move |

Effects of a move (one engine method, atomic, logged on both timelines and both NOTES.md):

1. `owner` changes; routed open briefs of the item re-route to the new owner (the old holder's open decision is released with "moved to <new>").
2. Holds by the old owner chain end with "moved"; `spawned_by` is kept (history), and the worker's next finished turn is held for the new owner.
3. A **base mismatch** (the item's PR targets the default branch and the new project has a base branch, or the reverse) is never fixed automatically: the move dialog says so and offers "tell the worker to retarget", a brief to the worker's owner.
4. Re-parenting a part moves its whole subtree; its folder moves under the new project's folder.
5. Limits are checked first (a project at its part limit refuses a new part; a move that would put a project over its spawn share is allowed, the share applies to new spawns only).

### Model choice

- `spawn_agent` (and `orchestrator_create`) gain `model`: an alias in the provider's ordered tier list, lowest first (`[agents.models] claude = ["haiku", "sonnet", "opus"]`; the config owns the order, so a newer alias is added there, not in code), or `"default"`.
- **Ceiling**: the default model in use at that moment. `[agents] model_ceiling = "default"` means the CLI's own default (for Claude Code: `--model` in `[agents]` args, else `ANTHROPIC_MODEL`, else the user's settings `model`); an explicit alias pins it. A spawn above the ceiling is clamped down (never refused), and the result says so. The engine never picks a model: orchestrators do, the engine only checks.
- The orchestrator prompt gets a short rubric: mechanical work (rename, lint fixes, a small migration, CI log triage) → the lowest tier; normal tasks → the middle; design-heavy or cross-cutting → the ceiling. Orchestrators themselves default to the ceiling.
- The manifest and `status_list` record each agent's model, so restore relaunches it with the same one and Home can show it.
- **Claude Code**: `claude --model <alias>`; subagent files carry `model:` too (relevant to architecture B).
- **Codex** (what it needs): `codex -m <model>` (also `-c model_reasoning_effort=…`) per invocation and a tier list in config; it now documents hooks with a `Stop` event, so the engine's status signal could match Claude's (today lazyagent reads Codex from the screen and its notify hook). Codex also has its own subagents (`.codex/agents/*.toml`, `model` per subagent), so a B-style part would be possible there too.
- **Gemini**: `gemini -m <model>`; hooks (`AfterAgent`) exist; its subagents cannot call other subagents, and its docs say the CLI was replaced by a successor CLI in 2026 (see Prior art): support it last, behind the same thin provider adapter.

### Limits

```toml
[hierarchy]
enabled = false              # off: today's single orchestrator, byte-identical
max_projects = 6
max_parts_per_project = 2
projects_dir = ""            # default: the engine's state dir
escalate_via_main = true
escalate_after_min = { part = 5, project = 10, main = 10 }
part_mode = "session"        # "session" (A) | "subagent" (B); see the architecture decision
project_worker = true        # one long-lived worker per project for small changes (counts as one running agent in the share)
# per project, in MANDATE.md (owner's section): small_changes = commit | pr   (the owner's choice; the orchestrator never changes it)

[hierarchy.shares]           # per project, out of [orchestrator] caps
max_concurrent_agents = 6    # global max_concurrent_agents (8) still binds; was 4 (see the H2 checks)
max_spawns_per_day = 15

[agents]
model_ceiling = "default"
[agents.models]
claude = ["haiku", "sonnet", "opus"]
```

The global caps (`max_concurrent_agents`, `max_spawns_per_day`) stay absolute; shares stop one project starving the others. Parts draw from their project's share.

### Lifetime and restore

- The hierarchy (orchestrator records, ownership, moves) is persisted in `state_dir/hierarchy/<repo-digest>.json`, written at once on every change (like `claims/`), and loaded at engine start: ownership survives restarts. Holds and passes still end on restart (as today, with their notes).
- Each orchestrator session is a manifest entry with its `orch_id`; restore brings it back with its conversation and its notes, in its folder. A project orchestrator that is not running keeps its items: they route to the nearest alive ancestor until it is restored, and its sidebar card shows "not running · Restore".
- A real project's **integration worktree** is `<repo>-<project-id>` on `base_branch`, owned by the project and created with it. It is where the long-lived project worker makes small changes and where base merges and the final PR to the default branch happen (always by a worker). The orchestrator does not run in it (it runs in its folder) and never edits it. Pseudo projects have no integration worktree; their project worker has a dedicated worktree.
- Retire: the user (or main, proposed) retires a project; its open items move to main (or to another project, chosen in the dialog); its folder is kept, its session stopped with notes kept.

## How to divide the orchestrators

The sections above assume one **division axis**: by project. That is a choice, separate from the architecture (A sessions / B folder + subagents / hybrid, below): any axis can run on either architecture. This section weighs the alternatives side by side. Prior art for each is in the table at the end of the section ("Prior art (division axes)").

What every option is judged on (the owner's goals):

- **G1 talk to few agents**, mainly orchestrators;
- **G2 ≤ 3 levels**, an orchestrator creates one level down only;
- **G3 limits** (projects, parts, spawn shares) that the engine can count;
- **G4 moving** items and orchestrators, with clear ownership;
- **G5 model choice** per spawned agent under a ceiling;
- **G6 real and pseudo projects** (epic + base branch; "bugs"/"misc" straight to the default branch);
- plus the cost/complexity in lazyagent (what the engine must learn).

### D1. By project (the design above)

Main → project → part. A project is a stream of work with one goal (an epic, or a standing stream like "bugs").

```
◆ main
  ■ billing (epic)        ▪ billing.api  ▪ billing.ui
  ■ bugs  (pseudo)
  ■ misc  (pseudo)
```

- **Routing**: owner chain (part → project → main → user).
- **Fit**: G1 ✓ (one orchestrator per thing the user thinks about), G2 ✓, G3 ✓, G4 ✓ (ownership is the project), G5 ✓, G6 ✓ (native).
- **Pros**: matches how the user already thinks and plans (epics, a bugs stream); project context (brief, plan, decisions) lives in one place; ownership is stable; lazyagent already has `project` on work items.
- **Cons**: every project orchestrator repeats the same mechanical work (re-run CI, resolve a base conflict, verify a finished branch) in its own way; a bug found inside a project has two plausible homes.
- **Cost**: as above (L).

### D2. By role / function, across all projects

Main → role orchestrators: **planner/research**, **build** (spawns and steers workers), **review/QA** (verifies finished work), **CI/merge** (red CI, conflicts, base sync, merge readiness), **triage** (incoming bugs, tracker cards). An item passes from role to role as it advances.

```
◆ main
  ◇ planner    3 drafts
  ◇ build      7 items  ●5
  ◇ review     2 waiting
  ◇ ci-merge   1 red · 2 conflicts
  ◇ triage     4 new
```

Variant **D2b, by inbox type** (one orchestrator per Home item kind: briefs, CI, reviews, approvals) is the same idea keyed by the engine's item kinds instead of by roles; it inherits D2's verdict.

- **Routing**: by the item's kind (a red CI to ci-merge, a brief to whoever holds the item at that stage); escalation to main, then the user.
- **Fit**: G1 ~ (few orchestrators, but a question "how is billing going?" has no single answer: the user asks several); G2 ✓ (2 levels); G3 ~ (limits per role, not per project: one project can starve the rest); G4 ✗ (ownership changes on every stage; "moving" loses meaning); G5 ✓✓ (the best fit: ci-merge and triage on the lowest tier, planner on the ceiling); G6 ✗ (a real project's brief, base branch and plan have no home; every role must read every project).
- **Pros**: one consistent way to do each job; small, sharp prompts per role; cheap models where the work is mechanical; easy to measure per role.
- **Cons**: no orchestrator knows a project end to end; context per role grows with the number of projects; hand-offs between roles are where multi-agent systems lose information; the user still talks to many agents about one project.
- **Cost in lazyagent**: M. Routing by item kind already exists (auto-delegation by kind, `[inbox] auto_delegate`); ownership per item would be replaced by a stage.

### D3. Mix: projects + cross-cutting service orchestrators (weighed, then dropped)

D1 for ownership plus up to two **service orchestrators** at level 1 that own nothing and take mechanical jobs on any item (`ci-keeper` for red CI, conflicts and base sync; `verifier` for finished work), returning what they cannot fix to the owner orchestrator. Rev 2 recommended it and the owner first accepted it.

**Owner change (rev 5): no service orchestrators for now.** Everything `ci-keeper` would do is deterministic engine logic that auto-delegation already does or can do; a standing LLM session would add only a context, a sidebar row and one more hand-off hop. Verifying finished branches stays with the project orchestrator, which holds its workers' finished turns already. D3 therefore collapses to **D1 plus a smarter auto-delegation** (see "Mechanical fixes: auto-delegation, not an orchestrator"); services stay a future extension behind the bar in "Do service orchestrators make sense?".

- **What survives from D3**: the routing idea (mechanical items by kind first, then the owner) and "return to the owner orchestrator, not the user", both now inside auto-delegation. **Variant D3b** (roles inside one big project: a planner part, a verifier part) stays possible as a per-project choice of parts.
- **Cost in lazyagent**: D1 + S (auto-delegation changes only; no new record kind).

### D4. By lifecycle stage (a pipeline)

Plan → build → review → ship, one orchestrator per stage; an item moves forward through them (the waterfall of role-playing software agents).

```
◆ main
  ▷ plan   2  ▷ build  6  ▷ review  3  ▷ ship  1
```

- **Routing**: the stage that holds the item; escalation to main.
- **Fit**: G1 ~, G2 ✓, G3 ~ (per stage), G4 ✗ (items move on their own by stage; owner-driven moves conflict with it), G5 ✓, G6 ✗ (a project's base branch and brief belong to no stage).
- **Pros**: throughput view (where work piles up); clear done criteria per stage.
- **Cons**: every stage boundary is a hand-off that drops context; rework loops (review → build) bounce between orchestrators; it is D2 with a fixed order, and lazyagent's Home already shows the stage as the item's state, without an agent per stage.
- **Cost**: M, for little gain over what Home shows.

### D5. By codebase area

Frontend / backend / infra / data (CODEOWNERS-like): an item goes to the orchestrator of the paths it touches.

```
◆ main
  ▣ backend  5   ▣ frontend 3   ▣ infra 1   ▣ data (migrations) 1
```

- **Routing**: by changed paths (known only after work starts) or a declared area; a change across areas needs a rule (first area, or main).
- **Fit**: G1 ✗ at the top (a project spans areas: the user talks to several about one feature), G2 ✓, G3 ✓, G4 ~ (ownership drifts as the diff grows), G5 ~, G6 ✗ at the top.
- **Pros**: deep area context; one owner per file region (the best guard against siblings overwriting each other); maps "migrations go to the default branch" onto a data area naturally.
- **Cons at the top level**: wrong unit for the user's goals. **As the split inside a project** (parts by area: `billing.api`, `billing.ui`) it is the natural part division, and the doc's examples already use it.
- **Cost**: as a part split, none beyond D1; at the top, M (path-based routing).

### D6. Flat pool with a dispatcher

One dispatcher (main) and a pool of generalist workers (or worker-orchestrators) that claim the next unblocked task from a shared, file-backed task list. Two levels.

```
◆ main (dispatcher)   tasks: 12 open · 4 claimed
  ● a1 ● a2 ● a3 ● a4   (idle: 2)
```

- **Routing**: everything to the dispatcher; workers self-claim.
- **Fit**: G1 ✓✓ (one agent), G2 ✓ (2 levels), G3 ✓ (pool size), G4 ~ (nothing to move but tasks), G5 ✓, G6 ✗ (no durable project memory except files).
- **Pros**: simplest; load balances; lazyagent is close to it today (one orchestrator + `depends_on` + `continue_while_review`).
- **Cons**: it is today's single orchestrator; the problem this proposal starts from (one context for every project) is unsolved.
- **Cost**: S, but it does not meet the goal.

### D7. Market / auction (contract net)

Tasks are announced; orchestrators or workers bid (by load, skill, cost); the manager awards.

- **Fit**: G1 ✗ (who to talk to is decided per task), G3 ~, G4 ✗, G6 ✗.
- **Pros**: good in open systems with many independent agents and real costs to trade.
- **Cons**: LLM bids are self-reports, not measurements; nondeterministic assignment the user cannot predict; against lazyagent's rule that state is derived by code, not by a model. Nothing here has heterogeneous resources worth an auction beyond the spawn caps the engine already counts.
- **Cost**: L, for no gain. Rejected.

### D8. Dynamic teams per task

An orchestrator and its team are formed for one goal and dissolved when it is done (recruitment and re-forming as the task evolves).

- **Fit**: a lifetime policy more than an axis. D1's real projects are already dynamic teams at epic scale (created with the epic, retired when its base merges); pseudo projects are the standing ones. For **parts**, dynamic is the right default: create a part for a sub-goal, retire it when its tasks merge.
- **Cost**: none beyond D1 (`orchestrator_retire`, auto-propose retirement when a part's items are all merged).

### Comparison

| | G1 few to talk to | G2 ≤3 levels | G3 limits | G4 moving | G5 model choice | G6 real + pseudo | Engine cost | Verdict |
|---|---|---|---|---|---|---|---|---|
| D1 project | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | L | base of the decision |
| D2 role / D2b inbox type | ~ | ✓ | ~ | ✗ | ✓✓ | ✗ | M | no, as the main axis |
| D1 + smarter auto-delegation (D3 collapsed) | ✓ | ✓ | ✓ | ✓ | ✓✓ | ✓ | L + S | **decided** |
| D3 projects + service orchestrators | ✓ | ✓ | ✓ | ✓ | ✓✓ | ✓ | L + S/M | dropped (rev 5): no service clears the bar |
| D4 lifecycle | ~ | ✓ | ~ | ✗ | ✓ | ✗ | M | no |
| D5 codebase area | ✗ top / ✓ parts | ✓ | ✓ | ~ | ~ | ✗ top | M / none | as the part split |
| D6 pool + dispatcher | ✓✓ | ✓ | ✓ | ~ | ✓ | ✗ | S | today; does not solve the problem |
| D7 market | ✗ | ✓ | ~ | ✗ | ~ | ✗ | L | rejected |
| D8 dynamic teams | — | ✓ | ✓ | ✓ | ✓ | ✓ | none | as the lifetime of parts |

### Division axis (decided by the owner)

**D1 + a smarter auto-delegation: divide by project; split projects into parts by area or sub-goal; parts are dynamic; no service orchestrators.**

- Level 1 holds **project** orchestrators only (real and pseudo, ≤ 6).
- Mechanical fixes (red CI, conflicts, base sync) go to the engine's **auto-delegation**, upgraded so that it serves the hierarchy (next section). What it cannot fix goes to the item's owner orchestrator, not to the user.
- Each project keeps one long-lived worker for small changes; no orchestrator edits the repo.
- Parts are created per sub-goal or area and retired when their items merge (D5 + D8 inside D1).
- The architecture axis is unchanged: A for main and projects; the project folder for all; parts as sessions with an opt-in subagent mode.

### Mechanical fixes: auto-delegation, not an orchestrator (decided by the owner)

Auto-delegation (`engine/autodelegate.py`, `[inbox] auto_delegate`) already sends a fixed brief to a branch's owner agent for `conflict_with_base`, `agent_dead` and `ci_red`, with a skip list, at most two attempts per condition, a daily cap, and a final engine brief when it gives up. With no model deciding. The upgrade:

| Change | Today | With the hierarchy |
|---|---|---|
| Skip what is not the agent's to touch (usage finding U1) | acts on any stalled item of a listed kind | also skips parked items, approved PRs and non-draft PRs the owner approved |
| A refused spawn is not a failure (U2) | a spawn refused by the caps can use up an attempt | not counted; retried when the cap frees |
| Who gets what it cannot fix | the user (an engine brief in To sit down with) | the item's **owner orchestrator** (a claim with the attempts and the agent's last lines); the user only through that orchestrator's escalation |
| Spawns | global caps | the owner project's share and its mandate (model tier, base branch) |
| Base sync of an integration branch | not a kind | a new kind; its owner agent is the project worker |

### Do service orchestrators make sense? (rev 5 verdict: not now)

A service orchestrator earns a standing session only if it clears **all three**:

1. it needs **LLM judgement**, not rules;
2. it needs **state or coordination across projects** that no single project orchestrator sees;
3. it does something **main should not** (main would be too loaded or too slow).

| Candidate | 1 judgement | 2 cross-project | 3 not main | Who does it equally well | Verdict |
|---|---|---|---|---|---|
| Mechanical fixes (`ci-keeper`) | ✗ fixed briefs | ✗ per item | — | engine auto-delegation (above) | no |
| Verifying finished work (`verifier`) | ✓ | ✗ per project | — | the project orchestrator (it holds the finished turns) | no |
| Shared-resource coordinator (serialize eval suites on a shared DB, a dev stack) | ✗ a queue with priorities | ✓ | — | an **engine slot queue**: named resources in config, `slot_request`/`slot_release`, FIFO with owner priority, TTL, shown on the row | no: a lock, not an agent |
| Merge / integration coordinator (order merges to the default branch, retarget stacked PRs, a merge train) | partly: the order when projects conflict | ✓ | ✗ rare events | retargeting on merge is a rule (engine); merging to the default branch is `NEVER_ALONE` (the owner); main proposes an order when two projects' PRs collide | no |
| Intake / triage (route new tracker cards or bugs to a project) | ✓ | ✓ | ✗ a few cards a day | main, which sees every project's brief; plain bugs go to the `bugs` pseudo project | no, while volume is low |
| Cross-project conflict watch (two projects touch the same files) | ✗ detection is a diff overlap | ✓ | — | an engine fact on both rows, routed to both owners; main decides who yields | no |
| Cost / usage budgeting across projects | ✗ | ✓ | — | caps and shares (engine) | no |

**None clears the bar today**, so the hierarchy is D1 and service orchestrators stay a future extension: the record kind `service` is not built. The first candidate to revisit is **intake/triage**, if card volume ever makes main slow; it would come back as an optional, off-by-default service with its own row.

### Prior art (division axes)

Survey 2, 2026-12-07; *unverified* = seen only in search results, not on a fetched page.

| Axis | Source | What it shows |
|---|---|---|
| Role | MetaGPT ([arXiv 2308.00352](https://arxiv.org/html/2308.00352)) | PM, architect, project manager, engineer, QA with written procedures and a publish-subscribe message pool; adding roles to an engineer-only setup cut human revisions 10 → 2.5 at ~1.5× cost |
| Role | ChatDev ([arXiv 2307.07924](https://arxiv.org/html/2307.07924)) | CEO/CTO/programmer/reviewer/tester in a chat chain; removing roles from prompts was the largest ablation drop |
| Role (counter) | Persona prompts study ([arXiv 2311.10054v2](https://arxiv.org/abs/2311.10054v2)) | Personas in system prompts do not improve performance over no persona (v2 reverses v1): a role is worth it when it owns a different gate and inputs, not a different prompt |
| Lifecycle | ChatDev ablation | Stopping after coding: quality 0.25; after review 0.37; full chain 0.40: separate review/test stages add value |
| Lifecycle | Claude Code [code review](https://code.claude.com/docs/en/code-review) | Review as a separate read-only stage with a verify step that drops false positives |
| Area | GitHub [CODEOWNERS](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/about-code-owners) | Path patterns → owners, last match wins |
| Area | Claude Code [agent teams](https://code.claude.com/docs/en/agent-teams) | Frontend/backend/tests each owned by a teammate; "Two teammates editing the same file leads to overwrites" |
| Pool | Claude Code agent teams | Shared task list, self-claim with file locks; 3-5 teammates; status can lag; lead may stop early |
| Pool | OpenAI [Swarm](https://github.com/openai/swarm) → Agents SDK [handoffs](https://openai.github.io/openai-agents-python/handoffs/) | A triage agent hands off through `transfer_to_<agent>` tools |
| Pool | Blackboard with volunteering agents ([arXiv 2510.01285](https://arxiv.org/abs/2510.01285v2)) | *Unverified*: 13-57 % relative improvement over master-slave |
| Market | Contract Net Protocol (IEEE Trans. Computers, 1980; [summary](https://en.wikipedia.org/wiki/Contract_Net_Protocol)) | Broadcast calls, no bids when all busy, over-bidding with no penalty; no convincing LLM coding results found (LLM auction papers *unverified*) |
| Dynamic | AgentVerse ([arXiv 2308.10848](https://arxiv.org/html/2308.10848)) | Recruit → decide → execute → evaluate, team re-formed; HumanEval 87.2 → 89.0 with GPT-4; with a weaker model the group did worse than one agent (correct agents swayed by wrong feedback) |
| Dynamic | DyLAN ([arXiv 2310.02170](https://arxiv.org/html/2310.02170)) | Agent importance scores prune the team (12 → 8 agents: pass@1 76.2 → 82.9, fewer calls) |
| Dynamic | AutoAgents ([arXiv 2309.17288](https://arxiv.org/abs/2309.17288)) | Agents generated per task with an observer role |
| Org design | [Team Topologies](https://teamtopologies.com/key-concepts), [Conway's law](https://martinfowler.com/bliki/ConwaysLaw.html) | Stream-aligned teams own a stream end to end; platform teams serve them "as a service"; cognitive load is the limit. Projects are stream-aligned; the engine (auto-delegation, caps, shares) plays the platform, so no service orchestrator is needed |
| Single vs multi | Cognition [Don't build multi-agents](https://cognition.com/blog/dont-build-multi-agents), Anthropic [research system](https://www.anthropic.com/engineering/multi-agent-research-system) | Implicit decisions conflict between parallel builders; "most coding tasks involve fewer truly parallelizable tasks than research" |

Lessons that decide the axis: divide where state is owned (a project, a branch, a file set), not by persona; keep verification a separate gate (the role split with the best support; here the project orchestrator verifies its workers' finished turns); pull from a queue rather than auction; keep the standing structure shallow and stable and make only parts dynamic.

## Architecture A vs B

### A. Every orchestrator is a lazyagent session

Each project and part orchestrator is an agent of kind `orchestrator` with its own registry key (`__orchestrator__` generalizes to `__orch__:<id>`), its own token role (`orchestrator` + `orch_id`), its own row and its own terminal, running in its folder.

- **Engine**: generalizes the single first responder to a set keyed by orch id: routing, mandate, caps, holds and wakes take the orch id. The token says who calls; scope checks use the hierarchy.
- **Pros**: every boundary is enforced by the engine (scope, caps, limits, moves); each orchestrator is visible, addressable, restorable and movable; long waits (CI, review, a day) cost nothing (an idle session); the existing machinery (routing, holds, wakes through notices, timelines, revert) is reused with an id instead of a constant; works for any provider that can be an orchestrator today.
- **Cons**: up to 1 + 6 + 12 = 19 long-lived sessions (memory, restore time, prompt-cache warmups when woken); more engine change; more rows in the sidebar (mitigated by collapse).

### B. Lightweight: a project is a folder, parts are subagents

A project is a folder (as above); its orchestrator is a **regular agent** started there (role `agent`, as a "project agent" is today); parts are Claude Code subagents (`.claude/agents/<part>.md` in the project folder) or skills (`context: fork`) run inside the project agent's session.

- **Engine**: almost nothing new for level 1: an agent already spawns workers, holds their work (`agent:<id>`) and is woken; add ownership, the sidebar grouping and the routing to "the project agent" (an agent can already hold, not yet answer briefs). Level 2 is invisible to the engine.
- **Pros**: smallest change; follows the "file system as context, progressive disclosure, subagents for context isolation" advice; parts cost nothing when unused; the project folder is portable.
- **Cons**: parts are invisible and unaddressable in lazyagent (no row, no terminal, no move, no restore; their transcript is a side file under the parent's session); a subagent can run in the background and be resumed by its parent, but its life is the parent session's, so a part cannot sit idle for a day waiting on CI or a review and come back after a restart; the engine cannot enforce a part's scope or caps (spawns appear as the project agent's); the user cannot talk to a part; Claude-only; nesting depth and context returned by subagents are CLI limits outside lazyagent's control; an "agent" answering briefs means teaching the engine a second kind of first responder anyway.

### Decided: A for main and projects, B's folder and an opt-in subagent mode for parts

(This is the architecture axis. On the division axis see "How to divide the orchestrators": projects, with mechanical fixes in the engine's auto-delegation.)

- **Levels 0-1 as sessions (A)**: the user's stated needs (days-long life, restore, talk to it, move things, a visible group in the sidebar, engine-enforced limits) are exactly what a session gives and a subagent does not.
- **The project folder from B, in both**: MANDATE/BRIEF/PLAN/NOTES/AGENTS.md, the orchestrator's cwd. This is what keeps each orchestrator's context small and lets a restored one pick up from files, not from a long transcript.
- **Parts as sessions by default, subagent mode opt-in** (`part_mode`): a part that only plans and splits a piece of work for a while is a good subagent; a part that owns worktrees and waits on CI must be a session. Start with sessions (one model, one code path); add `subagent` once the project level has run for a while and if part sessions prove idle and wasteful.

## Engine, MCP and schema changes

### Option A (decided)

| Kind | Name | Shape / notes |
|---|---|---|
| store | `hierarchy` (new `engine/hierarchy.py`) | orchestrator records, `owner[key]`, moves log; persisted at once; `subtree(id)`, `chain(key)`, `can_move(by, what, to)`, limits |
| method / MCP | `orchestrator_create` | `{title, level: project \| part, parent?, kind: project \| pseudo, epic?, base_branch?, model?, mandate?}` → record; user any; orchestrator token: one level down, its own children only; checks `max_projects` / `max_parts_per_project`; creates the folder, renders MANDATE.md, creates the integration worktree for real projects, spawns the session |
| method / prompt | project worker | `orchestrator_create` starts the long-lived worker (`project_worker = true`): in the integration worktree (real) or a dedicated `<repo>-<id>-worker` worktree (pseudo); manifest marks it `role: project_worker` for the sidebar; counts in the project share |
| engine | auto-delegation upgrade | skip parked, approved and owner-approved non-draft PRs (U1); a cap-refused spawn is not an attempt (U2); give-up goes to the owner orchestrator as a claim; spawns use the owner project's share and mandate; new kind: base sync of an integration branch |
| method / MCP | `orchestrator_list` | the tree with per-node counts (worktrees, running agents, open briefs, ball) |
| method / MCP | `orchestrator_retire` | `{id, items_to?, dry_run?, note?}`; the user any but main, a project its own parts; main as a proposal |
| method / MCP | `hierarchy_move` | `{key \| orch_id, to}`; scope rules above; returns the effects (re-routed briefs, ended holds, base mismatch) |
| method / MCP | `spawn_agent` | + `model?`, + `owner?` (default: the caller's orch; must be in its subtree) |
| method / MCP | `create_worktree` | + `owner?`; base defaults to the owner project's `base_branch` |
| method / MCP | `decision_escalate` | goes to the holder's parent (user at main, or with `escalate_via_main = false`); `to: "user"` allowed only for skip rules |
| method / MCP | `decision_answer`, `orchestrator_hold/release`, `ci_attest` | scope check: the key must be in the caller's subtree |
| role | `_caller` | `orchestrator` role carries `orch_id`; `ORCHESTRATOR_KEY` becomes `orch:main`'s key; others `__orch__:<id>` |
| fact | `owner` | `{id, level, title, path: ["billing", "api"]}` on every row |
| fact | `routed` | + `holder_id`, `hops`, `escalates_at` |
| fact | `agent.model` | per agent |
| rule | `route` | first responder = nearest alive orchestrator on the owner chain |
| rule | queue | Home groups by `owner` (In flight already groups by `project`: same mechanism, new key) |
| event | `hierarchy.changed` | node created/retired/moved, item moved |
| config | `[hierarchy]`, `[hierarchy.shares]`, `[hierarchy.mandate.*]`, `[agents] model_ceiling`, `[agents.models]` | see Limits |
| persistence | `state_dir/hierarchy/<digest>.json`; manifest entries + `orch_id`, `model` | restore per orchestrator |
| prompt | orchestrator prompt per level | level, parent, scope, mandate subset, the folder files, the model rubric |

### Option B (not chosen; kept for reference)

| Kind | Name | Shape / notes |
|---|---|---|
| store | `hierarchy` (smaller) | projects only: `{id, title, kind, epic?, base_branch?, folder, agent}` + `owner[key]` |
| method / MCP | `project_create` | creates the folder (with `.claude/agents/` part templates) and spawns a regular agent there with a project instruction |
| routing | first responder may be an **agent** | the brief's owner chain is project agent → main → user; `decision_answer`/`decision_escalate` accept the project agent's token for keys it owns |
| moving | `hierarchy_move` | items between projects only; parts are not engine objects |
| model | `spawn_agent` + `model` | same as A; part subagents set `model:` in their file |
| UI | sidebar groups by project | parts appear only as the project agent's notes |

## UI

### Sidebar (desktop): cards (decided by the owner)

```
┌ Orchestrators ──────────────────── ⚑3 ✖1 ●4 ┐
│ ┌──────────────────────────────────────────┐ │
│ │ ◆ main                               ○   │ │
│ │ 4 projects · 9 worktrees                 │ │
│ └──────────────────────────────────────────┘ │
│ ┌▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀┐ │  ← top band: the project's colour
│ │ ■ billing  epic · base billing   ⚑1 ●1   │ │
│ │ [Talk] [Pass] [Move…] [New part]         │ │  ← actions on hover or focus
│ │ ⚒ billing   integration · worker w1   ●  │ │  ← long-lived project worker
│ │ billing-docs   a5 · asks              ⚑  │ │
│ │ ▪ billing.api  ✖1                        │ │  ← part, inside its project's card
│ │    api-invoices  #41 · a2             ✔  │ │
│ │    api-refunds   #43 · a3 · auto      ✖  │ │  ← auto-delegated fix
│ └──────────────────────────────────────────┘ │
│ ┌▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀┐ │
│ │ ■ bugs  pseudo · PR → main       ⚑1 ●1 ▸ │ │  ← folded: header and counts only
│ └──────────────────────────────────────────┘ │
│ + New project…                               │
└──────────────────────────────────────────────┘
```

- **Cards**: one per orchestrator (main, each project); parts are a labelled block inside their project's card. Order: main, then projects (pinned order, then most recent activity); in a card, the integration row with its project worker, the project's own worktrees, then each part.
- **Compact density, icon badges** (● running, ⚑ waiting for you, ✖ red CI or conflict, ✔ done, ○ idle), the text in a tooltip.
- **Project colour**: a stable hue from the project id, as the card's top band (parts share it), and on the project's lines on Home.
- **Counts per card**: needs-you (its cards in Home's inbox; an idle agent is none), red and running for its whole subtree; a card folds to its header with those counts (persisted per card).
- **Actions on hover or focus** (Talk, Pass, Move…, New part / Retire), plus the context menu. An orchestrator's header selects its terminal, as main's row does today.
- **Move**: drag a worktree onto another card (the user and main anywhere, a project within its own subtree); the same confirmation as the `m` dialog, which is the keyboard path.
- **Keys**: Tab between cards, ↑ ↓ between rows, Enter opens, `←/→` fold and unfold, `m` move, `N` new project (or part when a project is selected).

### Sidebar layout: six alternatives (decided: cards)

The Spanish page shows the chosen cards and keeps the other five, folded, as rejected alternatives. It has six working HTML mocks of the sidebar on one dataset (main; two real projects, one with a part; the `bugs` and `misc` pseudo projects; workers running, waiting for the user, red CI and done; one long-lived project worker; an auto-delegated fix), with shared switches for density (compact / comfortable) and status style (text / icons / mixed).

| Mock | Idea | egui 0.37 | TUI (Textual) |
|---|---|---|---|
| 1. Tree with guide lines | indented tree, collapsible groups, counts when collapsed, keyboard (↑ ↓ ← →) | direct: `CollapsingState::show_header`, guide lines with `painter().line_segment`, the sidebar's existing `key_pressed` navigation | direct: `Tree` has guides, folding, keys |
| 2. Sticky sections | sections by level with headers that stay on top while scrolling | partly: `ScrollArea` has no sticky headers (CSS `position: sticky`); draw the current header in a strip above the scroll area | partly: `Collapsible`, no sticky headers |
| 3. Colour band per project | a stable hue per project: accent bar on its block, tint carried into its rows, parts lighter | direct: `painter().rect_filled` bars, `Frame` fill mixed with `Color32::lerp` (CSS `color-mix()` does not carry over) | direct: `border-left` and a faint background in Textual CSS |
| 4. Cards per orchestrator | one card per orchestrator, actions revealed on hover or focus | direct: `Frame` with corner radius, stroke, shadow; `hovered()`/`has_focus()` with `animate_bool` | possible but costly in lines; actions by key |
| 5. Project switcher + breadcrumb | a segmented control picks the project, a breadcrumb shows the level, the list shows one project | direct: `selectable_label` segments, a `ComboBox` when they do not fit | direct: `TabbedContent` |
| 6. Two panes + drag | orchestrators left, the selected one's items right; drag a worktree to move it (the user and main anywhere, a project within its subtree) | direct: nested `Panel::left`, `dnd_drag_source`/`dnd_drop_zone` | two panes yes, drag no (the `m` dialog) |

Earlier recommendation: 1 + 3 (tree with guides and the per-project colour band), with mixed badges, hover actions, drag to move and an optional sticky header.

**Decided by the owner (2026-12-07): mock 4, cards, compact density, icon badges.** Kept from the earlier recommendation on top of cards:
- the stable per-project colour (the card's top band, and its rows on Home);
- row and card actions on hover or focus, plus the context menu;
- drag a worktree onto another card to move it (the user and main anywhere, a project within its subtree), with the `m` dialog as the keyboard path;
- keyboard navigation (Tab between cards, ↑ ↓ between rows).

Dropped: the tree's guide lines and indentation, the mixed text-and-icon badges (icons only, with the text in the tooltip), the sticky header, the switcher and the two panes. To keep the height in check, each card folds to its header with its counts.

### Home layout: six alternatives (decided: cards by zone)

The Spanish page has six working mocks (the rejected ones folded) of Home in the sidebar's language (compact cards, icons), on one dataset:
- a brief waiting for the owner and a tool approval;
- a red CI escalated by its project, and a conflict;
- an item held by an orchestrator, and a parked item;
- a draft PR waiting for the owner's review, and a QA-pending item;
- the project worker and other in-flight work.

Every mock keeps what Home shows today (grounded in `home.rs` and `home_view/grid.rs`):
- the line leads with the action (the verb) for inbox items, and with who has it for items in flight;
- the Now / Round / To sit down with levels;
- the ball and the fact with its age;
- briefs with their options and the recommendation, and approvals;
- red CI and conflicts;
- holds ("orchestrator · note · N left");
- parked and done groups, folded;
- In flight grouped by project.

| Mock | Idea | egui 0.37 | TUI |
|---|---|---|---|
| 1. Cards by zone | today's zones as compact cards: project colour, verb first, PR/CI/agent icons, actions on hover, opens in place | direct: `Frame` per line, `painter().rect_filled` band, `item_details` reused | yes, 2-3 rows per card |
| 2. Cards by project | one card per project as in the sidebar, needs-you first, with a strip of urgent items on top | direct: the sidebar card, `group_by_project` | yes |
| 3. Kanban by ball | columns you / agent / others / stalled-parked / done | direct: `ui.columns(5, …)`; no drag (the engine derives the ball) | hard: too narrow |
| 4. Focus mode | one inbox card at a time with keyboard triage (← → a d z 1 2) | direct: `CentralPanel` + `key_pressed` | very good |
| 5. Table + card on open | today's grid with icons; a row opens as a card | what exists (`grid::row`, `item_details`) | yes, `DataTable` |
| 6. List + detail | compact card list on the left; the selected card's brief, CI, timeline and actions on the right | direct: resizable `Panel::right` | yes, two panes |

**Decided by the owner (2026-12-07): mock 1, cards by zone, as Home; mock 4's focus mode on `f`; mock 6's detail pane on wide windows** (on a narrow window the card opens in place). Rejected: cards by project (2; the sidebar already gives that view), kanban by ball (3; needs width Home does not have), the table (5; it does not share the sidebar's language).

### Create an orchestrator

```
┌ New project orchestrator ─────────────────────────────┐
│ Kind     (•) Project with epic   ( ) Pseudo-project    │
│ Title    [ billing rework                 ]            │
│ Epic     [ https://tracker/…/EPIC-12      ]  optional  │
│ Base     [ billing-rework ] from [ main ▾ ]            │
│          ☑ create integration worktree                 │
│ Small changes  (•) commit to base  ( ) PR into base    │
│ Changes to default branch: [ database migrations   ]   │
│ Model    [ default (opus) ▾ ]  workers: orchestrator picks, ≤ ceiling │
│ Limits   parts ≤ [2]   agents ≤ [4]   spawns/day ≤ [15] │
│ Mandate  [ standard ▾ ]  (edit MANDATE.md after)       │
│                                   [Cancel]  [Create]   │
└────────────────────────────────────────────────────────┘
 4 of 6 projects used
```

A pseudo project hides Epic, Base and the integration worktree and says "PRs go to main". A part dialog has Title, Scope (one line), Model and its share.

### Move an item

```
 fix-csv-export  (owned by bugs)          m
┌ Move to… ──────────────────────────────────────────┐
│   ◆ main                                            │
│   ■ billing          base billing-rework   ⚠        │
│     ▪ billing.api                          ⚠        │
│     ▪ billing.ui                           ⚠        │
│ • ■ bugs            (current)                       │
│   ■ misc                                            │
├─────────────────────────────────────────────────────┤
│ ⚠ Its PR #47 targets main; billing's base is        │
│   billing-rework. ☐ ask the worker to retarget      │
│ The open question of a1 moves to the new owner.     │
│                                     [Cancel] [Move] │
└─────────────────────────────────────────────────────┘
```

Drag-and-drop in the sidebar opens the same confirmation. Targets outside the caller's rights are not listed (for an orchestrator, the MCP refuses with the rule).

### Home: cards by zone (decided), grouped and routed by orchestrator

```
5 need you · Now 1 · Round 2 · To sit down with 2       presence: here
NOW
┃ ✋ Approve · fix-login-ttl   bugs                        1 min
┃   a1 wants to run: npm run migrate:test              ◌  ●a1
ROUND
┃ ✖ Fix CI · api-refunds   billing › api                  25 min
┃   CI red · tests / unit (step: pytest) · ⇡ escalated by billing   ⎇43 ✖
┃ ⇄ Resolve conflict · onb-emails   onboarding            40 min
TO SIT DOWN WITH
┃ ⚖ Decide · billing-docs   billing                       12 min
┃   Where to document the refunds API?   [1 README] [2 docs/api ✓ recommended]
┃ ✎ Review · api-invoices   billing › api   draft PR       2 h    ⎇41 ✔
IN FLIGHT
 ● billing
┃ ● working · billing   ⚒ worker: rename the amount field    4 min
 ● bugs
┃ ◉ orchestrator · fix-export-csv   bugs: checking a6's brief · 8 min left
 ● onboarding
┃ ⧗ waiting · onb-form   QA pending                         1 d
▸ PARKED 1     ▸ 1 DONE TODAY
```

- **Cards by zone**: today's zones and their rules unchanged (Now at once; Round at its cut points; To sit down with; In flight; Parked and done folded). Each line is a compact card with the project's colour on its left edge.
- **The line leads with the action**: the verb for inbox items; who has it ("working", "waiting", "orchestrator") for items in flight. Then the fact and its age; PR, CI and the running agent as icons.
- **Owner path and escalation**: each card names its owner path (`billing › api`), and `⇡ escalated by <orch>` when it climbed.
- **In flight** groups by owner (top-level project; parts as a path), replacing today's grouping by feeder project when the hierarchy is on. A filter chip per project ("only billing") narrows every zone.
- **Actions** appear on hover or focus, with today's keys (`a`, `⇧D`, `d`, `⇧O`, `z`, `u`, `o`). Opening a card shows the brief's options with the recommendation, the CI's failed step, the approval's command and the timeline.
- **Focus mode (`f`)**: one inbox card at a time, full size, triaged with the keyboard (← → move, `a` approve, `d` delegate, `z` park, `1`/`2` pick an option); Esc goes back.
- **Detail pane on wide windows**: past a width threshold, the opened card shows in a right-hand pane (`Panel::right`, resizable) instead of in place, so the list never jumps.
- **Orchestrator strip**: one line per running orchestrator on top (what it does, what it holds, its count today), folded by default.

### TUI

Easy part: the Textual sidebar groups rows under one bordered container per orchestrator (the card), with the level glyph and the project's colour on its border; Home's focus mode maps well to the keyboard. Not planned: drag, and the create and move dialogs. Phase H6 at most.

## Prior art

Survey done 2026-12-07 from public docs; items not confirmed on a fetched page are marked *unverified*.

| System | Hierarchy | What we take | What we avoid |
|---|---|---|---|
| Claude Code subagents ([docs](https://code.claude.com/docs/en/sub-agents)) | Isolated-context subagents; may nest up to 3 layers below the main conversation (`CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH`; at the limit the `Agent` tool is withheld); `model` per subagent, or passed at spawn (spawn > definition > `CLAUDE_CODE_SUBAGENT_MODEL` > parent) | Depth as a hard limit enforced by withholding the tool (our engine refuses `orchestrator_create` at level 2); model precedence spawn > definition > default | Treating subagents as durable nodes: they belong to the parent session |
| Claude Code agent teams ([docs](https://code.claude.com/docs/en/agent-teams), experimental) | One lead + teammates (full sessions), file-backed task list with dependencies and lock claiming, per-agent mailbox; "no nested teams", "lead is fixed", `/resume` does not restore in-process teammates; permission prompts bubble to the lead | Two levels only, so not a substrate for three; but its task list, `TaskCompleted`/`TeammateIdle` gate hooks and "user can message any teammate" are the right shape | Lost teammates on resume: we persist the hierarchy outside the agents |
| Agent Skills ([docs](https://code.claude.com/docs/en/skills)) | Progressive disclosure (description → SKILL.md → files); `context: fork` + `agent:` run a skill in a forked subagent | Folder-as-procedure: MANDATE/PLAN/AGENTS.md read on demand; B's part as a forked skill | — |
| Anthropic, [multi-agent research system](https://www.anthropic.com/engineering/multi-agent-research-system) | Lead + parallel subagents; ~15× chat tokens for multi-agent (~4× for one agent); lead saves its plan to memory; subagents write to storage and return references | Effort-scaling rules in the orchestrator prompt; briefs with objective, output format, boundaries; references not transcripts | Over-spawning ("50 subagents for simple queries") |
| Anthropic, [context engineering](https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents), [Agent SDK](https://claude.com/blog/building-agents-with-the-claude-agent-sdk) | Context is finite (context rot); just-in-time retrieval by reference; compaction; structured notes (NOTES.md); "the folder and file structure of an agent becomes a form of context engineering" | The project folder as the orchestrator's cwd; NOTES.md; 1-2 k-token summaries up the tree | — |
| "Don't build agents, build skills instead" (AI Engineer 2025 talk) | One general agent + a library of skills | Same direction as B's parts | *Unverified*: read from secondary coverage, not a transcript |
| [AGENTS.md](https://agents.md/) | Nearest file in the directory tree wins | Per-project and per-part AGENTS.md in the folder tree | — |
| [Manus](https://manus.im/blog/Context-Engineering-for-AI-Agents-Lessons-from-Building-Manus) | File system as memory; recite a `todo.md`; keep errors in context; KV-cache hit rate first | PLAN.md recited on wake; wake lines fixed and short (stable prefixes) | — |
| LangGraph supervisor ([repo](https://github.com/langchain-ai/langgraph-supervisor-py)) | Supervisors of supervisors through handoff tools; the library is now archived in favour of "the supervisor pattern directly via tools" | Hierarchy as plain tools (our MCP), not a framework | — |
| CrewAI [hierarchical process](https://docs.crewai.com/en/learn/hierarchical-process) | A manager LLM/agent assigns by role and validates outcomes | Orchestrator verifies before it releases (holds) | — |
| AutoGen / AG2 ([nested chats](https://docs.ag2.ai/latest/docs/user-guide/advanced-concepts/orchestration/nested-chat/), [Magentic-One](https://microsoft.github.io/autogen/stable/user-guide/agentchat-user-guide/magentic-one.html)) | Nested chats wrap a team inside one agent (summary back); Magentic-One keeps a task ledger and a progress ledger and replans when stuck | PLAN.md ≈ task ledger, NOTES.md ≈ progress ledger | — |
| OpenAI Agents SDK ([multi-agent](https://openai.github.io/openai-agents-python/multi_agent/)) | Agents-as-tools (manager keeps control) vs handoffs; orchestration in code is "more deterministic" | The engine (code) owns routing; LLMs only answer within a mandate | — |
| Codex CLI ([subagents](https://learn.chatgpt.com/docs/agent-configuration/subagents), [hooks](https://learn.chatgpt.com/docs/hooks)) | TOML subagents with `model`; spawn value > `[agents]` default > parent; approvals from inactive threads show their thread | Provenance on escalations (the owner path) | — |
| Devin ([managed Devins](https://cognition.com/blog/devin-can-now-manage-devins), [CLI subagents](https://docs.devin.ai/cli/subagents)) | A coordinator Devin scopes, assigns, monitors and resolves conflicts between child Devins (own VM, own link, compute tracked per child); CLI nesting off by default ("can increase cost significantly") | Every node directly addressable by the human; cost per child (0006) | — |
| Conductor ([docs](https://www.conductor.build/docs/concepts/workspaces-and-branches)), claude-squad, uzi, Sculptor, Vibe Kanban, Crystal | Repo → workspaces (worktree per branch), flat lists or boards with status and diff stats; several of these are now deprecated or sunset (Vibe Kanban, Crystal) | Two-level grouping is the norm; nobody documents a three-level agent tree in a sidebar, so the three-level sidebar here is new ground; keep provider adapters thin | Building on any one of them |
| Pitfalls: [MAST](https://arxiv.org/abs/2503.13657), Cognition "[Don't build multi-agents](https://cognition.com/blog/dont-build-multi-agents)" | 14 failure modes from 1,600+ traces (step repetition, termination, verification); conflicting implicit decisions between parallel agents | One owner per area (PLAN.md), verification before reporting up, the original brief travels unchanged | Parallel siblings deciding the same thing |

## Phases (small, mergeable; each off by default behind `[hierarchy] enabled`)

Phases marked **∥** depend on nothing and can start now, in parallel with each other and with H1. The rest follow the dependencies shown.

| Phase | Branch | Depends on | What | Visible test |
|---|---|---|---|---|
| H0 ∥ | `hierarchy-h0-model` | — | `spawn_agent` + `model` (Claude, tier list, ceiling, clamp), model in manifest and `status_list` | a worker spawned with `haiku` runs `claude --model haiku`; `opus` with ceiling `sonnet` is clamped and says so |
| H5b-1 ∥ | `hierarchy-h5b-autodelegate-skips` | — | auto-delegation: U1 (skip parked items, approved PRs, owner-approved non-draft PRs), U2 (a spawn refused by the caps is not an attempt) | a parked item and an approved PR are not delegated; a refused spawn leaves the attempt count unchanged |
| H5a ∥ | `hierarchy-h5a-home-cards` | — | Home as cards by zone (project colour from today's feeder project, icons, compact), focus mode on `f`, the detail pane on wide windows | Home screenshots per zone, light/dark; focus-mode keys; the pane appears past the width threshold |
| H1 ∥ | `hierarchy-h1-store` | — | `engine/hierarchy.py`: records, ownership, persistence, `orchestrator_list`, `owner` fact; ownership defaulted from creator; no new sessions yet | `status_list` rows carry `owner`; ownership survives an engine restart |
| H2 | `hierarchy-h2-projects` | H1 | project orchestrators as sessions: `orchestrator_create` (user, main), folders, MANDATE.md (no-repo-edits rule, `small_changes` mode), integration worktree, the long-lived project worker, registry keys, roles, restore; routing to the owner chain; per-level mandate and caps (project shares: 15 spawns a day, **6** agents by default, configurable); holds by `orch:<id>`; the two H2 checks | a worker's brief in project X reaches X's orchestrator, not main; escalation climbs one hop; a restart restores X and its project worker; a small change sent to the project worker lands without a new spawn |
| H3 | `hierarchy-h3-sidebar` | H1 (in parallel with H2) | the **card** sidebar: a card per orchestrator, parts inside, compact, icons, project colour band, counts, fold, hover/focus actions, keyboard navigation; create dialog | screenshot tests per card state, light/dark; Tab/↑↓ navigation |
| H4 | `hierarchy-h4-move` | H2, H3 | `hierarchy_move`; drag a worktree onto a card and the `m` dialog; re-route, holds, base mismatch | moving an item moves its open brief; a project cannot move an item into another project |
| H5 | `hierarchy-h5-home` | H2, H5a | Home by owner: owner path and `⇡ escalated by`, In flight grouped by owner, filter chip, one strip per orchestrator | grouped Home screenshots |
| H5b-2 | `hierarchy-h5b-autodelegate-owner` | H2, H5b-1 | auto-delegation for the hierarchy: give-up to the owner orchestrator, the owner project's share and mandate, the base-sync kind for integration branches | a red CI on a project's branch is fixed by its owner agent; what fails twice reaches the project orchestrator, not the user |
| H6 | `hierarchy-h6-parts` | H2 | part orchestrators (sessions); `part_mode = subagent` as an experiment; TUI cards | a part owns worktrees; a part cannot create an orchestrator |
| H7 | `hierarchy-h7-providers` | H0 | Codex/Gemini model flags and tier lists; Codex as a project orchestrator if its status signal is good enough | — |

- **Can start now, in parallel:** H0, H5b-1 (U1/U2), H5a (the Home cards on today's data) and H1. They touch different files (the spawn path, `autodelegate.py`, the desktop Home view, a new engine module).
- **After H1:** H2 and H3 can run in parallel.
- **After H2:** H4, H5, H5b-2 and H6, in any order. H2 is the big one; it can split into H2a (store + create + sessions) and H2b (routing + mandate).
- **H2 as built (2026-12-10):** H2a (store, create, sessions, folders, the project worker, holds by `orch:<id>`, restore) and H2b (routing to the owner chain, one-hop escalation, per-level mandate and scope, per-project shares). The concurrent-agent share defaults to **6**, not 4 (the H2a measurement below), and is configurable: `[hierarchy.shares] max_concurrent_agents`, lowered per project by `orchestrator_create`'s `limits`. H2b's choices: a project orchestrator never removes a worktree (a worker removes its own); its reads stay free, its acting calls are scoped to its subtree; `escalate_after_min` applies to project and part, main keeps `[orchestrator] escalate_after_min`; the `hierarchy.changed` event is left for H4 (moves are its first real producer).
- **H6 as built (2026-12-10):** part orchestrators as sessions: `orchestrator_create(level="part", parent)` by the user, main or the parent project's own orchestrator (a part's token: refused); id `<project>.<part>`; folder `<project folder>/parts/<part>/` (MANDATE.md with the scope in the owner's section, PLAN.md, NOTES.md, AGENTS.md; no BRIEF.md); the part takes its project's kind and base branch, gets no worktree and no worker of its own. Mandate: owns the worktrees it creates and the workers it spawns, within its project's share; creates no orchestrator; moves nothing (the H1 store already allowed only the no-op move onto itself); answers quick briefs only by default (`[hierarchy.mandate.part] away_allow` narrows the project's list further). Routing needed nothing new: the owner chain runs part → project → main, with the part's window `escalate_after_min.part`. Restore is the project path (`orch_id` in the manifest). `part_mode = "subagent"` (experimental): a record with `mode: "subagent"`, its folder, and `.claude/agents/<part>.md` in the project's folder; no session (`session: null` in the result), never alive, so its items route to the project; the project orchestrator gets a line saying so. TUI: the Textual sidebar draws one bordered card per orchestrator around its rows (main, each project with its parts inside), the level glyph and the project colour (the desktop's FNV hue) on the border, data from `orchestrator_list` + `status_list` (remote) or the engine (in process); the rows stay the ListView's own, so keys and lookups are unchanged. The desktop's H3 cards needed no change: their parts come from `orchestrator_list`, now real records.

- **H5b-2 as built (2026-12-10):** only for items a project (or a part) owns; main's items keep today's auto-delegation. A spawned fixer takes from the owner project's share as well as the global caps (a share that is full waits, as U2: no attempt used), needs `spawn_worker` in the owner's `away_allow` (without it nothing is spawned and the item goes to the owner at once), and is recorded as spawned by `orch:<id>`, so its finished turns are held for the owner. The give-up is the same engine brief, routed with H2b's `_route_chain` (owner, else the nearest alive orchestrator above it; capped or kept: the user) and escalated one hop at a time; the owner may answer it with a free-text line to the agent. The model is not picked by the engine (the CLI's default, within the ceiling), and `auto_delegate_target = "orchestrator"` still passes to main as a claim. `base_sync` is a new `[inbox] auto_delegate` kind: an active real project's integration worktree (on `base_branch`) behind the repo's base (`origin/<default>` as of the last fetch, else the local branch; read every 10 min and again after an agent worked there) is a `base_behind` item whose brief asks the owner agent (the project worker) to merge the base in, push, and open no PR.

- **H5 as built (2026-12-10):** the engine adds, only while enabled, `escalated {by, via}` on a row whose open brief climbed to the user through a project or part orchestrator (`by` is the first one; a brief only main passed on is not a climb, as before the hierarchy) and `status_list.orchestrators` (each active orchestrator: running, its last report, its passes and holds, its answers today); a project orchestrator may `status_report` a note. The desktop's cards name the owner path and `⇡ escalated by`, In flight groups by the owner's top-level project (main's items first, no header), the band is that project's colour (the hue the sidebar card uses: the record has no colour field), a chip per project narrows every zone and the keyboard, the strip of orchestrators is folded by default (kept per repo), and the pane's FACTS show Owner and Escalated. Off, rows and Home are as before. Not in it: the CI-red escalation of the mock (no engine path escalates a red CI to the user through a project yet; H5b-2's give-up would feed the same fact).

- **H4 as built (2026-12-10):** `hierarchy_move {key | orch_id, to, retarget?, dry_run?, note?}` (MCP and IPC, offered only while the hierarchy is on; `engine/moves.py`), with the rights table above. Choices: a hold ends only when its holder is on the old owner chain and not on the new one (main sits on both, so main's own hold stays); a routed brief goes to the new owner's first responder (the nearest running orchestrator on the new chain that is not capped), else to the user with "moved to <new>"; briefs the user already holds stay the user's; "the next finished turn" is the engine's auto-hold, which ignores the spawner of a worker spawned before the move; the base mismatch compares the open PR's base with the new owner's project base (else the default branch), and `retarget` posts a letter to the new owner's orchestrator (no new brief kind); "both timelines" is the item's timeline plus a Decisions line in both orchestrators' notes (a project's or part's `NOTES.md`, main's session notes). `hierarchy.changed {change: created | moved | item_moved, ...}` is emitted on moves and on `orchestrator_create` (retire comes with retire). Desktop: `m`, the rows' context menu, and drag onto a card or a part row open the "Move to…" dialog.

- **H8 polish as built (2026-12-10):** the loose ends of the phases. Desktop: a project's or a part's card opens its orchestrator's terminal (the session's agents come in `orchestrator_list`'s new `agents`, kept by the agent events), a subagent part says it has none; New part for pseudo projects too; `base_sync` in the auto-delegation menu while the hierarchy is on; a card's actions sit in its header's line, so hovering never moves its rows (a drag starts where it was aimed). Colours: each project record stores `color`, an index into a palette of 8 (the lowest no active project holds; records from before get one on load, oldest first; parts take their project's), drawn in light and dark shades by the desktop (sidebar, Home band, chips, strip) and the TUI; unknown ids keep the hashed hue. `escalated {by, via}` also comes from an item a project or part orchestrator held or was passed and handed back to the user (returned, lapsed, gone), so a red CI that climbs through billing reads "⇡ escalated by billing" (the H5 note's missing CI case). Fixes: a TUI on a separate engine no longer asks for `orchestrator_list` while the engine's hello offers no `orchestrator_create` (the hierarchy is off), and a desktop notes test waits on the engine's file writes instead of a deadline.
- **Restart fixes as built (2026-12-11):** a project's or a part's session is not infrastructure: after an engine start without `--restore` it stays restorable, as any agent, and is not brought back by the engine (main's start is unchanged). The user starts it on demand with the spawn choices a worktree agent has: `spawn_agent {kind: "orchestrator", orch_id, resume_mode: new | last | pick}` (the user or main; refused off, for an unknown, retired or subagent id, and while it runs), from the desktop card's Start, a part row's menu or the page's "Start a session…" (the spawn dialog). `last` resumes the restorable entry's conversation (else the provider's last in the folder) and consumes the entry; `new` without an instruction gets a first prompt that points to MANDATE.md, PLAN.md and NOTES.md. The spawn caps count only agents in worktrees: no orchestrator session (main, project, part) takes a spawn, also when main starts one; this was already so for the running count, and is now explicit (`running_agents`). `lazyagent engine restore` lists a project's session as `(orchestrator <id>)`.
- **Owner follows its worktree as built (2026-12-21):** owners are stored per branch, so a worktree that switched to a new branch lost its owner (the item went to main, and a project's card could show no worktree). The store now also keeps the last branch seen in each worktree, and `engine/worktree_owners.py` compares them each time the worktrees are listed (and at the engine's start), before anyone reads the new list. It writes a normal owner record (`how: "inherited"`), so rows, cards, mandate scope and spawn shares agree.
  - **The rule.** A branch with no owner of its own gets: in an active project's (or part's) `worker_path`, that orchestrator, whatever branch was there before; in any other linked worktree, the stored owner of the branch before. A recorded owner is never changed: a move, a creator's record, and an old branch's own owner all win (a branch left keeps its owner for 30 days from then; one that had none is noted as main's, which a creator or a feeder still beats). A feeder's project beats an inherited owner. A spawn after the switch no longer records main.
  - **Worktrees reused for unrelated work.** Inheriting is the default because an orchestrator's worktree is a place it works in: a follow-up branch there is far more often its own than not, a wrong guess shows on the item's card and one move corrects it for good, while a lost owner silently drops the item from the project's scope, share and routing. The usual ways to start something else inherit nothing: a branch cut after the worktree was on the default branch (`develop`, `main`, `master` or the configured one), any branch in the main checkout, and a path removed and made again (told apart by when its `.git` file was written; a worker worktree that is gone also stops being the project's `worker_path`). A feeder's project is not inherited either: it is the task's, not the worktree's. The gap: a branch for other work cut straight from an owned one, or from a detached HEAD, inherits, and needs a move.
  - **The default branch** gets no owner this way, even in a worker worktree: it would make every checkout of it the project's. The next branch there is the project's again.
  - **Detached HEAD** (not a rebase or a bisect: there the worktree stays on its branch): nothing is recorded; the item reads the owner of the branch it left, in memory. Two worktrees detached at one commit share a key, so neither's owner is used.
  - **A switch while the engine is down** is seen at its start, for every worktree. A store from before this has no last branches: a worker worktree corrects itself at the first start (also when a spawn after the switch had recorded main: a main default from such a store does not beat the worker worktree, a move does), any other worktree's item that was already misplaced stays with main until it is moved.

- **Retire as built (2026-12-21):** `orchestrator_retire {id, items_to?, dry_run?, note?}` (MCP and IPC, offered only while the hierarchy is on; `engine/retire.py`), "Retire…" in the desktop (a project card's and a part row's menu: a dialog with the dry run and who gets the items) and `lazyagent orch retire <id> [repo] [--items-to ID] [--note N] [--dry-run] [--yes] [--json]`.
  - **Rights**: the user retires any but main; a project's token its own parts, with `items_to` in its own subtree; a part and a worker nothing. Main's token only proposes: a decision brief (`source: "retire"`, key `orch:<id>`, an inbox item of its own with no work item) that retires it when the user accepts it; the answer reaches main's session. `retire.main_retires_directly` is the one check to change if main may retire on the user's word.
  - **Items**: every open item it or its parts own moves with `hierarchy_move`'s rules (owner stored, routed briefs and questions re-routed, holds of the old chain ended, a base mismatch reported and not fixed), to `items_to`, by default its parent (main; for a part, its project). A pass stays main's. The owner stored for a closed item moves in the store only. An item its feeder names for the retired project later is main's.
  - **Parts** retire with their project (listed by the dry run): a part under a retired project would have no share, no mandate and no card.
  - **Session**: stopped, its notes kept as ended notes (`[notes] orphan_days`), its restorable entry gone. A subagent part's definition is renamed (`<part>.md.retired`).
  - **Kept**: the record (`state: "retired"`), its folder, every branch, worktree and worker, the project worker included. Nothing checks that `worker_path` exists. The id is not reused: `orchestrator_create` refuses it and suggests another, since the kept folder's MANDATE.md and notes are not the new project's. Retiring twice is a no-op (`already_retired`).
  - **Event**: one `hierarchy.changed {change: "retired"}` per orchestrator, parts first; the new owner's session gets a line with the items.

- **An orchestrator asks the user as built (2026-12-21):** `request_decision` needed a worker's work item and refused orchestrators, so a choice only the user can make ended up in a `status_report` note or a release note, which Home does not raise.
  - **The brief.** Main, a project or a part calls `request_decision` with its session's token. The record has `source: "orchestrator"`, `orch: <id>`, and its session as `worktree_path` / `agent`, which is where the answer goes. With `key`, one of its own items (its scope is checked), the brief shows on that item's row; without it the key is `orch:<id>`, as main's proposal to retire a project, and the inbox item stands alone, with `owner` (the row's fact), so Home groups, colours and filters it under its project. The desktop's sidebar counts the line by the session it comes from.
  - **Straight to the user.** It is never routed: the asker is the first responder, and an orchestrator above it may not answer for the user. `[hierarchy] escalate_via_main` is about briefs an orchestrator holds for a worker and cannot answer; nobody holds this one, so it does not apply, for a part either. A part or a project that wants its parent's opinion asks it with a message. No orchestrator can answer it, and the caps are untouched (at most `[inbox] max_briefs_per_agent` open ones each; main's retire proposals do not count).
  - **The answer** reaches the session once its turn is over. If it does not run, or the engine stopped first, it waits for the next session of that orchestrator, new or restored, and then repeats the question, which a new session does not know.
  - **Life.** The same brief sent again is the open one. `replaces`, withdraw, Explain and a new brief work as for an agent, but only the asker explains its own. An item that goes (its worktree removed, its PR merged with nobody running) leaves the brief standing alone; the user closing the item closes it. Retiring the orchestrator expires its briefs and its parts' (`own_briefs` in the dry run).
  - **Evidence** paths are read in the item's worktree, else in the orchestrator's folder (PLAN.md) and then the repo; a diff needs `key`.
  - **One way.** `status_report(needs_user=true)` stays refused for orchestrators, with a message that points to `request_decision`: a light item would be a second inbox for the same thing, with no options to pick.
  - **Its terminal.** A dialog (`waiting_for_user`, `waiting_for_approval`) in a project's or a part's session did reach the queue; the desktop now names it after the project and opens its terminal. An orchestrator idle at its prompt, or ending a turn with a question in prose, still raises nothing: its prompt is where it waits, so the prompts tell it to write a brief.
  - **Mandates.** MANDATE.md was only rendered when a project was created. The engine now renders the active ones again at its start, keeping the owner's section; a file with no such section is left alone. A running session reads the new prompt when it next starts.

- **Asks on a closed row as built (2026-12-21):** the locked `closed.*` rules came before `queue`, so whatever an agent asked after its PR merged was never seen.
  - **The order.** `queue` now comes above the `closed.*` rules, and the queue itself leaves only asks on a closed row (`engine/actionables.py`, "Closed rows"): a brief, an approval, a question, a failure or a hang, an exit in the middle of a turn, an item an orchestrator handed back with `returned`, and a `needs_user` said after the PR's `closedAt` (the merge answers the ones before it). The dead PR's CI, review and conflicts, a finished turn, a lapsed hold and the engine's own briefs are not asks.
  - **A running agent** on a merged or closed PR reads "working · merged" (or "PR closed"), ball `agent`, in flight; a question an orchestrator looks at reads "orchestrator · looking". Both are done again after. A task that depends on the merged PR can still start.
  - **A row the user closed** stays closed, a running agent included, but for an ask made after the close. A dialog that was already open is not routed to an orchestrator again.
  - **Briefs** outlive the merge while their agent runs or can be restored (or the user parked them), and expire otherwise, as before. A parked row stays in Parked while an ask waits there.
  - **Auto-holds** take only `done` and `review` items, which a closed row no longer has: nothing is held there.
  - **First start after the update.** Questions, approvals and failures live in the engine's memory, so none come back; a gone agent's old `needs_user` ends; a brief left open on an already closed row shows if it is under a day old, and expires if older.

### H7 note: Codex as a project orchestrator (assessment, 2026-12-10)

H7 shipped model choice for Codex (`codex -m <model>`) and Gemini (`gemini -m <alias>`): per-provider tier lists and ceilings, with restore on the same model. It did not ship Codex orchestrators.

**Verdict: not yet.** Codex can become a project orchestrator, but only after its status signal moves from the screen to hooks. That is one phase of its own (H7b), not a flag.

- **Status signal today.** lazyagent judges a Codex session from its screen: the scan, hang detection, and the `Yes … (y)` approval pattern. The app-server log its observer tails is never written by an interactive `codex`, and no `notify` program is configured. Screen reading is good enough for a worker a human watches. It is not good enough for an orchestrator, which wakes only on events: idle detection decides when the engine may type a letter into it (`notices.deliver`), and a misread "idle" either drops a turn or types into a running one.
- **Status signal possible.** Codex hooks are now stable and on by default (`$CODEX_HOME/hooks.json` or `[hooks]` in `config.toml`). The events are `SessionStart` (with `session_id`, so the conversation id for restore), `UserPromptSubmit`, `PreToolUse`/`PostToolUse`, `PermissionRequest` (approvals) and `Stop` (with `last_assistant_message`). lazyagent already writes the `CODEX_HOME` Codex starts with, so a `hooks.json` there with the same log script Claude uses would give Codex the hooks observation mode Claude has. `notify` (only `agent-turn-complete`) is a weaker fallback.
- **Receiving messages.** Claude's `SendMessage` is Claude-only, so a Codex session cannot be messaged by other sessions natively. lazyagent's own path does not need it: the engine types briefs and letters into the orchestrator's prompt when it is idle. With hooks, that path is as reliable for Codex as for Claude. `codex app-server` (`turn/start`, `turn/steer` on a thread) would be a structured inbox, but it is marked experimental and needs the TUI attached with `--remote`. Not worth it yet.
- **Other gaps.**
  - **Repo access.** The orchestrator runs in its folder with the repo as an extra directory. Codex's `add_dir_flag` is unset in lazyagent (to be checked against `codex --help`), and Codex reads outside its cwd anyway.
  - **Prompt and folder.** There is no system-prompt flag, so the orchestrator prompt goes before the instruction, as for workers today. The folder's `AGENTS.md` is read natively.
  - **Notes re-injection.** Possible through `SessionStart`'s additional context, the way Claude's notes hook works.
  - **Messaging guidance.** The orchestrator prompt must tell a Codex orchestrator to reach workers with `send_agent_input`, never `SendMessage`.
- **What H7b would need.**
  - A Codex hooks observer: `hooks.json` in lazyagent's `CODEX_HOME`, mapping `Stop`, `PermissionRequest`, `UserPromptSubmit`, `SessionStart` and `SessionEnd` to the events Claude's map to.
  - The conversation id from `SessionStart`.
  - `orchestrator_create` and its restore checked with `[agents] provider = "codex"`.
  - The prompt's messaging line made provider-aware.
- **Gemini** stays behind. Its CLI was replaced for most users by a successor CLI in June 2026. It is still maintained for paid API and enterprise users, so model flags are as far as this phase goes.

## Value / Effort

| Value | Effort |
|---|---|
| ★★★ | L (H0 S, H5b-1 S, H5a M, H1 S, H2 L, H3 M, H4 M, H5 S, H5b-2 S, H6 M) |

## Risks

- **Cost.** Multi-agent setups spend several times the tokens of one agent (Anthropic reports ~15× chat for its research system). Mitigations: orchestrators are woken only by events (no timers), workers get cheaper models, parts are optional, caps per project.
- **Escalation latency.** Three hops × a window each. Mitigations: per-level windows, skip rules, the row says who has it and until when.
- **Lost context on hops** (the "telephone game"). Each hop adds a one-line note; the brief's evidence travels unchanged; the user sees the original brief, not a paraphrase.
- **Conflicting decisions** between siblings (two parts change the same module). Mitigation: parts are scoped by PLAN.md; the project orchestrator owns merges into its base; cross-project conflicts surface as base conflicts, as today.
- **Too many sessions**: memory and restore time with 19 orchestrators. Mitigations: limits, folded cards, `paused` orchestrators (not running, items route upward), restore on demand.
- **State drift** between PLAN.md (the orchestrator's) and the engine's ownership. The engine is the truth for ownership; PLAN.md is advice; `orchestrator_list` is cheap to re-read.
- **Engine scope checks vs direct tool use.** As today, the engine enforces only its own methods; a project orchestrator calling `gh` directly bypasses scope. Same mitigation as today: prompts, outward logging, never-alone in code for engine actions.
- **An orchestrator edits the repo anyway.** `--add-dir` does not make the repo read-only and, by the owner's choice, there is no Edit/Write deny. Mitigations: the prompt and `MANDATE.md` per level, a project worker that makes asking cheaper than editing, and the worktree scan that already shows uncommitted changes (an orchestrator's edit shows up as a dirty worktree no worker touched).
- **The project worker becomes a bottleneck** (several small tasks queue behind one long one). The orchestrator spawns a separate worker for anything parallel or large; the project worker takes small tasks only.

## Decided by the owner

| Date | Decision |
|---|---|
| 2026-12-07 | No orchestrator at any level (main, project, part) edits the repo. Every code change is made by a worker in a worktree; orchestrators write only their folder files and act within their mandate. No Edit/Write deny on the repo: the rule rests on the prompt and the mandate. |
| 2026-12-07 | One long-lived worker per project for small changes, in the integration worktree (real) or a dedicated worktree (pseudo), sent tasks by `SendMessage`; one running agent in the project's share. |
| 2026-12-07 | ~~Mechanical fixes go to the `ci-keeper` service.~~ Replaced (rev 5): mechanical fixes (red CI, conflicts, base sync) go to the engine's upgraded auto-delegation, never to a worker the project orchestrator spawns for them; what it cannot fix goes to the owner orchestrator. |
| 2026-12-07 | Rejected: a "trivial edits" exception for orchestrators (docs, config). |
| 2026-12-07 | Real projects: the long-lived worker stays on the base branch in the integration worktree. Direct commit or PR for small changes is a per-project mode in MANDATE.md (`small_changes: commit \| pr`), the owner's to set and switch at any time; the owner (or the orchestrator relaying the owner) can override it per task; the orchestrator never changes it on its own. In `pr` mode: a short branch off base, a PR into base, back to base before anything else. Pseudo projects unchanged. |
| 2026-12-07 | Division axis: D1 (by project) + the auto-delegation upgrade; no service orchestrators (no candidate clears the bar; services stay a future extension). Verifying finished work stays with the project orchestrator. |
| 2026-12-07 | Architecture: the hybrid (A for main and projects, the project folder for all, parts as sessions with an opt-in subagent mode). |
| 2026-12-07 | Main stays in the escalation chain (`escalate_via_main = true`), with the switch to skip it. |
| 2026-12-07 | A project orchestrator never merges into its own base branch alone: it proposes, the owner approves. |
| 2026-12-07 | Pseudo projects get their own session; `kind: group` (no session) stays a cheap variant. |
| 2026-12-07 | Project folders live in the engine's state dir; `projects_dir` may point to a private notes repo. |
| 2026-12-07 | Limits: 6 projects, 2 parts per project; per project 4 agents and 15 spawns a day (global caps still bind). Model ceiling: the CLI default at spawn time; above it is clamped, never refused. **Revised 2026-12-10 (H2b):** the agents share defaults to 6, configurable, after the H2a measurement. |
| 2026-12-07 | A short branch per small change in the worker's worktree (`pr` mode in real projects; pseudo projects). |
| 2026-12-07 | Sidebar: cards (mock 4), compact density, icon badges; kept on top: project colour, hover/focus actions, drag to move with `m` as the keyboard path, keyboard navigation. |
| 2026-12-07 | Home: cards by zone (mock 1); focus mode on `f` (mock 4); the detail pane on wide windows (mock 6). |

## Open questions

No owner decisions remain open. Checks for phase H2 (technical, not owner decisions):

- A PR whose branch is no longer checked out in any worktree keeps its Home row (CI, review, owner). If not, the fallback is a short-lived worktree per open small PR.
- The per-project shares (4 agents, 15 spawns a day) hold up in real use.

**Results (phase H2a, 2026-12-09):**

- **PR without a worktree: fails, fallback adopted.** Rows come from worktrees (`StatusProjection._facts` over `_members()`), from review requests made to the user (`_request_facts`) and from closed items' tombstones; PR info is polled per worktree path. A PR of the project's own whose branch no worktree has checked out gets no row: no CI, no review, no owner. So the project worker uses the fallback: in `pr` mode (and for every change of a pseudo project) it creates one short-lived worktree per small PR (`<base>--<slug>` off the base branch), works there, and removes it once the PR is merged or closed. Such a worktree is owned by the project (its creator is the worker, whose own item the project owns). The worker's instruction says so; the engine adds nothing else.
- **Shares: 15 spawns a day holds; 4 running agents is tight.** Measured on about 260 agent spawns over eight weeks of real use in three repos. Spawns were rebuilt from the agent CLI's prompt history because the engine log does not keep spawns, and grouped by project from worktree names.
  - No project went past 13 spawns in any 24 h.
  - 4 concurrent agents per project would have refused 5 spawns on 3 days, counting only active agents, or 26 on 6 days, counting idle restored ones too. Every refusal was in the two largest multi-ticket projects, run as fan-outs.
  - In the busiest repo more than 8 agents already ran at once. The caps refuse only spawns asked for with an agent token, so the user's own spawns went past the global cap.
  - Shares come with H2b. Recommendation for it: keep 15 spawns a day, and make the default concurrent share **6**, or count a project's idle restored workers outside the share.
  - **Applied in H2b:** 15 spawns a day and **6** concurrent agents per project by default (`[hierarchy.shares]`), configurable; a project's `limits` only lower them.
