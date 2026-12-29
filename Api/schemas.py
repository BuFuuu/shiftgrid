from __future__ import annotations

from typing import Any, Literal

from pydantic import AliasChoices, BaseModel, Field


CheckStatus = Literal["pending", "focused", "failed", "passed", "warning", "vulnerable", "not applicable"]
StepStatus = Literal["pending", "focused", "done", "skipped", "disabled"]

BASE_OBSERVATIONS_DESC = (
    "Read-before-overwrite guard (only relevant when an observation already exists). "
    "To replace a non-empty observations field you must echo back the exact text you "
    "last read here. If omitted, or if it no longer matches the stored value because a "
    "concurrent agent/operator wrote in the meantime, the write is rejected 409 with the "
    "current value so you can re-read and merge. Leave unset when first writing an "
    "observation, when only changing status, or when re-sending the identical text."
)
EvidenceSourceType = Literal[
    "tool_output", "screenshot", "log", "raw_response", "config", "file_content", "artifact", "other"
]


class StrictRequest(BaseModel):
    """Base for every JSON request body: unknown fields are rejected (422)
    instead of silently dropped, so a guessed field name (e.g. `feature_group_id`
    for `group_id`) fails loudly rather than returning 200 and doing nothing."""
    model_config = {"extra": "forbid"}


class NextAction(BaseModel):
    """Hint to the agent about the recommended next API call."""

    action: str
    method: str
    path: str
    why: str = ""
    example_body: dict[str, Any] | None = None


# On every response of a call that is a good moment to think of an optional
# feature (Api/catalog.py MOMENTS). Advice, never a gate; empty when nothing fits.
SUGGESTIONS = Field(
    default_factory=list,
    description="Optional reminders that fit what you just did, best one first. Take them or leave them; "
    "`next` is the call that moves the work forward.",
)


class Suggests(BaseModel):
    """Put last among a response's bases: pydantic lists the fields of the last base
    first, so what the agent should do leads the response, before the echo of the item.
    Agents skim, and some cut long output."""

    suggestions: list[NextAction] = SUGGESTIONS


class Leads(BaseModel):
    """Like Suggests, with the call that moves the work forward on top."""

    next: NextAction | None = None
    suggestions: list[NextAction] = SUGGESTIONS


# -------- catalog --------

class AgentTag(BaseModel):
    """Who focused / finished an item. Stamped from the caller's
    X-Agent-Id / X-Agent-Alias headers (see Api.deps.Agent); `role` from the
    X-Agent-Role header."""

    id: str
    alias: str
    role: Literal["planner", "worker"] | None = None


class PhaseRef(BaseModel):
    id: str
    name: str


class PhaseDescription(BaseModel):
    id: str
    name: str
    description: str = ""


class WorkflowDefinition(BaseModel):
    """Trimmed workflow index. Returns phase id+name only — agents must call
    GET /workflow/phases or /workflow/phases/{id}/steps for descriptions and steps."""

    id: str
    name: str
    checklist: str | None = None
    phases: list[PhaseRef]


class ChecklistDefinition(BaseModel):
    id: str
    name: str | None = None
    items: list[dict[str, Any]] = Field(default_factory=list)

    model_config = {"extra": "allow"}


# -------- project state --------

class Credential(BaseModel):
    id: str
    username: str = ""
    password: str = ""
    observations: str = ""
    source: str = ""
    added_at: int


class Endpoint(BaseModel):
    id: str
    name: str
    type: str = "host"
    observations: str = ""
    source: str = ""
    added_at: int
    status: str = "todo"
    checks: list[str] = Field(default_factory=list)
    feature_group: str = ""
    checks_adjusted: bool = False
    # How many times this endpoint must be tested before it settles (int or
    # "indefinite"; 1 = once), and how many runs have looped so far.
    runs: int | str = 1
    runs_completed: int = 0
    focused_by: AgentTag | None = None
    done_by: AgentTag | None = None


class EndpointSlim(BaseModel):
    id: str
    name: str
    status: str = "todo"


class FeatureGroup(BaseModel):
    id: str
    name: str


class FeatureGroupSummary(BaseModel):
    id: str
    name: str
    endpoints: list[EndpointSlim] = Field(default_factory=list)


class ChecklistLink(BaseModel):
    check_id: str
    title: str
    phase: str = "checklist"
    category: str = "uncategorized"
    category_name: str = "Uncategorized"
    status: CheckStatus
    observations: str = ""


class EndpointDeepdiveFact(BaseModel):
    deepdive_id: str
    deepdive_title: str
    deepdive_status: str
    fact_id: str
    text: str
    replaced_by: str | None = None


class EndpointDetail(Endpoint):
    checklist_links: list[ChecklistLink] = Field(default_factory=list)
    deepdive_facts: list[EndpointDeepdiveFact] = Field(
        default_factory=list, description="Facts deepdives found about this endpoint, oldest first."
    )


class RawCaptureMeta(BaseModel):
    id: str
    name: str
    mime_type: str = "application/octet-stream"
    source_type: EvidenceSourceType = "other"
    description: str = ""
    path: str
    size: int
    added_at: int


class ScriptUploadResponse(BaseModel):
    """Deliberately tiny: the source is never echoed back."""

    sha256: str
    name: str
    line_count: int
    use: str = ""


class ChecklistItemResult(BaseModel):
    status: CheckStatus = "pending"
    observations: str = ""
    # Stored under `evidence` in the result dict; surfaced to agents as `raw_captures`.
    raw_captures: list[RawCaptureMeta] = Field(
        default_factory=list, validation_alias=AliasChoices("raw_captures", "evidence")
    )
    ts: int | None = None
    focused_by: AgentTag | None = None
    done_by: AgentTag | None = None
    # How many times this check has looped (reset for another run) so far.
    runs_completed: int = 0
    deepdive_decision: dict[str, Any] | None = Field(
        default=None, description="For a weakness: whether it gets a deepdive (`start`) and the `reason`.")


class ChecklistItem(BaseModel):
    id: str
    phase: str = "checklist"
    title: str
    category: str = "uncategorized"
    category_name: str = "Uncategorized"
    scope: str
    repeatable: bool = False
    # How many times a global check must be worked before it settles (int or
    # "indefinite"; 1 = once). Distinct from `repeatable` (a free-form flag).
    runs: int | str = 1
    produces_endpoints: bool = False
    results: dict[str, ChecklistItemResult] = Field(default_factory=dict)


class ChecklistItemDetail(ChecklistItem):
    """One check read on its own: adds the text that says what to test. The list
    replies leave it out to stay small."""

    description: str = ""
    examples: str = ""


class ChecklistCategorySummary(BaseModel):
    id: str
    name: str
    count: int


class ChecklistTitleEntry(BaseModel):
    id: str
    title: str
    scope: str
    category: str
    category_name: str


class CheckObservation(BaseModel):
    """A global check's id and its recorded observations — nothing else."""

    check_id: str
    observations: str = ""


class ChecklistObservationsResponse(BaseModel):
    observations: list[CheckObservation]


class EndpointCheckObservation(BaseModel):
    """A per-endpoint check result's ids and its recorded observations — nothing else."""

    check_id: str
    endpoint_id: str
    observations: str = ""


class EndpointChecklistObservationsResponse(BaseModel):
    observations: list[EndpointCheckObservation]


class Finding(BaseModel):
    id: str
    title: str
    severity: str = "info"
    description: str = ""
    recommendation: str = ""
    # Stored under `evidence` on the finding; surfaced to agents as `raw_captures`.
    raw_captures: list[RawCaptureMeta] = Field(
        default_factory=list, validation_alias=AliasChoices("raw_captures", "evidence")
    )
    created_at: int
    updated_at: int


class SavedFinding(BaseModel):
    """A finding that was updated. GET /finding/{id} has its text."""

    id: str
    severity: str


class CreatedFinding(SavedFinding, Suggests):
    """The new finding, with optional reminders (attach proof, follow the chain)."""


class ProjectInfoResponse(BaseModel):
    id: str
    name: str
    workflow: str
    scope: list[str]
    scope_locked: bool
    info: str = ""
    context: str = ""
    details: str = ""
    current_phase: str
    folder: str
    created_at: int
    updated_at: int
    notes_required: bool = True
    observations_required: bool = False
    full_deepdives: bool = Field(True, description="False: at most 5 intents per deepdive.")
    multi_agent: bool = Field(True, description="True: planners and workers only. False: one general agent only.")
    full_coverage: bool = Field(True, description="False: fast checklist and workflow, without low-priority and informational checks.")


class WorkflowStateResponse(BaseModel):
    workflow_id: str
    current_phase: str
    phases: list["PhaseRef"]
    next: dict[str, Any] | None = None
    phase_complete: bool


class WorkflowCurrentPhaseResponse(BaseModel):
    workflow_id: str
    current_phase: "PhaseDescription"


class WorkflowPhasesResponse(BaseModel):
    workflow_id: str
    phases: list[PhaseDescription]


class PhaseView(BaseModel):
    id: str
    name: str
    description: str = ""
    optional: bool = False
    free: bool = False
    modify_mode: bool = False
    is_done: bool = False
    # How many times this phase runs before advancing (int or "indefinite"; 1 =
    # once), the workflow-file default, and how many runs have looped so far.
    runs: int | str = 1
    runs_default: int | str = 1
    runs_completed: int = 0


class ReopenedPhasesResponse(BaseModel):
    """Phases the operator has re-opened for editing (modify mode). Each entry is
    a full PhaseView so callers can see what was re-opened and its run/done state.
    Empty list when no phase is re-opened."""
    workflow_id: str
    phases: list[PhaseView]


class UpdatePhaseContextRequest(StrictRequest):
    description: str


class StepEntry(BaseModel):
    step_id: str
    phase_id: str
    phase_description: str = ""
    check_id: str | None = None
    title: str
    scope: str
    status: StepStatus = "pending"
    finished: bool = False
    observations: str = ""
    description: str = ""
    examples: str = ""
    raw_captures: list[RawCaptureMeta] = Field(default_factory=list)
    ts: int | None = None
    focused_by: AgentTag | None = None
    done_by: AgentTag | None = None


class StepRef(BaseModel):
    """Trimmed step entry for index responses. No description/examples/observations/raw_captures —
    fetch the per-step detail endpoint for those."""

    step_id: str
    phase_id: str
    title: str
    scope: str = "global"
    status: StepStatus = "pending"
    finished: bool = False


class StepDetailResponse(BaseModel):
    step: StepEntry
    can_finish: bool = False
    missing: list[str] = Field(default_factory=list)
    next: NextAction


EARLIER_OBSERVATIONS = Field(
    default=None, description="The text that was already stored, when this call sent none. To replace it, send it "
    "back as `base_observations`.")


class StepUpdateResponse(Leads):
    """What to do next, and where the step stands. What the agent just sent is not
    repeated; GET the step to read it."""

    step_id: str
    phase_id: str
    status: StepStatus
    finished: bool = False
    observations: str | None = EARLIER_OBSERVATIONS


class NowResponse(BaseModel):
    next: NextAction
    workflow_id: str
    phase_id: str
    phase_complete: bool = False
    step: StepEntry | None = None
    can_finish: bool = False
    missing: list[str] = Field(default_factory=list)


class WorkFocusCall(BaseModel):
    """The call that claims (focuses) a work item."""

    method: str
    path: str
    example_body: dict[str, Any] | None = None


class WorkItem(BaseModel):
    """One open item an agent could pick up. Taking it = making the `focus` call;
    there is no separate claim. Focus is advisory, so items another agent holds
    are still listed, with `focused_by`."""

    kind: Literal["step", "global_check", "endpoint", "deepdive_reason", "intent", "suggestions"]
    id: str = Field(description="Step id, check id, endpoint id, deepdive id (reason) or intent id.")
    deepdive_id: str | None = Field(None, description="For deepdive_reason and intent items: the deepdive.")
    title: str
    phase_id: str | None = Field(None, description="The workflow phase this work belongs to.")
    phase_name: str | None = None
    phase_status: Literal["current", "not_started", "done", "reopened"] | None = Field(
        None, description="Where that phase sits relative to the workflow's current phase."
    )
    status: str
    focused_by: dict[str, Any] | None = Field(None, description="Who holds it right now, if anyone.")
    mine: bool = Field(False, description="True when you are the one holding it.")
    can_focus: bool = Field(
        description=(
            "False when shiftGRID would refuse the focus call right now (see `note`). On an item "
            "for the other role (`for_role`), it says whether an agent of that role could take it."
        )
    )
    can_finish_now: bool = Field(
        True, description="False when it can be taken but not completed yet (e.g. other work must land first)."
    )
    recommended: bool = Field(
        False, description="True for what the workflow's resolver points at right now (same as /workflow/now)."
    )
    note: str = Field("", description="Why it can't be focused or finished, who holds it, or that its phase isn't current.")
    for_role: Literal["planner", "worker", "any"] = Field(
        "worker",
        description=(
            "Who does it when agents use roles (X-Agent-Role): planner, worker, or any (workflow "
            "steps). Without a role you may take any item."
        ),
    )
    focus: WorkFocusCall


class WorkResponse(BaseModel):
    next: NextAction = Field(description="Same hint as /workflow/now — e.g. advance, or wait for the operator.")
    workflow_id: str
    current_phase_id: str
    all_phases: bool = Field(description="False for GET /work, True for GET /work/all.")
    counts: dict[str, int] = Field(description="Items per kind.")
    focusable: int = Field(description="Items you could take (can_focus=true, your role) that nobody holds yet.")
    items: list[WorkItem] = Field(description="Ready work first: recommended, then other ready items, then the rest.")


class WorkflowStepsResponse(BaseModel):
    workflow_id: str
    steps: list[StepRef]


class StepObservation(BaseModel):
    """Just a step's id and its recorded observations — nothing else."""

    step_id: str
    observations: str = ""


class WorkflowObservationsResponse(BaseModel):
    workflow_id: str
    observations: list[StepObservation]


class PhaseStepsResponse(BaseModel):
    workflow_id: str
    phase_id: str
    steps: list[StepRef]


class EndpointWorkflowStatusResponse(BaseModel):
    ready: bool
    blocking: int
    counts: dict[str, int]
    message: str


class FocusedEndpointView(BaseModel):
    endpoint: dict[str, Any]
    checks_adjusted: bool = False
    next_check: ChecklistLink | None = None
    checks: list[ChecklistLink] = Field(default_factory=list)
    done_count: int = 0
    pending_count: int = 0


class FocusedEndpointsResponse(BaseModel):
    focused: list[FocusedEndpointView] = Field(default_factory=list)
    candidates: list[EndpointSlim] = Field(default_factory=list)


class EndpointTestingStep(BaseModel):
    kind: Literal["focus_endpoint", "adjust_checks", "run_check", "mark_tested"] = Field(
        ...,
        description=(
            "Current sub-step of one endpoint's testing cycle. "
            "'focus_endpoint' = start testing the next candidate. "
            "'adjust_checks' = review the assigned per-endpoint checks and mark any that "
            "don't apply as 'not applicable', then POST .../checks-adjusted to confirm — "
            "you prune via 'not applicable', you cannot add/remove checks via the API. "
            "'run_check' = run the next still-pending assigned check. "
            "'mark_tested' = all checks settled, POST /endpoint/{id}/finish."
        ),
    )
    endpoint_id: str | None = None
    endpoint_name: str | None = None
    check_id: str | None = None
    check_title: str | None = None


class EndpointTestingStepResponse(BaseModel):
    step: EndpointTestingStep | None = None


class NotesResponse(BaseModel):
    notes: str
    project_info: str = ""
    deepdives: str = Field(
        "",
        description="Read-only digest of the deepdives (goal, plan, latest facts, outcome), generated by "
        "shiftGRID on every read. Not part of `notes`: never quote it in a notes edit.",
    )


class SavedCheck(BaseModel):
    """Where a check stands after a write. GET /check/{id} has its text."""

    check_id: str
    endpoint_id: str | None = None
    status: CheckStatus


class CheckStatusUpdateResponse(SavedCheck, Leads):
    """Result of PUT /check/{id}/status. What the agent just sent is not repeated.
    For a check on an endpoint, `next` carries the endpoint loop's next call."""

    observations: str | None = EARLIER_OBSERVATIONS


class NoChecksLeft(BaseModel):
    """GET /checklist/next when no global check is free to take."""

    next: NextAction
    message: str = "No global check is left to take."


class FinishCheckResponse(ChecklistItemResult):
    """Result body for POST /check/{id}/finish — adds the `next` hint that keeps
    the checklist loop going: the next pending check, or phase advance."""
    next: NextAction


class SavedEndpoint(BaseModel):
    """Where an endpoint stands after a write. GET /endpoint/{id} has the rest."""

    id: str
    name: str
    status: str


class EndpointUpdateResponse(SavedEndpoint, Leads):
    """Result of PUT /endpoint/{id} and POST /endpoint/{id}/finish. What the agent
    just sent is not repeated."""

    observations: str | None = EARLIER_OBSERVATIONS


class EndpointActionResponse(Endpoint, Leads):
    """Endpoint shape for the loop shortcuts (focus, checks-adjusted) — adds the
    endpoint loop's `next` call so each response hands the agent its next move."""


class InfoResponse(BaseModel):
    info: str


class CredentialsListResponse(BaseModel):
    credentials: list[Credential]


# -------- requests --------

class NotesEditFields(StrictRequest):
    """Optional Edit-tool-style notes update piggy-backed on finish/done
    actions. When the project has `notes_required=True`, finishing a step, a
    global check or an endpoint needs both fields, or `no_new_notes=true`, and is
    refused otherwise. Checks on an endpoint, deepdive facts and advancing a
    phase never need a diff.
    Semantics match PATCH /api/v1/notes: `notes_old_string` must match the
    current notes verbatim and uniquely; the <immutable>…</immutable> header
    is read-only."""

    notes_old_string: str | None = None
    notes_new_string: str | None = None
    no_new_notes: bool = Field(
        default=False,
        description="Say so when there is nothing the rest of the test needs to know: true stands in for the "
        "notes diff where one is required.",
    )


class AddEndpointRequest(StrictRequest):
    name: str = Field(
        min_length=1,
        description=(
            "The endpoint's full address as a SINGLE string -- e.g. "
            "'https://host:8443/admin' or '10.0.0.5'. Put the whole address here; "
            "there are no separate port or path fields to fill."
        ),
    )
    source: str = "ai"
    observations: str = ""


class UpdateEndpointRequest(NotesEditFields):
    # The endpoint address (name) is omitted on purpose: it is the endpoint's
    # identity and cannot be changed after creation.
    type: str | None = None
    observations: str | None = None
    base_observations: str | None = Field(default=None, description=BASE_OBSERVATIONS_DESC)
    status: str | None = Field(
        default=None,
        description=(
            "One of: todo, focused, tested, out-of-scope. Routed through the guarded "
            "state machine: todo <-> focused -> tested ; todo <-> out-of-scope ; "
            "tested -> todo (reopen, clears tested_at). Guards: 'focused' needs a feature "
            "group; 'tested' needs checks adjusted + every per-endpoint check non-pending; "
            "'out-of-scope' is reachable only from 'todo'. Illegal moves return 409. "
            "Dedicated shortcuts exist: POST .../focus, .../unfocus, .../checks-adjusted, .../reopen. "
            "'tested' needs a notes diff (or no_new_notes=true) when notes_required=true."
        ),
    )

    # Reject unknown fields loudly (422) instead of silently dropping them — e.g.
    # `runs`, which belongs on PUT /endpoint/{id}/runs, not here.
    model_config = {"extra": "forbid"}


class CreateFeatureGroupRequest(StrictRequest):
    name: str = Field(min_length=1)


class SetEndpointFeatureGroupRequest(StrictRequest):
    group_id: str | None = Field(
        description="Required. Id of the feature group (from GET /api/v1/feature-groups) "
        "to move the endpoint into; null, empty, or '_unassigned' to unassign it.",
    )


class DeepdiveDecision(StrictRequest):
    start: bool = Field(description="True when it is still open how far the weakness leads.")
    reason: str = Field(min_length=1, max_length=400, description="Why, in one sentence.")


class UpdateCheckStatusRequest(NotesEditFields):
    status: CheckStatus
    endpoint_id: str | None = None
    observations: str | None = Field(
        default=None,
        description="Optional: record the observations in the same call as the status.",
    )
    base_observations: str | None = Field(default=None, description=BASE_OBSERVATIONS_DESC)
    command_log: list["CommandLogEntry"] = Field(
        default_factory=list,
        description=(
            "Every command you executed for THIS check. Required for passed|warning|vulnerable. "
            "With endpoint_id, each `ts` must fall after the previous check on this endpoint was "
            "recorded (or after its checks were adjusted) — commands run for another check do not "
            "count. On a global check, a scan or recon command that answers several checks may be "
            "logged on each, with the time it really ran; another run needs new commands. Scripts go inline as `source` (no sha256 upload here)."
        ),
    )
    deepdive_decision: DeepdiveDecision | None = Field(
        default=None,
        description="Required with `vulnerable`, optional with `warning`: does this weakness deserve a deepdive?",
    )

    # Reject unknown fields loudly (422) instead of silently dropping them.
    model_config = {"extra": "forbid"}


class UpdateCheckObservationsRequest(StrictRequest):
    observations: str
    base_observations: str | None = Field(default=None, description=BASE_OBSERVATIONS_DESC)
    endpoint_id: str | None = None

    # Symmetric guard: a misplaced `status` here should 422, not vanish.
    model_config = {"extra": "forbid"}


class SetRunsRequest(StrictRequest):
    runs: int | str = Field(
        description="Total times to run before it settles: a positive int (capped at 20) "
        "or 'indefinite' for an unbounded loop. 1 = run once (no looping).",
    )
    model_config = {"extra": "forbid"}


class CheckRunsResponse(BaseModel):
    check_id: str
    runs: int | str


class PhaseRunsResponse(BaseModel):
    phase_id: str
    runs: int | str


class EndpointRunsResponse(BaseModel):
    endpoint_id: str
    runs: int | str


_AGENT_COMPOSED_DESC = (
    "One attestation that keeps captured evidence trustworthy — not a hurdle. Leave it "
    "true (the default) unless every byte here came verbatim from a 3rd-party source: "
    "tool stdout, a screenshot, a server log, a captured HTTP response, or a file "
    "pulled from the target unchanged. For those raw bytes, set it false. Anything you "
    "authored or shaped — a PoC or exploit script, a payload, the output of a script "
    "you wrote, a write-up or summary — stays true; that work is welcome, just upload "
    "it to the item's /artifacts slot instead (or /scripts on a workflow step)."
)


# Raw-capture uploads are multipart/form-data (see the /raw-captures routes), not
# JSON bodies — the file bytes are posted directly, so there is no request schema
# here. The attestation field description lives in _AGENT_COMPOSED_DESC above and is
# reused as a Form() field description.


class BulkStepUpdateRequest(NotesEditFields):
    status: StepStatus | None = None
    observations: str | None = None
    base_observations: str | None = Field(default=None, description=BASE_OBSERVATIONS_DESC)
    endpoint_id: str | None = None
    command_log: list["CommandLogEntry"] = Field(
        default_factory=list,
        description=(
            "Every command you executed for this step, in order, sent when you set the step "
            "done|skipped (which completes it). Each entry: UTC ts, a short why (title), and the "
            "exact command line. Empty only if the step ran no commands. When notes_required=true, "
            "also send notes_old_string + notes_new_string (or no_new_notes=true) on that same done|skipped call."
        ),
    )


class AdvancePhaseRequest(StrictRequest):
    skip_optional: bool = False
    phase_id: str | None = Field(
        default=None,
        description=(
            "Optional. When set to a phase id that is in modify mode and not the "
            "current phase, this call closes modify mode for that phase (requires "
            "every non-disabled step in that phase to be finished). When None or "
            "equal to the current phase, this is a normal advance."
        ),
    )


class ScriptKeyLine(StrictRequest):
    """A line of the attached script that matters. The server copies the code
    from `source` itself (a call wrapped over several lines is copied whole)."""

    line: int = Field(description="1-based line number in `source`.")
    why: str = Field(description="What this line does, in a few plain words (max 15), e.g. 'TLS handshake with chosen SNI'.")
    values: str | None = Field(
        default=None,
        description="Runtime values the code doesn't show (max 40 words), e.g. 'looped over 7 SNIs: a.x, b.x, ...'.",
    )


class CommandLogScript(StrictRequest):
    """The script a command ran (python, bash, ... that you wrote or used).
    Give EITHER `sha256` of a file you uploaded to this step (preferred — costs
    no tokens for the source) OR the inline `source` (fine for tiny scripts)."""

    sha256: str | None = Field(
        default=None,
        description="Hash returned by POST /workflow/phases/{phase_id}/steps/{step_id}/scripts "
        "(full or first 12+ chars). Preferred over `source`.",
    )
    source: str | None = Field(default=None, description="The full script exactly as run (max 256 KiB), if not uploaded.")
    name: str | None = Field(
        default=None, description="Script file name, e.g. sni_probe.py. Optional with sha256 (the upload's name is used)."
    )
    key_lines: list[ScriptKeyLine] = Field(
        description="The 2-5 lines that matter: network calls, payloads, file writes (max 12)."
    )


class CommandLogEntry(StrictRequest):
    """One command you ran against the target. Calls to shiftGRID don't belong here."""

    ts: str = Field(
        description="When you ran it: UTC ISO-8601 with milliseconds, e.g. 2026-11-11T14:03:22.481Z "
        "(`date -u +%Y-%m-%dT%H:%M:%S.%3NZ`). Record it at execution time, not at finish time."
    )
    title: str = Field(
        description="Why you ran it, in ~10 plain words (max 15), e.g. 'Check which TLS versions the server accepts'."
    )
    command: str = Field(
        description="The exact command line as executed — verbatim, all flags and arguments, not a paraphrase. "
        "For a script: how you invoked it, e.g. `python3 sni_probe.py 10.0.0.5 443`."
    )
    script: CommandLogScript | None = Field(
        default=None,
        description="Required when the command ran a script you wrote (incl. heredocs / python -c): its source + key lines.",
    )


class FinishStepRequest(NotesEditFields):
    """Body for POST /workflow/.../finish. Carry `command_log`: every command you
    executed for this step (the operator reviews it in the UI). `status` and
    `observations` may be sent here instead of a separate PUT. Add the notes diff
    fields only when `notes_required=True`."""

    status: Literal["done", "skipped"] | None = Field(
        default=None, description="Optional: set the step's status in this same call."
    )
    observations: str | None = Field(
        default=None, description="Optional: record the step's observations in this same call."
    )
    base_observations: str | None = Field(default=None, description=BASE_OBSERVATIONS_DESC)
    command_log: list[CommandLogEntry] = Field(
        default_factory=list,
        description="Every command you executed for this step, in order. Empty only if the step ran no commands.",
    )


class UnfocusEndpointRequest(NotesEditFields):
    """Body for POST /endpoint/{id}/unfocus. A notes diff is optional here."""


class FinishCheckRequest(NotesEditFields):
    """Optional body for POST /check/{id}/finish. `status` and `observations` may
    be sent here instead of separate PUTs. A notes diff is accepted too; it is
    required (when notes_required=true) only if this call sets a
    passed|warning|vulnerable status on a global check."""

    status: Literal["failed", "passed", "warning", "vulnerable", "not applicable"] | None = Field(
        default=None, description="Optional: record the result in this same call."
    )
    observations: str | None = Field(
        default=None, description="Optional: record the observations in this same call."
    )
    base_observations: str | None = Field(default=None, description=BASE_OBSERVATIONS_DESC)


class FinishEndpointRequest(NotesEditFields):
    """Optional body for POST /endpoint/{id}/finish. `observations` may be sent
    here instead of a separate PUT. When notes_required=true, a notes diff or
    `no_new_notes=true` is needed."""

    observations: str | None = Field(
        default=None, description="Optional: record the endpoint's observations in this same call."
    )
    base_observations: str | None = Field(default=None, description=BASE_OBSERVATIONS_DESC)


class CheckDecision(StrictRequest):
    """Your decision for one check assigned to the endpoint."""

    check_id: str
    run: bool = Field(description="true = this check will be tested on this endpoint; false = it does not apply.")
    reason: str | None = Field(
        default=None,
        description="Required when run=false: why this check does not apply to THIS endpoint (stored as its observation).",
    )


class AdjustChecksRequest(StrictRequest):
    """Body for POST /endpoint/{id}/checks-adjusted: one decision for EVERY check
    assigned to the endpoint. Think about each one: does it apply here?"""

    decisions: list[CheckDecision] = Field(
        description="Exactly one entry per assigned check (GET /api/v1/endpoint/{id} lists them in checklist_links)."
    )


class AddCredentialRequest(StrictRequest):
    username: str = ""
    password: str = ""
    observations: str = ""
    source: str = "ai"


class EditNotesRequest(StrictRequest):
    """Edit-tool style notes update: replace one occurrence of `old_string`
    with `new_string`. `old_string` must match the current notes verbatim
    and uniquely — re-read GET /api/v1/notes first if unsure. Edits that
    would alter the <immutable>…</immutable> header are rejected."""

    old_string: str
    new_string: str


class SetInfoRequest(StrictRequest):
    info: str


class CreateFindingRequest(StrictRequest):
    title: str = Field(min_length=1)
    severity: str = "info"
    description: str = ""
    recommendation: str = ""


class UpdateFindingRequest(StrictRequest):
    title: str | None = None
    severity: str | None = None
    description: str | None = None
    recommendation: str | None = None


# -------- misc responses --------

class AdvancePhaseResponse(BaseModel):
    current_phase: str
    advanced: bool
    # When the phase was configured to run again, `advanced` is False and the
    # phase's steps were reset for another run; `run_notice` carries the nudge.
    looped: bool = False
    run_notice: str | None = None


class DeleteResponse(BaseModel):
    removed: bool


class ErrorResponse(BaseModel):
    detail: str


# UpdateCheckStatusRequest refers to CommandLogEntry, defined further down.
UpdateCheckStatusRequest.model_rebuild()
