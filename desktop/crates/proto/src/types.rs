//! Typed shapes of the v1 methods and events the desktop app uses
//! (`src/lazyagent/protocol/schema/v1/`). Unknown fields are ignored and
//! open sets (statuses, confidence, delivery) stay strings (§4c).

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::client::ClientError;
use crate::envelope::{Event, codes};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub struct Size {
    pub rows: u16,
    pub cols: u16,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct HelloResult {
    pub protocol: u32,
    pub engine_version: String,
    pub capabilities: Vec<String>,
    pub repo_root: String,
    pub engine_id: String,
    /// Whether `shutdown` can stop it (false: it lives inside a TUI). Older
    /// engines do not say.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub detached: Option<bool>,
    /// The commit of the lazyagent source it runs (a checkout), if known.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub source_commit: Option<String>,
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct GitCounts {
    pub dirty_count: u32,
    pub ahead: u32,
    pub behind: u32,
}

/// The full status (`git_status.updated`, `get_sidebar_state.git_statuses`).
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct GitStatus {
    pub dirty_count: u32,
    pub ahead: u32,
    pub behind: u32,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub has_upstream: Option<bool>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub last_commit_subject: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Agent {
    pub agent_id: String,
    pub label: String,
    pub session_name: String,
    pub status: String,
    pub confidence: String,
    pub detail: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub session_id: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub kind: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub size: Option<Size>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub attached_clients: Option<u32>,
    /// The mode it was spawned in ("cli", "bypass", Claude's modes); absent
    /// from older engines.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub permission_mode: Option<String>,
    /// The model alias it was started with; absent: the CLI's default.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub model: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Worktree {
    pub path: String,
    pub branch: Option<String>,
    pub head: String,
    pub is_main: bool,
    pub is_bare: bool,
    pub agent_status: String,
    pub agents: Vec<Agent>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub git_status: Option<GitCounts>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct CiCheck {
    pub name: String,
    pub status: String,
    pub conclusion: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub details_url: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct PrInfo {
    pub number: i64,
    pub title: String,
    pub state: String,
    pub checks: Vec<CiCheck>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub url: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub review_decision: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub mergeable: Option<String>,
    /// The branch it merges into.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub base_ref: Option<String>,
    /// The PR's head commit, and how many reviewers were asked / reviewed
    /// (newer engines; `None` when not fetched).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub head_sha: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub review_requests: Option<u32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub reviews: Option<u32>,
}

#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
pub struct Orchestrator {
    pub agents: Vec<Agent>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SidebarState {
    pub worktrees: Vec<Worktree>,
    pub orchestrator: Orchestrator,
    pub pr_info: BTreeMap<String, Option<PrInfo>>,
    #[serde(default)]
    pub git_statuses: BTreeMap<String, GitStatus>,
    #[serde(default)]
    pub view: Option<Value>,
    pub cursor: u64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ListAgentsResult {
    pub worktree_path: String,
    pub agents: Vec<Agent>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SubscribeResult {
    pub cursor: u64,
    pub replayed: u64,
    pub truncated: bool,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct AttachResult {
    pub stream_id: u32,
    pub session_id: String,
    pub size: Size,
    /// `snapshot` or `tail`.
    pub mode: String,
    pub offset: u64,
    #[serde(default)]
    pub snapshot: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SizeOwner {
    pub session_id: String,
    pub rows: u16,
    pub cols: u16,
    pub owner: bool,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct OpenShellResult {
    pub worktree_path: String,
    pub session_id: String,
    pub size: Size,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SpawnResult {
    pub worktree_path: String,
    pub agent_id: String,
    pub status: String,
    pub cursor: u64,
    #[serde(default)]
    pub session_id: Option<String>,
    /// The model alias it runs on; absent: the CLI's default.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub model: Option<String>,
    /// The alias asked for, when it was clamped to the ceiling.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub clamped_from: Option<String>,
    /// Why the model is not the one asked for or recorded.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub model_note: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct StopResult {
    pub worktree_path: String,
    pub agent_id: String,
    pub status: String,
    /// The agent's final session notes, when they were not empty.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub notes: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct CreateWorktreeResult {
    pub path: String,
    pub branch: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub custom_command: Option<bool>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub warning: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub job_id: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RemoveWorktreeResult {
    pub removed: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub job_id: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SendInputResult {
    pub worktree_path: String,
    pub agent_id: String,
    pub status: String,
    pub status_before: String,
    pub cursor: u64,
    pub delivery: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub warnings: Option<Vec<String>>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ReadOutputResult {
    pub worktree_path: String,
    pub agent_id: String,
    pub lines: Vec<String>,
    pub total_lines: u64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ConfigView {
    pub agent_provider: String,
    pub default_branch: String,
    pub has_custom_create: bool,
    pub has_custom_remove: bool,
    /// `[agents] permission_mode` ("cli" when not set); absent from older
    /// engines.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub permission_mode: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct PrInfoResult {
    pub worktree_path: String,
    pub pr_info: Option<PrInfo>,
    pub fetched: bool,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DiffResult {
    pub worktree_path: String,
    /// With `pr`: the committed part only (what the pull request shows).
    pub diff: String,
    /// With `pr`: staged, unstaged and untracked changes.
    #[serde(default)]
    pub uncommitted: Option<String>,
    /// With `pr`: what `diff` is against (`None` when nothing could be).
    #[serde(default)]
    pub base: Option<DiffBase>,
    #[serde(default)]
    pub base_error: Option<String>,
    #[serde(default)]
    pub fetch_error: Option<String>,
}

/// `get_diff`'s base, with `pr`.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct DiffBase {
    /// The ref diffed against: `origin/<branch>` when it exists.
    #[serde(rename = "ref")]
    pub ref_: String,
    #[serde(default)]
    pub branch: Option<String>,
    /// `pr`, `default` or `override` (an open set).
    pub source: String,
    pub merge_base: String,
    #[serde(default)]
    pub pr_number: Option<i64>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RestorableAgent {
    pub id: String,
    pub worktree_path: String,
    pub agent_id: String,
    pub kind: String,
    pub provider: String,
    pub label: String,
    pub session_name: String,
    pub skip_permissions: bool,
    /// The mode a restore brings it back in; absent from older engines.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub permission_mode: Option<String>,
    pub conversation_id: Option<String>,
    pub instruction: Option<String>,
    pub started_at: f64,
    pub engine_id: Option<String>,
    pub ended_at: Option<f64>,
    /// Its session notes (proposal 0011); absent from older engines.
    #[serde(default)]
    pub notes_id: Option<String>,
    /// The model alias it ran on, which a restore starts it on again; null:
    /// the CLI's default. Absent from older engines.
    #[serde(default)]
    pub model: Option<String>,
    /// The project orchestrator it is (kind `orchestrator`) or works for
    /// (role `project_worker`), with the hierarchy on; absent otherwise.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub orch_id: Option<String>,
    /// `project_worker`: a project's long-lived worker; absent otherwise.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub role: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RestorableList {
    pub agents: Vec<RestorableAgent>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RestoredAgent {
    pub id: String,
    pub worktree_path: String,
    pub agent_id: String,
    pub session_id: String,
    pub label: String,
    pub session_name: String,
    pub kind: String,
    pub resumed: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub permission_mode: Option<String>,
    /// The model alias it was restored on; absent: the CLI's default.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub model: Option<String>,
    /// The alias asked for, when it was clamped to the ceiling.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub clamped_from: Option<String>,
    /// Why the model is not the one asked for or recorded.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub model_note: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RestoreFailure {
    pub id: String,
    pub reason: String,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Restored {
    pub restored: Vec<RestoredAgent>,
    pub failed: Vec<RestoreFailure>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DismissResult {
    pub dismissed: Vec<String>,
}

/// `notes_get`: one agent's session notes (proposal 0011).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Notes {
    pub worktree_path: String,
    pub agent_id: String,
    pub notes_id: String,
    pub rev: u64,
    /// UTF-8 bytes of `text`.
    pub size: u64,
    pub max_bytes: u64,
    /// `user`, `agent`, `orchestrator`; `None` for the untouched template.
    pub by: Option<String>,
    pub updated_at: f64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub warning: Option<String>,
    /// Markdown; sections are `## <name>` headings.
    pub text: String,
    /// `live`, `restorable`, `orphan`.
    pub state: String,
    pub kind: String,
    /// `manual`, `propose`, `free`.
    pub mode: String,
    pub conversation_id: Option<String>,
    /// The pinned first instruction.
    pub instruction: Option<String>,
    pub created_at: f64,
    pub ended_at: Option<f64>,
    /// Only the template.
    pub empty: bool,
}

/// What a notes write answers (`notes_put`, `notes_append`,
/// `notes_replace_section`, `notes_adopt`).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct NotesWritten {
    pub worktree_path: String,
    pub agent_id: String,
    pub notes_id: String,
    pub rev: u64,
    pub size: u64,
    pub max_bytes: u64,
    pub by: Option<String>,
    pub updated_at: f64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub warning: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct NotesListItem {
    pub notes_id: String,
    pub state: String,
    pub worktree_path: String,
    pub agent_id: String,
    pub kind: String,
    pub size: u64,
    pub empty: bool,
    pub by: Option<String>,
    pub updated_at: f64,
    pub ended_at: Option<f64>,
    /// When an orphan is deleted.
    pub expires_at: Option<f64>,
}

/// `notes_list`, newest first.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct NotesList {
    pub notes: Vec<NotesListItem>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct NotesDeleted {
    pub deleted: String,
}

/// The `data` of a `CONFLICT` error: the notes as they are now.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct NotesConflict {
    pub rev: u64,
    pub text: String,
}

impl NotesConflict {
    /// The current notes a stale `if_rev` was refused with; `None` for any
    /// other error (or a `CONFLICT` without its data).
    pub fn of(error: &ClientError) -> Option<NotesConflict> {
        match error {
            ClientError::Rpc(e) if e.code == codes::CONFLICT => {
                e.data.as_ref().and_then(|d| NotesConflict::deserialize(d).ok())
            }
            _ => None,
        }
    }
}

// ---------------------------------------------------------------- events

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct AgentStatusEvent {
    pub seq: u64,
    pub time: f64,
    pub worktree_path: String,
    pub agent_id: String,
    pub label: String,
    pub status: String,
    pub previous_status: String,
    pub detail: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct AgentUpdated {
    pub worktree_path: String,
    pub agent_id: String,
    pub status: String,
    pub confidence: String,
    pub detail: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct AgentSpawned {
    pub worktree_path: String,
    pub agent_id: String,
    pub session_id: String,
    pub label: String,
    pub session_name: String,
    pub kind: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub permission_mode: Option<String>,
    /// The model alias it was started with; absent: the CLI's default.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub model: Option<String>,
    /// The alias asked for, when it was clamped to the ceiling.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub clamped_from: Option<String>,
    /// Why the model is not the one asked for or recorded.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub model_note: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct AgentExited {
    pub worktree_path: String,
    pub agent_id: String,
    pub session_id: String,
    #[serde(default)]
    pub exit_code: Option<i32>,
    #[serde(default)]
    pub stopped: Option<bool>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct PrInfoUpdated {
    pub path: String,
    pub pr_info: Option<PrInfo>,
}

/// `stream.resized` and `stream.reset`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct StreamGeometry {
    pub stream_id: u32,
    #[serde(default)]
    pub session_id: Option<String>,
    pub rows: u16,
    pub cols: u16,
    pub offset: u64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct StreamClosed {
    pub stream_id: u32,
    pub session_id: String,
    pub offset: u64,
    #[serde(default)]
    pub exit_code: Option<i32>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct EngineNotice {
    pub severity: String,
    pub message: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct JobStarted {
    pub job_id: String,
    pub title: String,
    pub command: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct JobOutput {
    pub job_id: String,
    pub text: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct JobFinished {
    pub job_id: String,
    pub exit_code: Option<i32>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct EngineShutdown {
    pub reason: String,
}

/// `notes.updated`: fetch the text with `notes_get` when it is shown.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct NotesUpdated {
    pub worktree_path: String,
    pub agent_id: String,
    pub notes_id: String,
    pub rev: u64,
    pub size: u64,
    pub by: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct NotesRemoved {
    pub notes_id: String,
    pub worktree_path: String,
    pub agent_id: String,
    /// `deleted`, `orphaned`, `adopted`, `pruned`.
    pub reason: String,
}

/// `review.replied`: an agent answered a review comment (`review_reply`).
/// Also an item of `review_replies`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ReviewReplied {
    pub reply_id: String,
    pub comment_id: String,
    pub worktree_path: String,
    pub agent_id: String,
    pub text: String,
    pub at: f64,
}

/// `review_replies`: the kept answers, oldest first.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ReviewReplies {
    pub replies: Vec<ReviewReplied>,
}

/// A work item (proposal 0013): `status_list` rows and `status.updated`.
/// Open sets (zone, level, ball, priority) stay strings.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct StatusRow {
    pub key: String,
    pub repo: String,
    pub branch: Option<String>,
    pub worktree_path: Option<String>,
    pub title: String,
    pub urls: Vec<String>,
    /// `inbox` · `in_flight` · `parked` (the whole work item, feature `parked`).
    pub zone: String,
    /// `now` · `round` · `deep` (inbox rows only).
    pub level: Option<String>,
    /// `you` · `agent` · `others` · `stalled` · `done`.
    pub ball: String,
    pub priority: String,
    pub state: String,
    pub rule: i64,
    pub blocks_agent: bool,
    pub needs_you: Option<NeedsYou>,
    pub agents: Vec<RowAgent>,
    pub pr: Option<RowPr>,
    pub note: Option<RowNote>,
    /// The user's label, park or close (feature `gestures`).
    pub gesture: Option<Value>,
    /// Older engines (before Pass to orchestrator) do not send it.
    #[serde(default)]
    pub claim: Option<Claim>,
    /// The issue-tracker task the branch links to (optional adapters).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub tracker: Option<RowTracker>,
    pub stale: bool,
    pub changed_at: f64,
    pub fingerprint: String,
    /// `quick` · `deep` for inbox rows (feature `gestures`; older engines
    /// do not send it, nor the two below).
    #[serde(default)]
    pub class: Option<String>,
    /// The user's last look at the row (`status_seen`).
    #[serde(default)]
    pub seen_at: Option<f64>,
    /// Its latest timeline entry (`status_timeline`).
    #[serde(default)]
    pub last_event_at: Option<f64>,
    /// `orchestrator` while a routed question waits on it, `user` for inbox
    /// rows, else null (feature `first_responder`; older engines: absent).
    #[serde(default)]
    pub holder: Option<String>,
    /// The orchestrator's own hold (feature `holds`; older engines: absent).
    #[serde(default)]
    pub hold: Option<Hold>,
    /// An inbox item delegated to the branch's agent (feature `delegation`).
    #[serde(default)]
    pub delegation: Option<Delegation>,
    /// A hint for the user, e.g. "close PR #12: its head is in develop".
    #[serde(default)]
    pub suggestion: Option<String>,
    /// Why auto-delegation left the row's red CI alone: "auto-delegation
    /// skipped: eval-suite is on the skip list" (I4g; absent otherwise).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub auto_delegate: Option<String>,
    /// The user's approval of the PR reached no agent, and none will hear it
    /// unless they act (absent otherwise).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub approval_unheard: Option<ApprovalUnheard>,
    /// The linked feeder work item's project (feature `work_items`; absent
    /// when no feeder item is linked, and on older engines).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub project: Option<RowProject>,
    /// Its dependencies (URLs).
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub depends_on: Vec<String>,
    /// Of those, the ones still open or in review: "waits on <title>".
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub waits_on: Vec<WaitsOn>,
    /// The feeder's work item (`work_items_upsert`) the branch links to.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub feeder: Option<Value>,
    /// The last real activity there (a commit, notes, a report, a step by
    /// someone other than the engine): stalled rows age from it (I4e).
    #[serde(default)]
    pub activity_at: Option<f64>,
    /// The item's newest timeline entry that is not a ball or state change.
    #[serde(default)]
    pub last_step: Option<LastStep>,
    /// `status_list {fields}` only (feature `rules`, R6 reads them): the
    /// catalog rule's id, the line's verb and primary action.
    #[serde(default)]
    pub rule_id: Option<String>,
    #[serde(default)]
    pub verb: Option<String>,
    #[serde(default)]
    pub action: Option<String>,
    /// `status_list {fields}` only (feature `ci_tests`, R4): `CI red ·
    /// unrelated (base also red: 2 tests)` while every failing check is
    /// unrelated to the branch.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub ci_note: Option<String>,
    /// `status_list {fields}` only (feature `item_capabilities`, I4h): the
    /// top item can go to the branch's agent; the orchestrator can act on
    /// something on the row (one of its items, else its rule).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub delegable: Option<bool>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub passable: Option<bool>,
    /// `status_list {fields}` only (feature `delegate_all`, I4i): the items
    /// Delegate sends to the branch's agent, in one letter.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub delegates: Option<Vec<String>>,
    /// `status_list {fields}` only (feature `owner_approve`, R3d): Approve
    /// (⇧A) applies, at this head.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub approvable: Option<Approvable>,
    /// `status_list {fields}` only (feature `row_fields_events`, I4j): what
    /// to review on an approvable line that counts commits.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub review_commits: Option<ReviewCommits>,
    /// Stale rows only (I4f): the worktree's uncommitted files, once git
    /// status is known.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub dirty: Option<u32>,
    /// A teammate's open PR that asks the user for a review (feature
    /// `review_requests`): the row may have no worktree.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub review_request: Option<ReviewRequest>,
    /// The orchestrator that owns the work item (feature `hierarchy`,
    /// proposal 0015): on every row with `[hierarchy] enabled`, else absent.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub owner: Option<RowOwner>,
    /// The item's open brief climbed to the user through a project or part
    /// orchestrator (feature `hierarchy`, phase H5); absent otherwise.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub escalated: Option<RowEscalated>,
    /// The agent's summary of its work (feature `owner_review`); absent
    /// while it reported none.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub summary: Option<WorkSummary>,
    /// The reviewer agent on the PR and its verdict (feature
    /// `owner_review`); absent when there is nothing to say.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub risk_review: Option<RiskReview>,
}

/// What the branch's agent says it did (`status_report summary`).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct WorkSummary {
    /// Markdown.
    pub text: String,
    #[serde(default)]
    pub artifact_url: Option<String>,
    #[serde(default)]
    pub agent: Option<String>,
    #[serde(default)]
    pub at: f64,
}

/// A row's `risk_review`: how far the reviewer agent is on the PR's head.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RiskReview {
    /// `waiting` · `running` · `verdict` · `stale` · `failed`.
    pub state: String,
    /// That state for people.
    #[serde(default)]
    pub text: String,
    /// The reviewer, while it runs.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub agent_id: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub started_at: Option<f64>,
    /// The newest verdict; `stale` when it is of an older head.
    #[serde(default)]
    pub verdict: Option<RiskVerdict>,
    /// The user may take it as seen (`owner_seen`): an `AUTO_OK` of the
    /// current head, with a summary, not approved yet.
    #[serde(default)]
    pub seen_ok: bool,
    /// The whole verdict (`rules_explain` only).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub record: Option<RiskRecord>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RiskVerdict {
    pub id: String,
    /// `AUTO_OK` · `FOCUSED` · `FULL` · `NOT_READY`.
    pub verdict: String,
    #[serde(default)]
    pub reason: String,
    pub sha: String,
    #[serde(default)]
    pub at: f64,
    #[serde(default)]
    pub stale: bool,
    /// How many of each the record holds.
    #[serde(default)]
    pub critical_paths: u32,
    #[serde(default)]
    pub questions: u32,
    #[serde(default)]
    pub overrides: Vec<StageOverride>,
    /// `file://`: the engine's copy of the page the reviewer attached.
    #[serde(default)]
    pub page_url: Option<String>,
    /// A delta review: only the commits after this one were reviewed.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub since: Option<String>,
    /// What `since` is: `approval` (the user's) · `verdict` (the previous).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub since_kind: Option<String>,
}

/// A verdict in full, as the engine keeps it.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RiskRecord {
    pub id: String,
    #[serde(default)]
    pub critical_paths: Vec<CriticalPath>,
    #[serde(default)]
    pub questions: Vec<ReviewQuestion>,
    /// What a `NOT_READY` waits for.
    #[serde(default)]
    pub missing: Vec<String>,
    /// The rest as sent (gates, ceiling, model, reviewer, …).
    #[serde(flatten)]
    pub extra: serde_json::Map<String, Value>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct CriticalPath {
    pub path: String,
    /// `10-40`, or empty: the whole file.
    #[serde(default)]
    pub lines: String,
    #[serde(default)]
    pub gate: String,
    /// What to look at there.
    #[serde(default)]
    pub check: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ReviewQuestion {
    pub id: String,
    #[serde(default)]
    pub file_line: String,
    pub text: String,
    /// The PR's author (the agent) can clear it without the user.
    #[serde(default)]
    pub author_clearable: bool,
}

/// One of the team's own checks this earlier stage judged by another value.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct StageOverride {
    pub check: String,
    #[serde(default)]
    pub team_value: String,
    #[serde(default)]
    pub stage_value: String,
}

/// Who escalated a row's brief to the user (`status_row.escalated`).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RowEscalated {
    /// The orchestrator that escalated it first.
    pub by: String,
    /// Every hop it climbed, owner first.
    #[serde(default)]
    pub via: Vec<String>,
}

/// One orchestrator on Home's strip (`status_list.orchestrators`, feature
/// `hierarchy`, phase H5).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct OrchestratorLine {
    pub id: String,
    /// `main` · `project` · `part`.
    pub level: String,
    pub title: String,
    pub path: Vec<String>,
    /// Its session runs.
    pub alive: bool,
    #[serde(default)]
    pub report: Option<OrchestratorReport>,
    /// Its passes and holds in force.
    #[serde(default)]
    pub holds: Vec<OrchestratorHeld>,
    /// The briefs it answered today.
    #[serde(default)]
    pub today: u32,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct OrchestratorHeld {
    pub key: String,
    pub kind: String,
    #[serde(default)]
    pub note: String,
    pub until: f64,
}

/// A row's owner orchestrator (`status_row.owner`).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RowOwner {
    pub id: String,
    /// `main` · `project` · `part`.
    pub level: String,
    pub title: String,
    /// Short names from the project down: `[]` for main.
    pub path: Vec<String>,
}

/// `orchestrator_create` (feature `hierarchy`, phase H2): a project
/// orchestrator, its folder, session, worktree and worker.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct OrchestratorCreated {
    pub orchestrator: OrchestratorRecord,
    pub folder: String,
    /// None only for a part run as a subagent (H6, experimental).
    pub session: Option<OrchestratorSession>,
    /// A part with `part_mode = "subagent"` (H6, experimental).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub subagent: Option<PartSubagent>,
    /// The integration worktree (real project) or the worker's (pseudo).
    pub worktree: Option<ProjectWorktree>,
    /// The long-lived project worker; None when it has none.
    pub worker: Option<ProjectWorker>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub worker_error: Option<String>,
    /// Params accepted but not applied (none since H2b applies `limits`).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub ignored: Option<Vec<String>>,
}

/// `hierarchy_move` (feature `hierarchy`, phase H4): what a move did, or
/// would do (`dry_run`).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct HierarchyMoved {
    /// The work item key, or `orch:<id>`.
    pub what: String,
    /// `item` · `part` · `project`.
    pub kind: String,
    pub from: String,
    pub to: String,
    pub dry_run: bool,
    pub noop: bool,
    pub rerouted: Vec<MoveRerouted>,
    pub holds_ended: Vec<MoveHoldEnded>,
    pub base_mismatch: Option<BaseMismatch>,
    pub retarget: Option<MoveRetarget>,
    pub open_briefs: Vec<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub subtree: Option<Vec<String>>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub folder: Option<String>,
}

/// `orchestrator_retire` (feature `hierarchy`): what retiring a project or
/// a part did, or would do (`dry_run`).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct OrchestratorRetired {
    pub id: String,
    pub level: String,
    pub title: String,
    /// `retired` · `proposed` (main's token) · `already_retired`.
    pub outcome: String,
    pub dry_run: bool,
    pub items_to: Option<String>,
    /// Its parts, then itself.
    pub retired: Vec<String>,
    pub items: Vec<RetiredItem>,
    pub closed_items: u32,
    pub rerouted: Vec<RetiredBrief>,
    pub open_briefs: Vec<String>,
    /// What it and its parts asked the user themselves: closed with it.
    #[serde(default)]
    pub own_briefs: Vec<String>,
    pub holds_ended: Vec<RetiredHold>,
    pub passes: Vec<String>,
    pub sessions: Vec<RetiredSession>,
    pub workers: Vec<RetiredWorker>,
    pub folder: Option<String>,
    pub worker_path: Option<String>,
    pub decision_id: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RetiredItem {
    pub key: String,
    pub from: String,
    pub base_mismatch: Option<BaseMismatch>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RetiredBrief {
    pub id: String,
    pub key: String,
    pub from: String,
    /// None: the user's.
    pub to: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RetiredHold {
    pub key: String,
    pub holder: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RetiredSession {
    pub id: String,
    pub running: bool,
    pub restorable: u32,
    pub subagent: bool,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RetiredWorker {
    pub key: String,
    pub worktree_path: String,
    pub agent_id: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct MoveRerouted {
    pub id: String,
    pub from: String,
    /// None: the user's now (or not known yet, on a dry run).
    pub to: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct MoveHoldEnded {
    pub holder: String,
}

/// The item's open PR targets `base`; the new owner's items target `want`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct BaseMismatch {
    pub pr: u64,
    pub base: String,
    pub want: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub url: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct MoveRetarget {
    /// The orchestrator asked, or `user`.
    pub sent_to: String,
    pub text: String,
}

/// `hierarchy.changed`: an orchestrator created or moved, or an item moved;
/// the app reads `orchestrator_list` again.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct HierarchyChanged {
    /// `created` · `moved` · `item_moved` · `retired`.
    pub change: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub id: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub key: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub from: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub to: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub by: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub at: Option<f64>,
}

/// An orchestrator record: `OrchestratorNode` without counts and children.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct OrchestratorRecord {
    pub id: String,
    pub level: String,
    pub parent: Option<String>,
    pub title: String,
    pub kind: String,
    #[serde(default)]
    pub epic: Option<String>,
    #[serde(default)]
    pub base_branch: Option<String>,
    #[serde(default)]
    pub folder: Option<String>,
    #[serde(default)]
    pub model: Option<String>,
    #[serde(default)]
    pub created_by: String,
    #[serde(default)]
    pub created_at: f64,
    pub state: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub small_changes: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub worker_path: Option<String>,
    /// `subagent`: a part run inside its project's session (H6).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub mode: Option<String>,
    /// A project's colour: an index into the palette (H8); absent for main
    /// and parts.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub color: Option<u8>,
    pub r#ref: String,
    pub path: Vec<String>,
}

/// A part's Claude subagent file in its project's folder (H6, experimental).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct PartSubagent {
    pub name: String,
    pub path: String,
    pub experimental: bool,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct OrchestratorSession {
    /// Its registry key, `__orch__:<id>`.
    pub key: String,
    pub agent_id: String,
    pub session_name: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub model: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ProjectWorktree {
    pub path: String,
    pub branch: String,
    /// `integration` · `worker`.
    pub role: String,
    pub created: bool,
    pub key: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ProjectWorker {
    pub worktree_path: String,
    pub agent_id: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub model: Option<String>,
}

/// `orchestrator_list` (feature `hierarchy`): the orchestrator tree.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct OrchestratorList {
    pub enabled: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub limits: Option<HierarchyLimits>,
    /// `orch:main`; None while the hierarchy is off.
    pub root: Option<OrchestratorNode>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct HierarchyLimits {
    pub max_projects: u32,
    pub max_parts_per_project: u32,
    /// Each project's share of the spawn caps (`[hierarchy.shares]`, phase
    /// H2b); a project's `limits` only lower it.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub shares: Option<HierarchyShares>,
}

/// `[hierarchy.shares]`: a project's caps (0: off).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct HierarchyShares {
    pub max_concurrent_agents: u32,
    pub max_spawns_per_day: u32,
}

/// One orchestrator in `orchestrator_list`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct OrchestratorNode {
    pub id: String,
    /// `main` · `project` · `part`.
    pub level: String,
    pub parent: Option<String>,
    pub title: String,
    /// `project` (real) · `pseudo`.
    pub kind: String,
    #[serde(default)]
    pub epic: Option<String>,
    #[serde(default)]
    pub base_branch: Option<String>,
    #[serde(default)]
    pub folder: Option<String>,
    #[serde(default)]
    pub model: Option<String>,
    #[serde(default)]
    pub created_by: String,
    #[serde(default)]
    pub created_at: f64,
    /// `active` · `paused` · `retired`.
    pub state: String,
    /// A real project's `commit` · `pr` mode at creation; absent when unset.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub small_changes: Option<String>,
    /// The worktree of the project's long-lived worker; absent when none.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub worker_path: Option<String>,
    /// `subagent`: a part run inside its project's session (H6,
    /// experimental); absent for a session.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub mode: Option<String>,
    /// A project's colour: an index into the palette (H8); absent for main,
    /// parts and older engines (the hue from the id then).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub color: Option<u8>,
    /// `orch:<id>`.
    pub r#ref: String,
    pub path: Vec<String>,
    /// Its session's agents (`__orch__:<id>`, H8): its terminal. Empty for
    /// main (get_sidebar_state has them) and a part run as a subagent.
    #[serde(default)]
    pub agents: Vec<Agent>,
    /// The items it owns itself.
    pub counts: OrchestratorCounts,
    /// Its whole subtree.
    pub total: OrchestratorCounts,
    pub children: Vec<OrchestratorNode>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct OrchestratorCounts {
    pub worktrees: u32,
    pub running_agents: u32,
    pub open_briefs: u32,
    /// Items whose PR has red CI or a conflict (phase H2b).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub red: Option<u32>,
    pub balls: OrchestratorBalls,
    /// The most urgent ball among its items; None: none.
    pub ball: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct OrchestratorBalls {
    pub you: u32,
    pub stalled: u32,
    pub agent: u32,
    pub others: u32,
}

/// An open request for the user's review (`status_row.review_request`).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ReviewRequest {
    pub number: i64,
    pub title: String,
    pub url: String,
    /// The PR author's login.
    pub author: String,
    /// When it was asked (else the PR's last update).
    pub requested_at: f64,
    /// The team it came through; None when the user was asked directly.
    #[serde(default)]
    pub team: Option<String>,
}

/// A feeder's project (`work_items_upsert {project}`).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RowProject {
    pub id: String,
    pub title: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub policy: Option<Value>,
}

/// An open dependency of a work item.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct WaitsOn {
    pub url: String,
    pub title: String,
    /// `open` · `review` (its row has an open PR).
    pub state: String,
}

/// The orchestrator holds a work item itself while it verifies or waits.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Hold {
    pub key: String,
    pub holder: String,
    pub at: f64,
    pub until: f64,
    pub by: String,
    pub note: String,
    /// The engine's hold on the orchestrator's worker's finished work.
    pub auto: bool,
}

/// The inbox items the user handed to the branch's agent.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Delegation {
    pub agent: String,
    pub item: String,
    pub occurrence: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub kind: Option<String>,
    pub fact: String,
    pub at: f64,
    pub by: String,
    /// `on_it` · `returned`.
    pub phase: String,
    #[serde(default)]
    pub sent_at: Option<f64>,
    #[serde(default)]
    pub ran: bool,
    #[serde(default)]
    pub state: String,
    /// Feature `delegate_all` (I4i): every item, in the order the agent
    /// got them; empty from older engines (`item` alone).
    #[serde(default)]
    pub items: Vec<DelegatedItem>,
    /// Why a letter waits ("waiting for a1 to be free (possibly hanged)");
    /// empty once every letter reached the agent.
    #[serde(default)]
    pub held: String,
    #[serde(default)]
    pub held_since: Option<f64>,
}

/// One item of a [`Delegation`].
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DelegatedItem {
    pub id: String,
    #[serde(default)]
    pub kind: String,
    #[serde(default)]
    pub fact: String,
    #[serde(default)]
    pub sent_at: Option<f64>,
}

/// A row's tracker task: read-only, the last good value when `stale`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RowTracker {
    pub adapter: String,
    pub key: String,
    pub url: String,
    pub status: String,
    /// The mapped text, else the raw status.
    pub state: String,
    pub at: f64,
    pub stale: bool,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct NeedsYou {
    pub count: u32,
    /// The top actionable's id.
    pub top: String,
    /// Every open item, top first (I4f engines; older ones: absent): a deep
    /// item under a quicker top one shows in To sit down with.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub items: Vec<NeedsYouItem>,
}

/// One open inbox item of a row (`needs_you.items`).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct NeedsYouItem {
    pub id: String,
    pub kind: String,
    /// `now` · `round` · `deep`.
    pub level: String,
    pub state: String,
    pub since: f64,
    /// A `rule` item's own verb (a user rule's Review); absent for the
    /// other kinds and on older engines.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub verb: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RowAgent {
    pub id: String,
    pub status: String,
    pub since: f64,
    /// The model alias it was started with; absent: the CLI's default.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub model: Option<String>,
    /// `orchestrator` for its workers (newer engines).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub spawned_by: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RowPr {
    pub number: u64,
    pub state: String,
    /// GitHub's review decision: `REVIEW_REQUIRED` · `APPROVED` ·
    /// `CHANGES_REQUESTED` · empty.
    pub review: String,
    /// A draft (false on older engines).
    #[serde(default)]
    pub draft: bool,
    /// `green` · `red` · `running` · `none`.
    pub ci: String,
    pub mergeable: String,
}

/// The agent's own word on the row: a notes bullet, later a report.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RowNote {
    pub text: String,
    pub by: String,
    pub at: f64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub agent_id: Option<String>,
}

/// A work item passed to the orchestrator until a time (feature `claims`).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Claim {
    pub key: String,
    pub holder: String,
    pub at: f64,
    pub until: f64,
    pub by: String,
    pub allowed: Vec<String>,
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct StatusCounts {
    pub now: u32,
    pub round: u32,
    pub in_flight: u32,
    pub done: u32,
    pub stale: u32,
    pub not_started: u32,
    /// "To sit down with" rows, and `[inbox] deep_max` (older engines: 0).
    #[serde(default)]
    pub deep: u32,
    #[serde(default)]
    pub deep_max: u32,
    /// The orchestrator's actions today, and how many the user reverted
    /// (feature `first_responder`).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub auto_actions: Option<u32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub auto_reverted: Option<u32>,
    /// Parked work items, and those whose items still need the user
    /// (feature `parked`).
    #[serde(default)]
    pub parked: u32,
    #[serde(default)]
    pub parked_needs_you: u32,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct StatusList {
    pub rows: Vec<StatusRow>,
    pub counts: StatusCounts,
    pub generated_at: f64,
    /// Whether the user counts as present (feature `first_responder`).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub presence: Option<Presence>,
    /// What `counts.not_started` counts (feature `work_items`, when a
    /// feeder has items).
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub not_started_items: Vec<Value>,
    /// The orchestrator's report and queue (I4e; older engines: absent).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub orchestrator: Option<OrchestratorStatus>,
    /// Every active orchestrator, for Home's strip (feature `hierarchy`,
    /// H5): only with `[hierarchy] enabled`.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub orchestrators: Vec<OrchestratorLine>,
    /// Whether GitHub answers (feature `github_health`; older engines: absent).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub github: Option<GithubHealth>,
}

/// `status_list.github` and the `github.updated` event (feature
/// `github_health`): while gh fails, the engine retries with backoff and the
/// rows keep their last PR data, `pr_data_at` old.
#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
pub struct GithubHealth {
    pub available: bool,
    /// `Some(false)`: gh is not installed.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub installed: Option<bool>,
    /// When the outage began.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub since: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub error: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub retry_at: Option<f64>,
    /// When a PR poll last answered.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub pr_data_at: Option<f64>,
}

/// A row's last real step (`status_row.last_step`).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct LastStep {
    pub at: f64,
    pub kind: String,
    pub actor: String,
    pub text: String,
}

/// `status_list.orchestrator` (I4e): what it says it is doing, and the
/// items it holds or was passed.
#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
pub struct OrchestratorStatus {
    pub alive: bool,
    #[serde(default)]
    pub report: Option<OrchestratorReport>,
    #[serde(default)]
    pub queue: Vec<OrchestratorQueued>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct OrchestratorReport {
    pub note: String,
    pub at: f64,
}

/// A pass (`pass`) or a hold (`hold`) in force.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct OrchestratorQueued {
    pub key: String,
    pub kind: String,
    #[serde(default)]
    pub note: Option<String>,
    pub until: f64,
    #[serde(default)]
    pub by: Option<String>,
    #[serde(default)]
    pub auto: bool,
}

/// One of the orchestrator's actions (`orchestrator_actions`).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct OrchestratorAction {
    pub key: String,
    pub at: f64,
    pub kind: String,
    #[serde(default)]
    pub action: Option<String>,
    pub text: String,
    #[serde(default)]
    pub reason: Option<String>,
    #[serde(default)]
    pub mandate: Option<String>,
    #[serde(default)]
    pub decision_id: Option<String>,
    #[serde(default)]
    pub revertible: bool,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct OrchestratorActions {
    pub actions: Vec<OrchestratorAction>,
}

/// `mode` is the Home toggle (`auto` · `present` · `away`); `effective`
/// what the engine applies.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Presence {
    #[serde(default)]
    pub mode: Option<String>,
    pub effective: String,
    /// When `effective` last changed.
    #[serde(default)]
    pub since: Option<f64>,
}

/// `presence_report` / `presence_set`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct PresenceResult {
    pub presence: Presence,
}

/// A fact on a work item's timeline (`status_timeline`, `status.timeline`).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct TimelineEntry {
    pub at: f64,
    pub kind: String,
    /// `user`, `agent:<id>`, `orchestrator` or `engine`.
    pub actor: String,
    pub text: String,
    #[serde(default, rename = "ref", skip_serializing_if = "Option::is_none")]
    pub reference: Option<String>,
    /// Said again by the same actor (feature `delegate_all`): how many times.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub count: Option<u32>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct StatusTimeline {
    pub key: String,
    pub since: Option<f64>,
    pub seen_at: Option<f64>,
    pub entries: Vec<TimelineEntry>,
}

/// `status.timeline`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct TimelineAdded {
    pub key: String,
    pub entry: TimelineEntry,
}

/// `status_seen`: the client's marks, `*` for "all seen".
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct StatusSeen {
    pub client: String,
    pub seen: BTreeMap<String, f64>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DecisionOption {
    pub key: String,
    pub label: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub consequence: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Brief {
    pub question: String,
    pub options: Vec<DecisionOption>,
    pub recommendation: Option<String>,
    pub tried: String,
    /// Open shapes (diff, log, file, notes, url): the decision view's (I5).
    pub evidence: Vec<Value>,
    pub reversible: Option<String>,
    pub impact_if_wrong: String,
}

/// A decision brief (feature `decisions`); the orchestrator's answer and
/// whether it can be reverted come with `first_responder`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Decision {
    pub id: String,
    pub key: String,
    pub worktree_path: String,
    pub agent: String,
    pub holder: String,
    pub replaces: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub superseded_by: Option<String>,
    pub state: String,
    pub valid: bool,
    pub class: String,
    pub blocking: bool,
    pub brief: Brief,
    pub invalid: Vec<String>,
    pub problems: Vec<String>,
    pub sha: Option<String>,
    pub created_at: f64,
    pub closed_at: Option<f64>,
    /// `{choice, reason?, comment?}` once answered.
    pub answer: Option<Value>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub answered_by: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub revertible: Option<bool>,
    /// `question` (a routed plain question) · `auto_delegate` (the
    /// engine's) · `retire` (main proposes to retire a project) ·
    /// `orchestrator` (one asks for itself); absent for an agent's brief.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub source: Option<String>,
    /// `orchestrator`: who asks (`main` or its id).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub orch: Option<String>,
    /// `orchestrator`: the worktree its evidence is read in.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub evidence_path: Option<String>,
    /// `{at, mandate}`: when it went to the orchestrator first.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub routed: Option<Value>,
    /// `{by, note, suggestion, at}`: handed to the user ("orchestrator
    /// suggests B", "orchestrator did not answer").
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub escalation: Option<Value>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub capped: Option<String>,
    /// What Revert runs.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub inverse: Option<Value>,
    /// `{at, choice, comment, results}` once the user reverted it.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub reverted: Option<Value>,
    /// The last Explain this on it (feature `decision_view`).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub explain: Option<DecisionExplain>,
    /// The last Request a new brief on it (feature `decision_view`).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub rebrief: Option<DecisionExplain>,
}

impl Decision {
    fn answer_field(&self, name: &str) -> Option<&str> {
        self.answer.as_ref()?.get(name)?.as_str()
    }

    pub fn choice(&self) -> Option<&str> {
        self.answer_field("choice")
    }

    pub fn reason(&self) -> Option<&str> {
        self.answer_field("reason")
    }
}

/// An Explain this or Request a new brief, and its answer (feature
/// `decision_view`): who was asked (`route`: owner · restore ·
/// orchestrator), and the reply with who wrote it (`by`).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DecisionExplain {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub target: Option<String>,
    pub id: Option<String>,
    pub key: String,
    /// `explain` · `rebrief`.
    pub kind: String,
    pub route: String,
    pub to: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub agent: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub worktree_path: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub question: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub note: Option<String>,
    /// `asked` · `answered`.
    pub state: String,
    pub asked_at: f64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub sent_at: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub text: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub by: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub answered_at: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub truncated: Option<bool>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub replaced_by: Option<String>,
}

/// `decision_explain_request` / `decision_rebrief_request` /
/// `decision_explain`; `decision.explain`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DecisionExplainResult {
    pub explain: DecisionExplain,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub message: Option<String>,
}

/// `decision_evidence`: one piece of a brief's evidence as text.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DecisionEvidence {
    pub id: String,
    pub index: u32,
    pub kind: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub start: Option<u32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub text: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub total: Option<u32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub note: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub url: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub error: Option<String>,
}

/// `decision_get`; `decision.created` / `.answered` / `.resolved`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DecisionResult {
    pub decision: Decision,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DecisionsList {
    pub decisions: Vec<Decision>,
}

/// `inbox_config_get` / `inbox_config_set` (feature `first_responder`).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct InboxConfig {
    #[serde(default)]
    pub repo: Option<String>,
    #[serde(default)]
    pub auto_delegate: Vec<String>,
    #[serde(default)]
    pub auto_delegate_target: Option<String>,
    /// Failing checks auto-delegation leaves alone (names or globs; I4g).
    #[serde(default)]
    pub auto_delegate_skip_checks: Vec<String>,
}

/// `settings_get` / `settings_set` (feature `settings`): the Settings
/// page's settings as each file has them, and the ones in force.
#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
pub struct Settings {
    #[serde(default)]
    pub repo: String,
    #[serde(default)]
    pub files: SettingFiles,
    #[serde(default)]
    pub settings: Vec<Setting>,
}

impl Settings {
    pub fn get(&self, key: &str) -> Option<&Setting> {
        self.settings.iter().find(|s| s.key == key)
    }
}

/// Where each scope's settings live.
#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
pub struct SettingFiles {
    #[serde(default)]
    pub global: String,
    #[serde(default)]
    pub repo: String,
}

/// One setting: `value` is the one in force, from `source` (repo, global
/// or default); `global` / `repo` are what each file sets (None: nothing).
/// `kind` "choice" takes one of `choices`; "int" a whole number of at
/// least `min`.
#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
pub struct Setting {
    pub key: String,
    #[serde(rename = "type", default = "choice_kind")]
    pub kind: String,
    pub value: SettingValue,
    pub source: String,
    #[serde(default)]
    pub global: Option<SettingValue>,
    #[serde(default)]
    pub repo: Option<SettingValue>,
    #[serde(default)]
    pub default: SettingValue,
    #[serde(default)]
    pub choices: Vec<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub min: Option<i64>,
}

fn choice_kind() -> String {
    "choice".into()
}

/// A setting's value: a choice's string or an int setting's number.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(untagged)]
pub enum SettingValue {
    Int(i64),
    Text(String),
}

impl Default for SettingValue {
    fn default() -> Self {
        SettingValue::Text(String::new())
    }
}

impl std::fmt::Display for SettingValue {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            SettingValue::Int(n) => write!(f, "{n}"),
            SettingValue::Text(s) => f.write_str(s),
        }
    }
}

/// `status_gesture`: the claim made (none after `clear`) and the row now.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct StatusGestureResult {
    pub key: String,
    pub claim: Option<Claim>,
    /// The row's gesture now (feature `gestures`).
    #[serde(default)]
    pub gesture: Option<Value>,
    /// `keep_for_me` holds (feature `first_responder`).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub kept: Option<bool>,
    pub row: Option<StatusRow>,
    /// `delegate` to the branch's agent (feature `delegation`).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub delegation: Option<Delegation>,
    /// The agents a close with `stop_agents` stopped (I4e).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub stopped: Option<Vec<String>>,
    /// An undone delegation's line had already reached the agent (I4e).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub delegation_sent: Option<bool>,
    /// What `kind: "undo"` took back: park, delegate or pass (I4e).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub undone: Option<String>,
}

/// An inbox item (feature `actionables`).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Actionable {
    pub id: String,
    pub occurrence: String,
    /// `approval`, `question`, `ci`, … (an open set).
    pub kind: String,
    pub level: String,
    pub title: String,
    pub label: String,
    pub detail: String,
    pub state: String,
    pub work_item: Option<String>,
    pub worktree_path: Option<String>,
    pub agent_id: Option<String>,
    pub pr: Option<ActionablePr>,
    pub job_id: Option<String>,
    pub exit_code: Option<i64>,
    pub blocks_agent: bool,
    pub priority: String,
    pub since: f64,
    pub park: Option<Value>,
    /// `quick` · `deep` (feature `gestures`; older engines: absent).
    #[serde(default)]
    pub class: Option<String>,
    /// A `decision` item's brief (feature `decisions`).
    #[serde(default)]
    pub decision_id: Option<String>,
    /// A `ci` / `ci_failed` item's red run on the branch's head (feature
    /// `actions`).
    #[serde(default)]
    pub run: Option<CiRun>,
    /// A `rule` item's rule and verb (feature `rules`: the built-in Merge,
    /// a user rule with ball you).
    #[serde(default)]
    pub rule_id: Option<String>,
    #[serde(default)]
    pub verb: Option<String>,
    /// An `attestation_confirm` item's attestation (feature `ci_attest`).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub attestation: Option<Attestation>,
    /// An orchestrator's own item (its session's dialog, its brief), on no
    /// work item: that orchestrator (feature `hierarchy`).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub owner: Option<RowOwner>,
    /// The branch's agent can resolve it (Delegate, d) / the orchestrator can
    /// act on it (Pass, ⇧O): the catalog's (feature `item_capabilities`,
    /// I4h). Older engines: absent.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub delegable: Option<bool>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub passable: Option<bool>,
}

/// Where Home offers Approve (feature `owner_approve`, R3d): the user's own
/// open PR under their review, at the head the line shows.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Approvable {
    pub sha: String,
    #[serde(default)]
    pub pr: i64,
    /// The user's approval is of this head already.
    #[serde(default)]
    pub approved: bool,
}

/// What the owner must review (`status_row.review_commits`, I4j): the
/// commits after the approval, the last ready event, or the PR's own.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ReviewCommits {
    /// `approval` · `ready` · `opened`.
    pub since: String,
    /// The approved or ready commit; the base branch for `opened`.
    pub from: String,
    pub head: String,
    /// The commits counted (base merges left out).
    pub count: u32,
    #[serde(default)]
    pub base_merges: u32,
    /// Newest first, capped (`more` were cut).
    #[serde(default)]
    pub commits: Vec<ReviewCommit>,
    #[serde(default)]
    pub more: u32,
    #[serde(default)]
    pub compare_url: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ReviewCommit {
    pub sha: String,
    #[serde(default)]
    pub subject: String,
    #[serde(default)]
    pub author: String,
    #[serde(default)]
    pub date: String,
    /// A merge of the base that is not counted: why (`clean base merge`).
    #[serde(default)]
    pub base_merge: Option<String>,
}

/// The user's approval of a PR head, kept by lazyagent (never on GitHub;
/// feature `owner_approve`, R3d).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct OwnerApproval {
    pub key: String,
    pub sha: String,
    #[serde(default)]
    pub at: f64,
    /// `home` · `agent` · `cli`.
    #[serde(default)]
    pub source: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub pr: Option<i64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub note: Option<String>,
    /// `head` · `counted` · `lost` · `pending`.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub state: Option<String>,
    /// `you approved abc1234 (home): 1 commit since`.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub text: Option<String>,
    /// Where its delivery to the branch's agent stands (home and cli).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub delivery: Option<ApprovalDelivery>,
    /// The rest as sent (branch, agent_id, after, merges, …).
    #[serde(flatten)]
    pub extra: serde_json::Map<String, Value>,
}

/// An approval no agent will hear: `sha` is the approved commit, `text`
/// says why.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ApprovalUnheard {
    pub sha: String,
    pub text: String,
}

/// An approval on its way to the branch's agent.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ApprovalDelivery {
    /// `waiting` · `gone` · `sent` · `none` · `moved` · `closed` · `off`.
    pub state: String,
    pub agent_id: Option<String>,
    pub at: Option<f64>,
    /// `agent a1 gets it when its turn is over`.
    pub text: String,
}

/// An agent's (or the orchestrator's) claim that a nondeterministic check's
/// red is not the branch's, with its evidence (proposal 0014 R5, feature
/// `ci_attest`).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Attestation {
    pub id: String,
    #[serde(default)]
    pub key: String,
    #[serde(default)]
    pub check: String,
    /// The job's name without matrix values: `eval-suite`.
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub sha: String,
    /// `agent a2`, `the orchestrator`.
    #[serde(default)]
    pub actor_text: String,
    /// `pending` · `accepted` · `rejected` · `expired` · `revoked` ·
    /// `recorded` (the check is not accepted by config: no effect).
    #[serde(default)]
    pub state: String,
    #[serde(default)]
    pub at: f64,
    /// `base 5 runs 71-78 %, branch 3 runs (2 local) 74-76 %`.
    #[serde(default)]
    pub text: String,
    /// `drop 0 points vs max 5: within the base's range`.
    #[serde(default)]
    pub range_text: String,
    #[serde(default)]
    pub confirmed_by: Option<String>,
    #[serde(default)]
    pub comment: Option<String>,
    /// Why it ended: `head moved`, `rejected by the user`, ….
    #[serde(default)]
    pub ended: Option<String>,
    /// `{verdict, reason, method, base_runs, own_runs, range}`.
    #[serde(default)]
    pub evidence: Value,
    /// The rest as sent (branch, checks, point, actor, expires_at, …).
    #[serde(flatten)]
    pub extra: serde_json::Map<String, Value>,
}

impl Attestation {
    /// Still standing: Why? offers Revoke.
    pub fn standing(&self) -> bool {
        matches!(self.state.as_str(), "pending" | "accepted" | "recorded")
    }
}

/// A GitHub Actions run that went red on a branch's head (feature `actions`).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct CiRun {
    pub id: i64,
    #[serde(default)]
    pub attempt: i64,
    pub workflow: String,
    #[serde(default)]
    pub head_sha: String,
    #[serde(default)]
    pub branch: String,
    #[serde(default)]
    pub url: String,
    /// `failure` · `timed_out`.
    #[serde(default)]
    pub conclusion: String,
    /// Fetched on demand: None until the engine has read the run's jobs.
    #[serde(default)]
    pub failed_jobs: Option<Vec<CiJob>>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct CiJob {
    pub name: String,
    #[serde(default)]
    pub step: String,
    #[serde(default)]
    pub url: String,
}

/// `ci_log_summary`: the failed jobs of a work item's red run, with the last
/// lines of each failed log.
#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
pub struct CiLogSummary {
    #[serde(default)]
    pub key: Option<String>,
    #[serde(default)]
    pub runs: Vec<CiRun>,
    #[serde(default)]
    pub jobs: Vec<CiLogJob>,
    #[serde(default)]
    pub text: String,
    /// The PR's failing checks that are not Actions runs (I4f): no log,
    /// only the link.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub checks: Option<Vec<OtherCheck>>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub error: Option<String>,
}

/// A failing check that is not an Actions run: a commit status, another
/// provider's check run.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct OtherCheck {
    pub name: String,
    pub provider: String,
    #[serde(default)]
    pub url: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct CiLogJob {
    pub name: String,
    #[serde(default)]
    pub step: String,
    #[serde(default)]
    pub url: String,
    #[serde(default)]
    pub lines: Vec<String>,
    #[serde(default)]
    pub total: i64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ActionablePr {
    pub number: u64,
    pub title: String,
    pub url: Option<String>,
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct ActionableCounts {
    pub now: u32,
    pub round: u32,
    pub parked: u32,
    #[serde(default)]
    pub deep: u32,
    #[serde(default)]
    pub deep_max: u32,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ActionablesList {
    pub items: Vec<Actionable>,
    pub counts: ActionableCounts,
    pub generated_at: f64,
}

/// `actionables_get` / `actionables_mark`; `actionable.created` / `.updated`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ActionableResult {
    pub item: Actionable,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct StatusUpdated {
    pub row: StatusRow,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct StatusRemoved {
    pub key: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ActionableResolved {
    pub id: String,
    pub occurrence: String,
    /// `cleared` · `dismissed` · `parked`.
    pub reason: String,
}

/// A rule file's error (feature `rules`): `rules_check`, `rules.errors`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RulesProblem {
    /// `global` · `repo`.
    #[serde(default)]
    pub scope: Option<String>,
    #[serde(default)]
    pub file: Option<String>,
    #[serde(default)]
    pub line: Option<u32>,
    #[serde(default)]
    pub rule: Option<String>,
    pub message: String,
    /// What is in force instead ("skipped; the built-in is in force").
    #[serde(default)]
    pub fallback: String,
}

/// `rules.errors`, and `rules_check`'s errors (the rest is not read here).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RulesErrors {
    #[serde(default)]
    pub errors: Vec<RulesProblem>,
}

/// `rules_catalog` (feature `rules`): what "How lazyagent works" draws. The
/// desktop also carries a build-time copy for engines without the feature.
/// Only what the page reads; the rest of the payload is ignored.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RulesCatalog {
    #[serde(default)]
    pub facts: Vec<CatalogFact>,
    #[serde(default)]
    pub rules: Vec<CatalogRule>,
    #[serde(default)]
    pub kinds: Vec<CatalogKind>,
    #[serde(default)]
    pub actions: Vec<CatalogAction>,
    #[serde(default)]
    pub verbs: Vec<String>,
    /// The hand-written part (`concepts.toml`, R6). An R2 engine sent `[]`.
    #[serde(default, deserialize_with = "concepts_or_empty")]
    pub concepts: Concepts,
    #[serde(default)]
    pub files: Vec<RulesFile>,
    #[serde(default)]
    pub errors: Vec<RulesProblem>,
    #[serde(default)]
    pub warnings: Vec<RulesProblem>,
}

fn concepts_or_empty<'de, D: serde::Deserializer<'de>>(d: D) -> Result<Concepts, D::Error> {
    let v = Value::deserialize(d)?;
    if v.is_object() { serde_json::from_value(v).map_err(serde::de::Error::custom) } else { Ok(Concepts::default()) }
}

#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
pub struct Concepts {
    #[serde(default)]
    pub sections: Vec<ConceptSection>,
    #[serde(default)]
    pub zones: Vec<ConceptZone>,
    #[serde(default)]
    pub balls: Vec<ConceptBall>,
    #[serde(default)]
    pub line: ConceptLine,
    #[serde(default)]
    pub colours: Vec<ConceptColour>,
    #[serde(default)]
    pub keys: Vec<ConceptKey>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ConceptSection {
    pub id: String,
    pub title: String,
    #[serde(default)]
    pub intro: String,
    /// The catalog part drawn after the intro (`zones`, `states`, `keys` …).
    #[serde(default)]
    pub generated: Option<String>,
    /// A screenshot of the app (assets/how/<name>.png).
    #[serde(default)]
    pub screenshot: Option<String>,
    #[serde(default)]
    pub caption: String,
    /// A code block after the intro (a rules.toml example).
    #[serde(default)]
    pub example: String,
    #[serde(default)]
    pub cards: Vec<ConceptCard>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ConceptCard {
    pub title: String,
    pub text: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ConceptZone {
    pub id: String,
    pub name: String,
    pub colour: String,
    pub text: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ConceptBall {
    pub id: String,
    pub colour: String,
    pub text: String,
}

#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
pub struct ConceptLine {
    #[serde(default)]
    pub example: Vec<String>,
    #[serde(default)]
    pub parts: Vec<ConceptPart>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ConceptPart {
    pub part: String,
    pub text: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ConceptColour {
    pub id: String,
    pub text: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ConceptKey {
    pub keys: String,
    /// `home` · `decision` · `page` · `why`.
    #[serde(rename = "where")]
    pub place: String,
    pub does: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct CatalogFact {
    pub name: String,
    #[serde(rename = "type")]
    pub kind: String,
    #[serde(default)]
    pub values: Vec<String>,
    #[serde(default)]
    pub phrase: String,
    #[serde(default)]
    pub source: String,
    #[serde(default)]
    pub freshness: String,
    #[serde(default)]
    pub cost: String,
}

/// A row rule, as `rules_catalog` lists it (and `rules_explain` names it).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct CatalogRule {
    pub id: String,
    #[serde(default)]
    pub origin: String,
    #[serde(default)]
    pub file: Option<String>,
    #[serde(default)]
    pub line: Option<u32>,
    #[serde(default)]
    pub locked: bool,
    #[serde(default)]
    pub says: String,
    #[serde(default)]
    pub when: String,
    #[serde(default)]
    pub and_when: Option<String>,
    #[serde(default)]
    pub item: bool,
    #[serde(default)]
    pub verb: Option<String>,
    #[serde(default)]
    pub action: Option<String>,
    #[serde(default)]
    pub replaces: Option<Value>,
    /// `rules_catalog` only (R6 engines): the condition in English, where
    /// the rule leads, its state and ball as text.
    #[serde(default)]
    pub sentence: Option<String>,
    #[serde(default)]
    pub zone: Option<String>,
    #[serde(default)]
    pub state_text: Option<String>,
    #[serde(default)]
    pub ball_text: Option<String>,
    #[serde(default)]
    pub queue_off: bool,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct CatalogKind {
    pub id: String,
    pub level: String,
    #[serde(default)]
    pub class: String,
    pub title: String,
    #[serde(default)]
    pub blocks_agent: bool,
    #[serde(default)]
    pub detector: String,
    #[serde(default)]
    pub verb: Option<String>,
    #[serde(default)]
    pub action: Option<String>,
    #[serde(default)]
    pub sentence: Option<String>,
    #[serde(default)]
    pub state_text: Option<String>,
    /// I4h: its item can go to the branch's agent (d) / to the orchestrator
    /// (⇧O). Older engines: absent.
    #[serde(default)]
    pub delegable: Option<bool>,
    #[serde(default)]
    pub passable: Option<bool>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct CatalogAction {
    pub id: String,
    pub key: String,
    pub label: String,
}

/// A rule file (`rules_check` / `rules_catalog` files).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RulesFile {
    pub scope: String,
    pub path: String,
    #[serde(default)]
    pub exists: bool,
    #[serde(default)]
    pub applied: Option<String>,
    #[serde(default)]
    pub rules: u32,
}

/// `rules_explain {key}`: why a row is in its state.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RulesExplain {
    pub key: String,
    pub rule: Option<CatalogRule>,
    #[serde(default)]
    pub then: Option<Value>,
    #[serde(default)]
    pub inherited_from: Option<String>,
    #[serde(default)]
    pub facts: Vec<ExplainFact>,
    #[serde(default)]
    pub above: Vec<ExplainAbove>,
    #[serde(default)]
    pub items: Vec<Value>,
    /// The queue matched on a rule's item (Merge): that rule.
    #[serde(default)]
    pub item_rule: Option<ExplainItemRule>,
    /// One sentence for people, with the values it read (I4f engines).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub answer: Option<String>,
    /// The item's attestations, newest first (feature `ci_attest`).
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub attestations: Vec<Attestation>,
    /// The user's standing approval of the PR's head (feature
    /// `owner_approve`): Why? shows it with Revoke.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub owner_approval: Option<OwnerApproval>,
    /// The reviewer agent's verdict in full (feature `owner_review`).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub risk_review: Option<RiskReview>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ExplainItemRule {
    #[serde(flatten)]
    pub rule: CatalogRule,
    #[serde(default)]
    pub facts: Vec<ExplainFact>,
    /// The rules between the locked prefix and it (R6 engines).
    #[serde(default)]
    pub above: Vec<ExplainAbove>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ExplainFact {
    pub name: String,
    #[serde(default)]
    pub value: Value,
    #[serde(default)]
    pub unknown: bool,
    #[serde(default)]
    pub source: String,
    #[serde(default)]
    pub freshness: String,
    /// Its value for people: "2 d 6 h", "24 h", "3 h ago" (I4f engines).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub shown: Option<String>,
}

/// A rule above the one that matched, and the first condition that was
/// not true.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ExplainAbove {
    pub id: String,
    #[serde(default)]
    pub origin: String,
    #[serde(default)]
    pub failed: String,
    /// That condition in English (R6 engines).
    #[serde(default)]
    pub said: Option<String>,
    /// `false` · `unknown` · `item` · `true`.
    #[serde(default)]
    pub value: String,
    #[serde(default)]
    pub file: Option<String>,
    #[serde(default)]
    pub line: Option<u32>,
    #[serde(default)]
    pub facts: Vec<ExplainFact>,
}

/// The events the desktop app acts on; everything else is `Other` and
/// ignored by design (§4c: unknown events are tolerated).
#[derive(Debug, Clone, PartialEq)]
pub enum EngineEvent {
    AgentStatus(AgentStatusEvent),
    AgentUpdated(AgentUpdated),
    AgentSpawned(AgentSpawned),
    AgentExited(AgentExited),
    WorktreesChanged(Vec<Worktree>),
    GitStatusUpdated(BTreeMap<String, GitStatus>),
    PrInfoUpdated(PrInfoUpdated),
    StreamResized(StreamGeometry),
    StreamReset(StreamGeometry),
    StreamClosed(StreamClosed),
    EngineNotice(EngineNotice),
    JobStarted(JobStarted),
    JobOutput(JobOutput),
    JobFinished(JobFinished),
    EngineShutdown(EngineShutdown),
    EngineRestored(Restored),
    /// The restorable list as it is now (an entry became live, was
    /// dismissed, or was shown again), without a restore.
    RestorableChanged(RestorableList),
    NotesUpdated(NotesUpdated),
    NotesRemoved(NotesRemoved),
    ReviewReplied(ReviewReplied),
    StatusUpdated(Box<StatusUpdated>),
    StatusRemoved(StatusRemoved),
    ActionableCreated(Box<ActionableResult>),
    ActionableUpdated(Box<ActionableResult>),
    ActionableResolved(ActionableResolved),
    StatusTimeline(Box<TimelineAdded>),
    DecisionCreated(Box<DecisionResult>),
    DecisionResolved(Box<DecisionResult>),
    DecisionExplain(Box<DecisionExplainResult>),
    RulesErrors(RulesErrors),
    GithubUpdated(GithubHealth),
    /// The orchestrator tree or an item's owner changed (feature
    /// `hierarchy`).
    HierarchyChanged(HierarchyChanged),
    /// A known name with a payload we could not read, or an unknown event.
    Other(Event),
}

/// Every event name [`EngineEvent::parse`] gives a shape (tests check them
/// against `events.json`).
pub const KNOWN_EVENTS: &[&str] = &[
    "agent.status",
    "agent.updated",
    "agent.spawned",
    "agent.exited",
    "worktrees.changed",
    "git_status.updated",
    "pr_info.updated",
    "stream.resized",
    "stream.reset",
    "stream.closed",
    "engine.notice",
    "job.started",
    "job.output",
    "job.finished",
    "engine.shutdown",
    "engine.restored",
    "restorable.changed",
    "notes.updated",
    "notes.removed",
    "review.replied",
    "status.updated",
    "status.removed",
    "actionable.created",
    "actionable.updated",
    "actionable.resolved",
    "status.timeline",
    "decision.created",
    "decision.resolved",
    "decision.answered",
    "decision.explain",
    "rules.errors",
    "github.updated",
    "hierarchy.changed",
];

impl EngineEvent {
    pub fn parse(event: Event) -> EngineEvent {
        fn de<T: serde::de::DeserializeOwned>(event: &Event) -> Option<T> {
            T::deserialize(&event.data).ok()
        }
        let parsed = match event.event.as_str() {
            "agent.status" => de(&event).map(EngineEvent::AgentStatus),
            "agent.updated" => de(&event).map(EngineEvent::AgentUpdated),
            "agent.spawned" => de(&event).map(EngineEvent::AgentSpawned),
            "agent.exited" => de(&event).map(EngineEvent::AgentExited),
            "worktrees.changed" => de(&event).map(EngineEvent::WorktreesChanged),
            "git_status.updated" => de(&event).map(EngineEvent::GitStatusUpdated),
            "pr_info.updated" => de(&event).map(EngineEvent::PrInfoUpdated),
            "stream.resized" => de(&event).map(EngineEvent::StreamResized),
            "stream.reset" => de(&event).map(EngineEvent::StreamReset),
            "stream.closed" => de(&event).map(EngineEvent::StreamClosed),
            "engine.notice" => de(&event).map(EngineEvent::EngineNotice),
            "job.started" => de(&event).map(EngineEvent::JobStarted),
            "job.output" => de(&event).map(EngineEvent::JobOutput),
            "job.finished" => de(&event).map(EngineEvent::JobFinished),
            "engine.shutdown" => de(&event).map(EngineEvent::EngineShutdown),
            "engine.restored" => de(&event).map(EngineEvent::EngineRestored),
            "restorable.changed" => de(&event).map(EngineEvent::RestorableChanged),
            "notes.updated" => de(&event).map(EngineEvent::NotesUpdated),
            "notes.removed" => de(&event).map(EngineEvent::NotesRemoved),
            "review.replied" => de(&event).map(EngineEvent::ReviewReplied),
            "status.updated" => de(&event).map(|u| EngineEvent::StatusUpdated(Box::new(u))),
            "status.removed" => de(&event).map(EngineEvent::StatusRemoved),
            "actionable.created" => de(&event).map(|a| EngineEvent::ActionableCreated(Box::new(a))),
            "actionable.updated" => de(&event).map(|a| EngineEvent::ActionableUpdated(Box::new(a))),
            "actionable.resolved" => de(&event).map(EngineEvent::ActionableResolved),
            "status.timeline" => de(&event).map(|t| EngineEvent::StatusTimeline(Box::new(t))),
            "decision.created" => de(&event).map(|d| EngineEvent::DecisionCreated(Box::new(d))),
            // The orchestrator's answer (I4b) carries the same shape.
            "decision.resolved" | "decision.answered" => de(&event).map(|d| EngineEvent::DecisionResolved(Box::new(d))),
            "decision.explain" => de(&event).map(|d| EngineEvent::DecisionExplain(Box::new(d))),
            "rules.errors" => de(&event).map(EngineEvent::RulesErrors),
            "github.updated" => de(&event).map(EngineEvent::GithubUpdated),
            "hierarchy.changed" => de(&event).map(EngineEvent::HierarchyChanged),
            _ => None,
        };
        parsed.unwrap_or(EngineEvent::Other(event))
    }
}

/// `prompts_status` (feature `prompts`): the user's agent prompt files per
/// target (Claude Code, Codex, Gemini CLI), and the outdated notice. Read
/// by the Prompts page; fields it does not show are left out.
#[derive(Debug, Clone, Default, Deserialize)]
pub struct PromptsStatus {
    #[serde(default)]
    pub version: String,
    #[serde(default)]
    pub targets: Vec<PromptsTarget>,
    #[serde(default)]
    pub notice: Option<PromptsNotice>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct PromptsNotice {
    #[serde(default)]
    pub text: String,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct PromptsTarget {
    #[serde(default)]
    pub title: String,
    #[serde(default)]
    pub detected: bool,
    #[serde(default)]
    pub reason: String,
    #[serde(default)]
    pub state: String,
    #[serde(default)]
    pub note: String,
    #[serde(default)]
    pub skills: Vec<String>,
    #[serde(default)]
    pub files: Vec<PromptsFile>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct PromptsFile {
    #[serde(default)]
    pub display: String,
    #[serde(default)]
    pub state: String,
    #[serde(default)]
    pub version: Option<String>,
    #[serde(default)]
    pub outside: Option<String>,
    #[serde(default)]
    pub note: String,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct PromptsChange {
    pub id: String,
    #[serde(default)]
    pub kind: String,
    #[serde(default)]
    pub display: String,
    #[serde(default)]
    pub state: String,
    #[serde(default)]
    pub action: String,
    #[serde(default)]
    pub outside: Option<String>,
    #[serde(default)]
    pub version: Option<String>,
    #[serde(default)]
    pub note: String,
    #[serde(default)]
    pub needs_force: bool,
    pub base_sha: String,
    pub new_sha: String,
    #[serde(default)]
    pub diff: String,
}

#[derive(Debug, Deserialize)]
pub struct PromptsPlan {
    #[serde(default)]
    pub changes: Vec<PromptsChange>,
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn unknown_and_malformed_events_are_other() {
        let e = Event { seq: 1, event: "future.thing".into(), data: json!({}) };
        assert!(matches!(EngineEvent::parse(e), EngineEvent::Other(_)));
        let e = Event { seq: 1, event: "agent.updated".into(), data: json!({"nope": 1}) };
        assert!(matches!(EngineEvent::parse(e), EngineEvent::Other(_)));
    }

    #[test]
    fn open_sets_pass_through() {
        let e = Event {
            seq: 4,
            event: "agent.updated".into(),
            data: json!({"worktree_path": "/r", "agent_id": "a1", "status": "brand_new",
                         "confidence": "cosmic", "detail": "", "future": [1]}),
        };
        let EngineEvent::AgentUpdated(u) = EngineEvent::parse(e) else { panic!() };
        assert_eq!((u.status.as_str(), u.confidence.as_str()), ("brand_new", "cosmic"));
    }

    #[test]
    fn a_conflict_carries_the_current_notes() {
        let err = |code: &str, data| ClientError::Rpc(crate::RpcError { code: code.into(), message: "m".into(), data });
        let c = NotesConflict::of(&err(codes::CONFLICT, Some(json!({"rev": 3, "text": "theirs"})))).unwrap();
        assert_eq!((c.rev, c.text.as_str()), (3, "theirs"));
        assert_eq!(NotesConflict::of(&err(codes::CONFLICT, None)), None);
        assert_eq!(NotesConflict::of(&err(codes::VALIDATION_ERROR, Some(json!({"rev": 3, "text": ""})))), None);
        assert_eq!(NotesConflict::of(&ClientError::Timeout), None);
    }

    #[test]
    fn job_finished_by_signal_has_no_code() {
        let e = Event { seq: 1, event: "job.finished".into(), data: json!({"job_id": "j", "exit_code": null}) };
        assert_eq!(
            EngineEvent::parse(e),
            EngineEvent::JobFinished(JobFinished { job_id: "j".into(), exit_code: None })
        );
    }
}
