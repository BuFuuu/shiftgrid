from __future__ import annotations

import copy
import random
from contextlib import nullcontext

from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse

from Application import ProjectService
from Domain import RunAgainError

from ..deps import require_loaded, require_agent, Agent
from ..schemas import (
    ChecklistCategorySummary,
    ChecklistItem,
    ChecklistItemResult,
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
from .._common import (
    _notes_gate,
    _optional_notes_gate,
    _auto_focus_check,
    _domain_error,
    _endpoint_loop_next,
    _guard_observation_overwrite,
    _scope_item_results,
    _update_notes_hint,
    _read_artifact_upload,
    _read_raw_capture_upload,
    next_step_to_action,
)


# Status values that count as "the agent actually tested this check". When
# `notes_required=True`, only transitions to these statuses must carry a
# notes edit — skipping / failing / not-applicable don't (no new knowledge).
_CHECK_STATUS_REQUIRES_NOTES = ("passed", "warning", "vulnerable")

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


@router.get("/checklist/next", response_model=ChecklistItem)
def next_pending_global_check(service: ProjectService = Depends(require_loaded)):
    """Return one random check with scope=global and status=pending — i.e. the next task for the tester."""
    p = service.current
    candidates = [
        item for item in p.active_checklist
        if item.get("scope") == "global"
        and (item.get("results", {}) or {}).get("_global", {}).get("status", "pending") == "pending"
    ]
    if not candidates:
        raise HTTPException(status_code=404, detail="no pending 'global' checks available")
    return random.choice(candidates)


@router.get("/checklist/filter", response_model=list[ChecklistItem])
def filter_checklist(
    status: list[str] | None = Query(None, description="Repeatable. Match if any result has one of these statuses."),
    scope: str | None = Query(None, description="'global' or 'per_endpoint'"),
    category: list[str] | None = Query(None, description="Repeatable. Match by category id."),
    endpoint_id: str | None = Query(None, description="Restrict status match to this endpoint's result."),
    service: ProjectService = Depends(require_loaded),
):
    """Filter the checklist by status / scope / category, mirroring the UI filter."""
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


@router.get("/check/{check_id}", response_model=ChecklistItem)
def get_check(
    check_id: str,
    endpoint_id: str | None = Query(
        None,
        description="For a per-endpoint check, scope the result to this endpoint — "
        "returns only that endpoint's result instead of the full matrix. Ignored for global checks.",
    ),
    service: ProjectService = Depends(require_loaded),
):
    p = service.current
    try:
        return _scope_item_results(p.get_check(check_id), endpoint_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.put("/check/{check_id}/observations", response_model=ChecklistItemResult)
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
    service.save(p)
    return r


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


@router.put("/check/{check_id}/status", response_model=CheckStatusUpdateResponse)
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
    Per-endpoint results passed|warning|vulnerable must carry `command_log`:
    the commands you ran for THIS check, after the previous check on this
    endpoint was recorded. When the project has `notes_required=True` AND the
    status is passed|warning|vulnerable, the body must also carry
    `notes_old_string` + `notes_new_string`."""
    p = service.current
    try:
        p.get_check(check_id)
    except ValueError as e:
        raise _domain_error(e)
    if body.command_log and not body.endpoint_id:
        raise HTTPException(
            status_code=400,
            detail="command_log on this call is for per-endpoint checks; a global check's commands go in its observations and raw captures",
        )
    command_log = []
    if body.endpoint_id and body.status in _CHECK_STATUS_REQUIRES_NOTES:
        if not body.command_log:
            raise HTTPException(
                status_code=409,
                detail={
                    "error": "command_log_required",
                    "message": (
                        f"a per-endpoint '{body.status}' result needs proof: send `command_log` with every "
                        "command you ran for THIS check on THIS endpoint, each with the UTC time you ran it "
                        "(`date -u +%Y-%m-%dT%H:%M:%S.%3NZ`)."
                    ),
                    "fix": {
                        "example_body": {
                            "status": body.status,
                            "endpoint_id": body.endpoint_id,
                            "observations": "what you tested and what you saw",
                            "command_log": [{"ts": "2026-11-11T14:03:22.481Z", "title": "Probe login for SQL injection",
                                             "command": "sqlmap -u 'https://host/login' --data 'u=a&p=b' --batch"}],
                        }
                    },
                },
            )
    if body.command_log:
        try:
            command_log = p.validate_endpoint_check_log(
                body.endpoint_id, [e.model_dump(exclude_none=True) for e in body.command_log]
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail={"error": "command_log_rejected", "message": str(e)})
    _guard_check_observations(p, check_id, body.endpoint_id, body.observations, body.base_observations)
    if body.status not in ("pending", "focused"):
        _auto_focus_check(p, check_id, body.endpoint_id, agent)
    gated = body.status in _CHECK_STATUS_REQUIRES_NOTES
    # A result status settles a global check (there is no separate finish); for a
    # multi-run check that still has runs left, update_check resets it and raises
    # RunAgainError — persist that reset (and the inline notes diff) before the
    # global handler turns it into the 'looped' response.
    try:
        with _notes_gate(p, body.notes_old_string, body.notes_new_string) if gated else nullcontext():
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
        service.save(p)
        raise
    if command_log:
        p.record_endpoint_check_log(check_id, body.endpoint_id, command_log, agent=agent.tag())
    service.save(p)
    wf = service.workflow_for(p)
    if body.endpoint_id:
        # Per-endpoint check: hand back the endpoint loop's next move.
        next_action = _endpoint_loop_next(p, wf, body.endpoint_id)
    else:
        # Global check: recording a result settles it, so point at the next task.
        next_action = next_step_to_action(p.resolve_next_step(wf), p, wf)
    return CheckStatusUpdateResponse(**r, update_notes=_update_notes_hint(p), next=next_action)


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
