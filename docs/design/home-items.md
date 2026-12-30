# Home items: the grid line and the expanded item (H2)

Status: **shipped** (desktop). Feedback: Home items showed too much, and the
expanded one "has a lot of information there". Two rounds of proposals on
the same sample; the user picked (d) the grid for the line and (a) Summary
+ "Show more" for the expanded item, with the changes below.

## Cards by zone (proposal 0015, H5a)

The grid line below became a compact card, in the sidebar's language; the
zones, their rules and what a line says are unchanged.

- **Card**: two rows. The kind icon, the lead word (the verb in the inbox,
  who has it in flight), the name, the feeder project's name, the age;
  then the state clause, and PR (`🔀43`, `◇` a draft), CI and a running
  agent (`●a4`) as icons. Every icon names itself in its tooltip and to a
  screen reader (`kind: CI red`, `pull request 43, draft`, `CI: green`,
  `agent a4 running`): never only a colour or a glyph.
- **Project colour**: a hue hashed from the feeder project's id
  (`Theme::project_color`), on the card's left edge and the project's dot
  in In flight's group header; per-theme saturation and value keep it
  readable in both. No project: the border colour. Inside an In flight
  group the card leaves the project's name to the header.
- **Actions**: a card not open, hovered or selected, shows its first three
  actions with their keys (the same buttons as the open card). Not with
  the detail pane: there the list never changes height.
- **Density**: compact by default; "Comfortable cards" (kept per repo)
  adds padding and wraps the state clause.
- **Focus mode** (`f`): one inbox card at a time (Now, the Round and its
  next, To sit down with and its ghosts), open, with "Now · 1 of 4" and a
  dot per card. ↑ ↓ (j k, ← →, Tab) move without wrapping; Enter opens
  the brief in the decision view, else the agent's terminal, else the PR;
  the card's own keys act (`a`, `⇧D`, `d`, `z`, `x`, `o`, `p`, 1-4 on a
  brief, Ctrl+Enter); Esc closes a form first, then leaves. A card that
  leaves the inbox (approved, parked) gives its place to the next. In
  flight's fold moved from `f` to `i`.
- **Detail pane**: from `PANE_MIN_WIDTH` (1200 points of Home) the open
  card shows in a resizable pane on the right, so opening a card never
  moves the list. Its edge drags from 320 points to 60 % of the window (the
  list keeps at least 360); the width is kept per repo and clamped to the
  window at hand. Under `PANE_MIN_WIDTH` it opens in place, as before. The pane
  is a schematic page (`home_view/pane.rs`), top to bottom:
  - a header: the kind as a tinted caps tag, the zone and age, Close · Esc;
    the title large, the one-line summary (the PR's title) in mid grey; the
    PR's way in one line, commits ─ PR ─ CI ─ your review ─ peer ─ QA ─
    merge, each step's glyph saying where it is (● done, ◐ in progress,
    ✖ failing, ○ not yet) and the step the card asks for as ◆ in the
    kind's colour. Steps that do not apply are left out; no PR: only the
    commits, while an agent works;
  - SUMMARY and REVIEWER, a card, with a risk-based review: the agent's
    summary first, then the verdict, its critical paths (each opens the diff
    there), questions and stage overrides, or where the reviewer is. A
    review of only the newer commits says "delta since <sha>" and from what
    (your approval, the previous verdict). An
    AUTO_OK that can be taken makes "Seen · approve this head · ⇧S" the main
    button of NEXT STEP; otherwise there is no such button;
  - NEXT STEP, a tinted box: one sentence of what to do now (an open brief
    behind the card is named), then its buttons: the main action filled,
    View brief · v, Notes · n (when the card's agent keeps notes). A head
    that waits for the user's review (a Review rule, or a reviewer's verdict
    on it) has Approve · ⇧A as the main action whatever the top item asks,
    after Seen when that applies; not with a NOT_READY verdict, which goes
    back to the author. Open terminal is never the main action
    with no agent alive: it moves to OTHER ACTIONS. An approval's Approve and Deny, a question's answer field,
    are in the box too;
  - AGENT NOTES, hidden until `n` (or its button): the agent's session
    notes (`notes_get`) as a grid, one line per item and at most three per
    section (Goal, Decisions, Doubts in amber with a link to the brief a
    doubt is about, Pending as a checklist, Don't touch in grey), "All
    notes" for the full text beside the terminal. Without notes, `n` opens
    the terminal and its notes panel, as on a narrow Home;
  - BRIEF, PROBLEMS or THE ASK, when the card asks something in full: the
    brief and its options, a CI failure's log, the command;
  - FACTS, a label/value grid: PR, CI, Review, Agents, Project, Waits on,
    Task, From, Agent says, Yours; rows without data are left out;
  - OTHER ACTIONS, every other action as a quiet button with its key (no
    More… menu); the park, close and label forms open under them;
  - Show more: the items, the timeline, the last step.

  Three type sizes (title 20, body 13, labels 11.5; section headers 10.5
  bold caps, spaced); colour says state (amber yours, yellow running, green
  done, red failing, blue link and primary).
- **Full page** (`home_view/page.rs`): Enter or `v` on a line with a review
  card (a summary or a reviewer's verdict), or the pane's "Open full page",
  opens the pane's content in place of the list. The header stays on top
  with "← Home (Esc)"; SUMMARY and REVIEWER are on the left and WHERE TO
  LOOK (critical paths, questions, what a NOT_READY waits for) on the right
  from `TWO_COLUMNS` (900 points), else in one column; then NEXT STEP and
  the rest as in the pane. The line's keys act on it, whatever the list
  shows; the list's own keys do nothing there. Esc closes an open form,
  then goes back with the line selected. A path opens the diff, and Home
  comes back to the page. Enter still answers an approval or a question
  and opens a brief or a Now line's terminal; a brief behind the line keeps
  `v`, and the button then says Enter. Without a review card nothing changes.
- **Tests**: `desktop/crates/app/src/tests/h5a.rs` (the full page's:
  `review_page.rs`); its screenshots, per
  zone and theme, plus focus mode and the pane (a brief, a review with
  its PR, brief and agents, its notes open, a minimal card), are checked against
  `docs/design/desktop-screenshots/h5a-*.png`.

## Grouped and routed by owner (proposal 0015, H5)

With `[hierarchy] enabled` (rows carry `owner`), on top of H5a's cards:

- **Owner path**: after the title, the owner's path in its project's
  colour (`billing › api`); main's items name none. In In flight the
  group header names the project, so only a part's path stays on the card.
- **Escalated**: an inbox card whose brief climbed a project's or a part's
  orchestrator to you adds `⇡ escalated by <orch>` to its fact (the row's
  `escalated.by`); the pane's FACTS show Owner and Escalated (with the
  hops, `billing › main`).
- **Groups**: In flight groups by the owner's top-level project (parts in
  it), main's items first; the colour on the card's edge is that project's,
  the hue the sidebar card uses (`Theme::project_color(<project id>)`).
  Off, the groups and colours are the feeder project's, as before.
- **Filter chip**: one per project with a line, on Home's toolbar; a click
  shows only that project's cards in every zone (`only billing ×`; the
  counts and the keyboard follow), a second click shows all. A chip whose
  project has no line left lets go.
- **Orchestrator strip**: under main's strip, folded to one line ("4
  running · 1 not running · 1 held · 6 answered today"; kept per repo).
  Unfolded, one line per running orchestrator: its glyph and path, its last
  `status_report` note and age, `holds N` (the items in its tooltip), its
  count today. From `status_list.orchestrators`.
- **Tests**: `desktop/crates/app/src/tests/h5.rs`; screenshots grouped, with
  the strip open and filtered, dark and light:
  `docs/design/desktop-screenshots/h5-*.png`.

## The line: one grid (before H5a)

The same columns in every zone, named once above them: *work item · next ·
state · PR · CI · agent · age*.

- **next**: the verb in the inbox (Approve, Fix CI, Review, Decide…), who
  has it in In flight (working, delegated, orchestrator, waiting, needs
  you, parked, done). It is what the user has to *do*, not the channel the
  news came by: an agent's report (`status_report` with `needs_user`, verb
  Read) leads only when it is the line's only item. With any other item
  (a Review from a rule of yours, Merge, Fix CI, Answer…) that item leads
  and the report is its context on the state: `draft · your review ·
  agent: "handoff posted"`. The line keeps the most urgent level among its
  items (`items.level`), so a deep item ahead of a Round report stays in
  the Round.
- **state**: one clause, `+N` when items wait behind the top one (their
  words on hover). A running agent's report, a hold's note and time left, a
  delegation's fact, a done line's suggestion.
- **CI**: ✔ green, ✖ red, grey ✖ red but not the line's (the note on
  hover), … running. **agent**: only a *running* agent (`a3 ●`).
- One row high: nothing under the line. What used to be sub-lines (a
  brief's summary, the orchestrator's release note, the last step, the
  suggestion's key help) is in the expanded item or gone.

## The expanded item: summary, then "Show more"

![a red CI expanded, dark](desktop-screenshots/h2-ci-dark.png)

Light: [h2-ci-light.png](desktop-screenshots/h2-ci-light.png) ·
1000 px: [h2-ci-narrow-dark.png](desktop-screenshots/h2-ci-narrow-dark.png) ·
an approval: [h2-approval-dark.png](desktop-screenshots/h2-approval-dark.png) ·
a brief: [h2-brief-dark.png](desktop-screenshots/h2-brief-dark.png)

In this order:

1. **What it asks**: the command, the question, the brief with its options.
   No "Agent a1" under it (the line and the details already say who).
2. **A section per problem** (`home_view/detail.rs`, `Problem`): CI failed,
   merge conflict, changes requested, review requested. Each has a tint of
   its colour (red, yellow, purple, blue) and a 3 px bar of it on the left.
   The tint is see-through, so it reads in dark and light. The heading
   names it ("CI failed · unit-tests · Run tests", the PR title muted) and
   has **Delegate this one** when the line has several delegable items. A
   red CI's log is in a framed monospace block of its own: the first job's
   first 3 lines (one line each, cut), every job in full with "Show more".
3. **The answer**: Approve (stressed) / Deny, the answer field, what to
   review. Approve's hover says where the answer goes; that line is gone.
4. **Facts**: one muted line, wrapped: the PR's number, review and CI
   (`draft PR #23 · no peer review yet · CI green`: on a draft, GitHub's
   "review required" is no peer review yet). Said once: Show more does
   not repeat it, nor the agent's report the line already says. The skip
   list, when auto-delegation left a red CI alone.
5. **Why? and who else has it**, never folded: the decision view's answer
   once asked (`y`), a hold, a claim, a delegation (Send anyway), a park,
   the orchestrator's decision (Revert).
6. **Every action that applies, inline**: the one the verb asks for first
   and stressed (Delegate on a red CI, Open PR when the leading item's
   action is on the PR: a Merge, a review request, a rule's `open_pr`, then
   Approve on your own review, then Open terminal), the rest as
   plain buttons, wrapped at narrow widths. **More…** holds only the rare
   ones (Notes, Why?, Label…) and those you cannot use now: Pass to
   orchestrator while it cannot work, its reason on hover (no line of its
   own any more).
7. **Show more ▸** names what it holds ("2 items · 2 more log lines · 3
   since you looked · agents and facts"): the items with their Answer here,
   each by its own verb (a rule's, not its kind's) and the first one
   marked "first", since you looked, the release note and last step, every fact (agents,
   review request, project, feeder, tracker, notes, your gesture).

Effect on the sample: the Fix CI item opens 8 lines instead of 20 (two
sections, the facts, one row of six actions, Show more); the approval 4
instead of 9.

## Tests

`desktop/crates/app/src/tests/h2.rs`: the grid's columns and running-agent
cell; a red CI opens on its two sections, the log head only, every usable
action inline and Pass under More…, and Show more opens the rest; an
approval shows its command and Approve/Deny with no agent label or hint.
`h2_screenshots` writes the shots above to the temp dir (copied by hand).
