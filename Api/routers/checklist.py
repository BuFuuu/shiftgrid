from __future__ import annotations

import copy
import random

from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse

from Application import ProjectService
from Domain import RunAgainError
from Domain.command_log import target_commands

from ..deps import require_loaded, require_agent, Agent
from ..schemas import (
    ChecklistCategorySummary,
    ChecklistItem,
    ChecklistItemDetail,
    ChecklistItemResult,
    NextAction,
    NoChecksLeft,
    SavedCheck,
    CheckStatusUpdateResponse,
    ChecklistTitleEntry,
    CheckObservation,
    ChecklistObservationsResponse,
    EndpointCheckObservation,
    EndpointChecklistObservationsResponse,
    RawCaptureMeta,
    EvidenceSourceType,
    _AGENT_COMPOSED_DESC,
    UpdateCheckObservationsRequest,
    UpdateCheckStatusRequest,
    FinishCheckResponse,
    FinishCheckRequest,
    SetRunsRequest,
    CheckRunsResponse,
)
from ..catalog import MOMENTS
from ..hints import suggest
from ..roles import next_for_role
from .._common import (
    _notes_gate_if,
    _auto_focus_check,
    _domain_error,
    _endpoint_loop_next,
    _guard_observation_overwrite,
    _held_check_next,
    _scope_item_results,
    _read_artifact_upload,
    _read_raw_capture_upload,
    next_step_to_action,
)


# Status values that count as "the agent actually tested this check". Every check
# needs its command_log for these. When `notes_required=True`, a
# global check needs a notes diff for them; failing or not-applicable doesn't (no
# new knowledge), and an endpoint's checks don't (finishing the endpoint does).
_TESTED_STATUSES = ("passed", "warning", "vulnerable")

router = APIRouter()


@router.get("/checklist", response_model=list[ChecklistItem])
def get_checklist(service: ProjectService = Depends(require_loaded)):
    """Every check with its FULL result matrix — a per-endpoint check embeds one
    result per endpoint, so this is the heaviest read in the API and grows with
    endpoint count. Only call it when you truly need the whole matrix at once.
    For the catalog use GET /checklist/titles; for one endpoint's results use
    GET /checklist/filter?endpoint_id=… or GET /check/{check_id}?endpoint_id=…."""
    return service.current.active_checklist


@router.get("/checklist/categories", response_model=list[ChecklistCategorySummary])
def list_checklist_categories(service: ProjectService = Depends(require_loaded)):
    """Return the categories present in the project checklist with item counts."""
    p = service.current
    seen: dict[str, dict] = {}
    out: list[dict] = []
    for item in p.active_checklist:
        cat_id = item.get("category", "uncategorized")
        entry = seen.get(cat_id)
        if entry is None:
            entry = {
                "id": cat_id,
                "name": item.get("category_name", "Uncategorized"),
                "count": 0,
            }
            seen[cat_id] = entry
            out.append(entry)
        entry["count"] += 1
    return out


@router.get("/checklist/titles", response_model=list[ChecklistTitleEntry])
def list_checklist_titles(
    left_out: bool = Query(False, description="List the checks the fast checklist leaves out instead."),
    service: ProjectService = Depends(require_loaded),
):
    """Return only the id/title/scope/category for each check in the checklist.
    With left_out=true: the checks the fast checklist leaves out. Focusing a
    global one brings it back."""
    p = service.current
    return [
        {
            "id": item["id"],
            "title": item.get("title", item["id"]),
            "scope": item.get("scope", "global"),
            "category": item.get("category", "uncategorized"),
            "category_name": item.get("category_name", "Uncategorized"),
        }
        for item in ([c for c in p.checklist if c.get("left_out")] if left_out else p.active_checklist)
    ]


@router.get("/checklist/observations", response_model=ChecklistObservationsResponse)
def list_global_check_observations(service: ProjectService = Depends(require_loaded)):
    """All observations from global-scope checks in one call: a flat list of
    {check_id, observations}, one per global check. Nothing else."""
    p = service.current
    out = []
    for item in p.active_checklist:
        if item.get("scope") != "global":
            continue
        r = (item.get("results") or {}).get("_global") or {}
        out.append(CheckObservation(check_id=item["id"], observations=r.get("observations", "")))
    return ChecklistObservationsResponse(observations=out)


@router.get("/checklist/observations/endpoints", response_model=EndpointChecklistObservationsResponse)
def list_endpoint_check_observations(service: ProjectService = Depends(require_loaded)):
    """All observations from per-endpoint checks in one call: a flat list of
    {check_id, endpoint_id, observations}, one entry per (check, endpoint) result.
    Nothing else."""
    p = service.current
    out = []
    for item in p.active_checklist:
        if item.get("scope") != "per_endpoint":
            continue
        for endpoint_id, r in (item.get("results") or {}).items():
            out.append(EndpointCheckObservation(
                check_id=item["id"],
                endpoint_id=endpoint_id,
                observations=(r or {}).get("observations", ""),
            ))
    return EndpointChecklistObservationsResponse(observations=out)


@router.get("/checklist/next", response_model=ChecklistItemDetail | NoChecksLeft)
def next_pending_global_check(
    service: ProjectService = Depends(require_loaded),
    agent: Agent = Depends(require_agent),
):
    """Return one random check with scope=global and status=pending — i.e. the next task for the tester.
    When none is left: a `message` saying so and `next`, the call that goes on from there."""
    p = service.current
    candidates = [
        item for item in p.active_checklist
        if item.get("scope") == "global"
        and (item.get("results", {}) or {}).get("_global", {}).get("status", "pending") == "pending"
    ]
    if not candidates:
        wf = service.workflow_for(p)
        ns = p.resolve_next_step(wf)
        action = _held_check_next(p, agent) or next_for_role(agent.role, ns, next_step_to_action(ns, p, wf), wf)
        return NoChecksLeft(next=action)
    return random.choice(candidates)


@router.get("/checklist/filter", response_model=list[ChecklistItem])
def filter_checklist(
    status: list[str] | None = Query(None, description="Repeatable. Match if any result has one of these statuses."),
    scope: str | None = Query(None, description="'global' or 'per_endpoint'"),
    category: list[str] | None = Query(None, description="Repeatable. Match by category id."),
    endpoint_id: str | None = Query(None, description="Restrict status match to this endpoint's result."),
    service: ProjectService = Depends(require_loaded),
):
    """Filter the checklist by status / scope / category, mirroring the UI filter.
    Leaves out each check's description and examples: GET /check/{check_id} has them."""
    p = service.current
    out = []
    for item in p.active_checklist:
        if scope and item.get("scope") != scope:
            continue
        if category and item.get("category", "uncategorized") not in category:
            continue
        if status:
            results = item.get("results", {}) or {}
            if endpoint_id:
                r = results.get(endpoint_id) or {}
                if r.get("status", "pending") not in status:
                    continue
            else:
                statuses = [r.get("status", "pending") for r in results.values()] or ["pending"]
                if not any(s in status for s in statuses):
                    continue
        # When the caller named an endpoint, hand back only that endpoint's result
        # instead of the full per-endpoint matrix.
        out.append(_scope_item_results(item, endpoint_id) if endpoint_id else item)
    return out


@router.get("/check/{check_id}", response_model=ChecklistItemDetail)
def get_check(
    check_id: str,
    endpoint_id: str | None = Query(
        None,
        description="For a per-endpoint check, scope the result to this endpoint — "
        "returns only that endpoint's result instead of the full matrix. Ignored for global checks.",
    ),
    service: ProjectService = Depends(require_loaded),
):
    """One check in full, including the description and examples that say what to test."""
    p = service.current
    try:
        return _scope_item_results(p.get_check(check_id), endpoint_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.put("/check/{check_id}/observations", response_model=SavedCheck, response_model_exclude_none=True)
def put_check_observations(
    check_id: str,
    body: UpdateCheckObservationsRequest,
    service: ProjectService = Depends(require_loaded),
    agent: Agent = Depends(require_agent),
):
    """Record observations on a check. A pending global check (or the endpoint
    of a per-endpoint check) is claimed for you if you hold nothing else."""
    p = service.current
    # Read-before-overwrite: refuse to clobber an existing observation unless the
    # agent echoed back the text it last read (see _guard_observation_overwrite).
    read_path = f"/api/v1/check/{check_id}"
    if body.endpoint_id:
        read_path += f"?endpoint_id={body.endpoint_id}"
    _guard_observation_overwrite(
        p.current_check_observations(check_id, endpoint_id=body.endpoint_id),
        body.observations, body.base_observations,
        field=f"check {check_id} observations",
        read_path=read_path,
    )
    _auto_focus_check(p, check_id, body.endpoint_id, agent)
    r = p.set_check_observations(check_id, body.observations, endpoint_id=body.endpoint_id, agent=agent.tag())
    service.sync_lead(p, check_id, body.endpoint_id, create=())
    service.save(p)
    return SavedCheck(check_id=check_id, endpoint_id=body.endpoint_id, status=r["status"])


@router.put("/check/{check_id}/runs", response_model=CheckRunsResponse)
def put_check_runs(
    check_id: str,
    body: SetRunsRequest,
    service: ProjectService = Depends(require_loaded),
):
    """Set how many times this check must be worked before it can settle. Accepts
    a positive int (capped at 20) or 'indefinite' for an unbounded loop; 1 = once."""
    p = service.current
    try:
        p.set_check_runs(check_id, body.runs)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    service.save(p)
    return CheckRunsResponse(check_id=check_id, runs=p.check_runs(check_id))


def _require_deepdive_decision(p, check_id: str, body) -> None:
    """A weakness is recorded together with one decision: does it deserve a deepdive?
    Asked here because this is the moment the agent knows enough to answer, and by
    refusing because a reminder is easily passed over. Either answer is fine. Asked
    once per result; the operator sees it on the check."""
    if body.status != "vulnerable" or body.deepdive_decision or p.deepdive_decision(check_id, body.endpoint_id):
        return
    raise HTTPException(status_code=409, detail={
        "error": "deepdive_decision_required",
        "message": (
            "Nothing is saved yet. Before you record this weakness, decide: is it still open how far it leads "
            "(another account, admin rights, other users' data, another system)? Then a deepdive pays off: start=true. "
            "Did you already prove how far it goes, does it stand alone, or does a deepdive cover it? Then start=false. "
            "Send the same call again with `deepdive_decision` and your reason."
        ),
        "fix": {"example_body": {"status": "vulnerable", "...": "everything you just sent",
                                 "deepdive_decision": {"start": True, "reason": "what is still open, or why not"}}},
    })


def _start_deepdive_next(check_id: str, endpoint_id: str | None, agent) -> NextAction:
    """The call that follows a yes. The text names ids, never what an agent wrote."""
    worker = agent.role == "worker"
    example = {"title": "short name of the lead", "origin": f"check {check_id}: what you proved so far",
               "goal": "what is still open and would show the real impact"}
    if endpoint_id:
        example["endpoint_ids"] = [endpoint_id]
    if worker:
        example["why"] = "what you saw that makes it worth it"
    return NextAction(
        action="suggest_deepdive" if worker else "start_deepdive", method="POST",
        path="/api/v1/deepdives/suggest" if worker else "/api/v1/deepdives",
        why="You decided that this weakness deserves a deepdive. " + (
            "Suggest it to the planner, then go on." if worker else
            "Start it now, while you have the details. GET /api/v1/workflow/now leads you back afterwards."),
        example_body=example,
    )


def _guard_check_observations(p, check_id: str, endpoint_id: str | None, observations, base) -> None:
    if observations is None:
        return
    read_path = f"/api/v1/check/{check_id}" + (f"?endpoint_id={endpoint_id}" if endpoint_id else "")
    _guard_observation_overwrite(
        p.current_check_observations(check_id, endpoint_id=endpoint_id),
        observations, base,
        field=f"check {check_id} observations",
        read_path=read_path,
    )


@router.put("/check/{check_id}/status", response_model=CheckStatusUpdateResponse, response_model_exclude_none=True)
def put_check_status(
    check_id: str,
    body: UpdateCheckStatusRequest,
    service: ProjectService = Depends(require_loaded),
    agent: Agent = Depends(require_agent),
):
    """Set a check's status, optionally with its observations in the same call.
    Focus is mandatory, but you rarely need to set it yourself: the first result
    write claims a pending global check (or the endpoint of a per-endpoint
    check) for you — refused only if you already hold another one. Per-endpoint
    checks cannot take `focused` directly; they are claimed via their endpoint.
    Results passed|warning|vulnerable must carry `command_log`: the commands that
    answer THIS check. On an endpoint they must have run after the previous check
    on it was recorded; on a global check, a scan or recon command that answers
    several checks may be logged on each. When the project has `notes_required=True`, a global
    check's passed|warning|vulnerable must also carry `notes_old_string` +
    `notes_new_string`, or `no_new_notes=true`. An endpoint's checks need no diff.
    `vulnerable` also needs a `deepdive_decision`: `start` true or false, and why."""
    p = service.current
    try:
        p._require_endpoint_id_match(p.get_check(check_id), body.endpoint_id)
    except ValueError as e:
        raise _domain_error(e)
    command_log = []
    if body.status in _TESTED_STATUSES:
        if not target_commands([e.model_dump() for e in body.command_log]):
            raise HTTPException(
                status_code=409,
                detail={
                    "error": "command_log_required",
                    "message": (
                        f"a '{body.status}' result needs proof: send `command_log` with every "
                        "command you ran against the target for THIS check, each with the UTC time you ran it "
                        "(`date -u +%Y-%m-%dT%H:%M:%S.%3NZ`)."
                    ),
                    "fix": {
                        "example_body": {
                            "status": body.status,
                            **({"endpoint_id": body.endpoint_id} if body.endpoint_id else {}),
                            "observations": "what you tested and what you saw",
                            "command_log": [{"ts": "2026-11-11T14:03:22.481Z", "title": "Probe login for SQL injection",
                                             "command": "sqlmap -u 'https://host/login' --data 'u=a&p=b' --batch"}],
                        }
                    },
                },
            )
    if body.command_log:
        try:
            entries = [e.model_dump(exclude_none=True) for e in body.command_log]
            command_log = (p.validate_endpoint_check_log(body.endpoint_id, entries) if body.endpoint_id
                           else p.validate_global_check_log(check_id, entries))
        except ValueError as e:
            raise HTTPException(status_code=400, detail={"error": "command_log_rejected", "message": str(e)})
    _require_deepdive_decision(p, check_id, body)
    _guard_check_observations(p, check_id, body.endpoint_id, body.observations, body.base_observations)
    if body.status not in ("pending", "focused"):
        _auto_focus_check(p, check_id, body.endpoint_id, agent)
    needs_notes = body.status in _TESTED_STATUSES and not body.endpoint_id
    # A result status settles a global check (there is no separate finish); for a
    # multi-run check that still has runs left, update_check resets it and raises
    # RunAgainError — persist that reset (and the inline notes diff) before the
    # global handler turns it into the 'looped' response.
    decision = body.deepdive_decision if body.status in ("vulnerable", "warning") else None

    # Read before the update: a result may move the run meter on.
    run = None if body.endpoint_id else p.check_runs_completed(check_id) + 1

    def keep_log():
        if not command_log:
            return
        if body.endpoint_id:
            p.record_endpoint_check_log(check_id, body.endpoint_id, command_log, agent=agent.tag())
        else:
            p.record_global_check_log(check_id, command_log, run, agent=agent.tag())

    def keep_decision():
        if decision:
            p.set_deepdive_decision(check_id, body.endpoint_id, decision.start, decision.reason, agent.tag(), body.status)

    try:
        with _notes_gate_if(p, needs_notes, body):
            try:
                r = p.update_check(
                    check_id, status=body.status, observations=body.observations,
                    endpoint_id=body.endpoint_id, agent=agent.tag(),
                )
            except ValueError as e:
                msg = str(e)
                status_code = 400 if msg.startswith("bad status") else (404 if msg.startswith("unknown") else 409)
                raise HTTPException(status_code=status_code, detail=msg)
    except RunAgainError:
        keep_decision()
        keep_log()
        service.sync_lead(p, check_id, body.endpoint_id, body.status)
        service.save(p)
        raise
    keep_decision()
    keep_log()
    lead = service.sync_lead(p, check_id, body.endpoint_id)
    service.save(p)
    wf = service.workflow_for(p)
    if body.endpoint_id:
        # Per-endpoint check: hand back the endpoint loop's next move.
        next_action = _endpoint_loop_next(p, wf, body.endpoint_id)
    else:
        # Global check: after a claim, point at recording its result. A result
        # settles it (and 'pending' releases it), so then point at the next task.
        next_action = _held_check_next(p, agent) or next_step_to_action(p.resolve_next_step(wf), p, wf)
    if decision and decision.start:
        next_action = _start_deepdive_next(check_id, body.endpoint_id, agent)
    moment = f"check_{body.status}"
    # The risk lives in the checklist definition, not in the project's copy of a check.
    check = service.source_checklist(p).items.get(check_id)
    # Every warning or failed check is its own lead, also several on one endpoint.
    item = (f"{check_id}@{body.endpoint_id}" if body.endpoint_id and body.status in ("warning", "failed")
            else body.endpoint_id or check_id)
    suggestions = (suggest(moment, p, agent, item, check=check, lead=lead)
                   if moment in MOMENTS else [])
    return CheckStatusUpdateResponse(
        next=next_action, suggestions=suggestions,
        check_id=check_id, endpoint_id=body.endpoint_id, status=r["status"],
        observations=(r.get("observations") or None) if body.observations is None else None,
    )


@router.post(
    "/check/{check_id}/raw-captures",
    response_model=RawCaptureMeta,
    status_code=201,
    summary="Put Check Raw Capture (multipart/form-data — verbatim 3rd-party bytes: tool output, screenshots, HTTP responses, logs. Set agent_composed=false to attest. For a PoC or script you wrote, use .../artifacts instead.)",
)
def put_check_raw_capture(
    check_id: str,
    file: UploadFile = File(
        ...,
        description="The raw capture file, sent as multipart/form-data. Post the bytes "
        "directly — do NOT base64-encode and do NOT wrap in JSON. E.g. curl -F 'file=@resp.txt'.",
    ),
    source_type: EvidenceSourceType = Form(
        ...,
        description="Origin of the bytes: tool_output, screenshot, log, raw_response, "
        "config, file_content, or other. Self-written summaries go in observations, not here.",
    ),
    description: str = Form(
        ...,
        min_length=1,
        description="What this capture shows and why it matters. Shown next to the file in the UI.",
    ),
    agent_composed: bool = Form(True, description=_AGENT_COMPOSED_DESC),
    endpoint_id: str | None = Form(
        None, description="For per-endpoint checks, the endpoint this capture belongs to."
    ),
    name: str | None = Form(
        None, description="Optional override for the stored filename; defaults to the uploaded file's name."
    ),
    service: ProjectService = Depends(require_loaded),
    agent: Agent = Depends(require_agent),
):
    """Attach raw 3rd-party output to a check. Upload the file as multipart/form-data —
    the bytes are stored verbatim, no base64. (PUT on the same path still works.)"""
    fname, data, mime = _read_raw_capture_upload(file, agent_composed)
    p = service.current
    _auto_focus_check(p, check_id, endpoint_id, agent)
    entry = p.add_check_evidence(
        check_id,
        name or fname,
        data,
        mime_type=mime,
        endpoint_id=endpoint_id,
        source_type=source_type,
        description=description,
    )
    service.save(p)
    return entry


# Older clients used PUT for this upload; keep it working (hidden from the docs).
router.add_api_route(
    "/check/{check_id}/raw-captures", put_check_raw_capture, methods=["PUT"],
    response_model=RawCaptureMeta, status_code=201, include_in_schema=False,
)


@router.post(
    "/check/{check_id}/artifacts",
    response_model=RawCaptureMeta,
    status_code=201,
    summary="Add Check Artifact (multipart/form-data — a PoC, exploit, payload or write-up you authored for this check)",
)
def put_check_artifact(
    check_id: str,
    file: UploadFile = File(
        ...,
        description="The file you authored (PoC, exploit, payload, helper script, ...), "
        "sent as multipart/form-data: curl -F 'file=@poc.html'. No attestation — posting "
        "it here declares it your own work.",
    ),
    description: str = Form(
        ...,
        min_length=1,
        description="What this is and how it relates to the check — e.g. 'CSRF PoC that "
        "force-books a session'. Shown next to the file in the UI.",
    ),
    endpoint_id: str | None = Form(
        None, description="For per-endpoint checks, the endpoint this artifact belongs to."
    ),
    name: str | None = Form(
        None, description="Optional override for the stored filename; defaults to the uploaded file's name."
    ),
    service: ProjectService = Depends(require_loaded),
    agent: Agent = Depends(require_agent),
):
    """Attach something you authored — a PoC, exploit, payload, helper script or
    write-up — to a check. Unlike /raw-captures this is for your own work: it is
    stored as an 'artifact', kept distinct from captured 3rd-party evidence. Capture
    the underlying tool's raw output too where you can; that is the stronger evidence."""
    fname, data, mime = _read_artifact_upload(file)
    p = service.current
    _auto_focus_check(p, check_id, endpoint_id, agent)
    entry = p.add_check_evidence(
        check_id,
        name or fname,
        data,
        mime_type=mime,
        endpoint_id=endpoint_id,
        source_type="artifact",
        description=description,
    )
    service.save(p)
    return entry


@router.get("/check/{check_id}/raw-captures/{capture_id}")
def download_check_raw_capture(
    check_id: str,
    capture_id: str,
    endpoint_id: str | None = None,
    service: ProjectService = Depends(require_loaded),
):
    p = service.current
    try:
        entry, abs_path = p.get_check_evidence(check_id, capture_id, endpoint_id=endpoint_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    if not abs_path.is_file():
        raise HTTPException(status_code=404, detail="raw capture file missing on disk")
    return FileResponse(
        path=str(abs_path),
        media_type=entry.get("mime_type", "application/octet-stream"),
        filename=entry["name"],
    )
