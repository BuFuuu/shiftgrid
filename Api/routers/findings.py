from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse

from Application import ProjectService

from ..deps import require_loaded, require_agent, Agent
from ..hints import suggest
from ..schemas import (
    EvidenceSourceType,
    _AGENT_COMPOSED_DESC,
    CreatedFinding,
    CreateFindingRequest,
    DeleteResponse,
    RawCaptureMeta,
    Finding,
    SavedFinding,
    UpdateFindingRequest,
)
from .._common import _read_artifact_upload, _read_raw_capture_upload

router = APIRouter()


@router.get("/findings", response_model=list[Finding])
def list_findings(service: ProjectService = Depends(require_loaded)):
    return service.current.findings


@router.get("/finding/{finding_id}", response_model=Finding)
def get_finding(finding_id: str, service: ProjectService = Depends(require_loaded)):
    f = service.current.get_finding(finding_id)
    if f is None:
        raise HTTPException(status_code=404, detail=f"unknown finding {finding_id}")
    return f


@router.post("/finding", response_model=CreatedFinding, status_code=201)
def create_finding(
    body: CreateFindingRequest,
    service: ProjectService = Depends(require_loaded),
    agent: Agent = Depends(require_agent),
):
    p = service.current
    f = p.add_finding(body.title, severity=body.severity, description=body.description, recommendation=body.recommendation)
    service.save(p)
    return {**f, "suggestions": suggest("finding_created", p, agent, f["id"], finding=f)}


@router.put("/finding/{finding_id}", response_model=SavedFinding)
def update_finding(
    finding_id: str,
    body: UpdateFindingRequest,
    service: ProjectService = Depends(require_loaded),
):
    p = service.current
    try:
        f = p.update_finding(finding_id, **body.model_dump(exclude_unset=True))
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    service.save(p)
    return f


@router.delete("/finding/{finding_id}", response_model=DeleteResponse)
def delete_finding(finding_id: str, service: ProjectService = Depends(require_loaded)):
    p = service.current
    removed = p.remove_finding(finding_id)
    service.save(p)
    return DeleteResponse(removed=removed)


@router.post(
    "/finding/{finding_id}/raw-captures",
    response_model=RawCaptureMeta,
    status_code=201,
    summary="Add Finding Raw Capture (multipart/form-data — verbatim 3rd-party bytes: tool output, screenshots, HTTP responses, logs. Set agent_composed=false to attest. For a PoC or script you wrote, use .../artifacts instead.)",
)
def add_finding_raw_capture(
    finding_id: str,
    file: UploadFile = File(
        ...,
        description="The raw capture file, sent as multipart/form-data. Post the bytes "
        "directly — do NOT base64-encode and do NOT wrap in JSON. E.g. curl -F 'file=@shot.png'.",
    ),
    source_type: EvidenceSourceType = Form(
        ...,
        description="Origin of the bytes: tool_output, screenshot, log, raw_response, "
        "config, file_content, or other. Self-written summaries go in the finding, not here.",
    ),
    description: str = Form(
        ...,
        min_length=1,
        description="What this capture shows and why it matters as evidence. Shown next to the file.",
    ),
    agent_composed: bool = Form(True, description=_AGENT_COMPOSED_DESC),
    name: str | None = Form(
        None, description="Optional override for the stored filename; defaults to the uploaded file's name."
    ),
    service: ProjectService = Depends(require_loaded),
):
    """Attach raw 3rd-party output to a finding. A PoC or script you wrote goes to
    .../artifacts instead. Upload the file as multipart/form-data — the bytes are stored
    verbatim, no base64."""
    fname, data, mime = _read_raw_capture_upload(file, agent_composed)
    p = service.current
    try:
        entry = p.add_finding_evidence(
            finding_id,
            name or fname,
            data,
            mime_type=mime,
            source_type=source_type,
            description=description,
        )
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    service.save(p)
    return entry


@router.post(
    "/finding/{finding_id}/artifacts",
    response_model=RawCaptureMeta,
    status_code=201,
    summary="Add Finding Artifact (multipart/form-data — a PoC, exploit, payload or write-up you authored for this finding)",
)
def add_finding_artifact(
    finding_id: str,
    file: UploadFile = File(
        ...,
        description="The file you authored (PoC, exploit, payload, helper script, ...), "
        "sent as multipart/form-data: curl -F 'file=@poc.html'. No attestation — posting "
        "it here declares it your own work.",
    ),
    description: str = Form(
        ...,
        min_length=1,
        description="What this is and how it evidences the finding. Shown next to the file.",
    ),
    name: str | None = Form(
        None, description="Optional override for the stored filename; defaults to the uploaded file's name."
    ),
    service: ProjectService = Depends(require_loaded),
):
    """Attach something you authored — a PoC, exploit, payload, helper script or
    write-up — to a finding, stored as an 'artifact' and kept distinct from captured
    3rd-party evidence."""
    fname, data, mime = _read_artifact_upload(file)
    p = service.current
    try:
        entry = p.add_finding_evidence(
            finding_id,
            name or fname,
            data,
            mime_type=mime,
            source_type="artifact",
            description=description,
        )
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    service.save(p)
    return entry


@router.get("/finding/{finding_id}/raw-captures/{capture_id}")
def download_finding_raw_capture(
    finding_id: str,
    capture_id: str,
    service: ProjectService = Depends(require_loaded),
):
    p = service.current
    try:
        entry, abs_path = p.get_finding_evidence(finding_id, capture_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    if not abs_path.is_file():
        raise HTTPException(status_code=404, detail="raw capture file missing on disk")
    return FileResponse(
        path=str(abs_path),
        media_type=entry.get("mime_type", "application/octet-stream"),
        filename=entry["name"],
    )
