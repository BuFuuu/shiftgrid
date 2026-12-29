"""Deepdive API. A deepdive is a graph from an origin toward a goal; agents
work it only through these calls (and find the work via GET /work):

  Reason:  POST /deepdive/{id}/reason/focus, then POST /deepdive/{id}/reason
  Explore: POST /deepdive/{id}/intent/{intent_id}/focus, then .../fact
"""
from __future__ import annotations

from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse

from Application import ProjectService
from Domain.project.deepdive import DEEPDIVE_STATUSES, deepdive_summary, missing_intents

from ..deps import require_loaded, require_agent, Agent
from ..schemas import NextAction, RawCaptureMeta, EvidenceSourceType, _AGENT_COMPOSED_DESC
from ..deepdive_schemas import (
    AcceptDeepdiveRequest,
    CloseDeepdiveRequest,
    CreateDeepdiveRequest,
    DeepdiveDetail,
    DeepdiveSummary,
    FocusReasonRequest,
    ReasonRequest,
    RecordFactRequest,
    SetMaxIntentsRequest,
    SuggestDeepdiveRequest,
)
from ..hints import ACCEPT_DEEPDIVE_EXAMPLE, OUTSIDE_THE_BOX, REPHRASE_DEEPDIVE
from .._common import (
    _domain_error,
    _notes_gate_if,
    _read_artifact_upload,
    _read_raw_capture_upload,
)

router = APIRouter()


def _summary(dd: dict, p) -> dict:
    s = deepdive_summary(dd)
    return {
        "id": dd["id"],
        "title": dd["title"],
        "goal": dd["goal"],
        "status": dd["status"],
        "needs_reasoning": s["needs_reasoning"],
        "missing_intents": s["missing_intents"],
        "reason_focused_by": s["reason_focused_by"],
        "intents": s["intents"],
        "fact_count": s["fact_count"],
        "max_intents": p.intent_budget(dd),
    }


def _next(dd: dict, agent: Agent) -> NextAction:
    """The next call for this agent on this deepdive."""
    did = dd["id"]
    base = f"/api/v1/deepdive/{did}"
    if dd["status"] == "suggested":
        return NextAction(
            action="decide_suggestion", method="POST", path=f"{base}/accept",
            why=("shiftGRID" if dd.get("lead") else "A worker") + " suggested this deepdive. The planner or operator accepts it "
                f"(POST {base}/accept) or dismisses it (POST {base}/dismiss with a reason). " + REPHRASE_DEEPDIVE,
            example_body=dict(ACCEPT_DEEPDIVE_EXAMPLE),
        )
    if dd["status"] != "active":
        return NextAction(action="ask_for_work", method="GET", path="/api/v1/work",
                          why=f"this deepdive is {dd['status']}; nothing left to do here")
    holder = dd.get("reason_focused_by") or {}
    missing = missing_intents(dd)
    if missing and agent.role != "worker" and holder.get("id") in (None, agent.id):
        return NextAction(
            action="plan_deepdive", method="POST", path=f"{base}/reason",
            why=f"Plan before you explore: comb the origin for every open or untried thread and add {missing} more "
                "intent(s), each a different way to reach the goal or a thread it names. " + OUTSIDE_THE_BOX +
                "Then explore them and the direct attempt, one by one.",
            example_body={"plan": "1) … 2) …", # The same title each time: copied as it is, it is refused as a duplicate.
                          "intents": [{"title": "<one concrete way, as a short instruction>"}] * max(missing, 2)},
        )
    if holder.get("id") == agent.id:
        return NextAction(
            action="submit_reasoning", method="POST", path=f"{base}/reason",
            why="You hold the Reason task: re-read the origin and every fact, make each open or untried thread an "
                "intent (miss none), drop open ones, "
                "update the plan, or complete it with the facts that prove the goal. " + OUTSIDE_THE_BOX.rstrip(),
            example_body={"plan": "1) … 2) …", "intents": [{"title": "Try X", "from_facts": ["f1"]}]},
        )
    summary = deepdive_summary(dd)
    if summary["needs_reasoning"] and not holder and not missing:
        return NextAction(action="focus_reasoning", method="POST", path=f"{base}/reason/focus",
                          why="New facts arrived since the last reasoning.")
    for intent in dd.get("intents", []):
        if intent.get("status") == "focused" and (intent.get("focused_by") or {}).get("id") == agent.id:
            return NextAction(
                action="record_fact", method="POST", path=f"{base}/intent/{intent['id']}/fact",
                why="Explore your intent, then write back one fact (what you found).",
                example_body={"text": "What you found, as one confirmed observation.", "command_log": []},
            )
    for intent in dd.get("intents", []):
        if intent.get("status") == "open" and not missing:
            return NextAction(action="focus_intent", method="POST", path=f"{base}/intent/{intent['id']}/focus",
                              why=f"Open intent: {intent['title']}")
    return NextAction(action="ask_for_work", method="GET", path="/api/v1/work",
                      why="The planner adds the first intents; GET /work for something else." if missing else
                      "Every intent here is taken or explored; GET /work for something else.")


def _detail(dd: dict, agent: Agent, p) -> dict:
    return {
        **_summary(dd, p),
        "origin": dd.get("origin", ""),
        "why": dd.get("why", ""),
        "plan": dd.get("plan", ""),
        "endpoint_ids": dd.get("endpoint_ids", []),
        "outcome": dd.get("outcome"),
        "proof_fact_ids": dd.get("proof_fact_ids", []),
        "intent_list": dd.get("intents", []),
        # The command logs stay out of this view: reasoning reads facts, not
        # tool output, so the planner's context stays small.
        "fact_list": [{**f, "command_count": len(f.get("command_log") or [])} for f in dd.get("facts", [])],
        "next": _next(dd, agent),
    }


def _get(p, deepdive_id: str) -> dict:
    dd = p.get_deepdive(deepdive_id)
    if dd is None:
        raise HTTPException(status_code=404, detail=f"unknown deepdive {deepdive_id}")
    return dd


@router.get("/deepdives", response_model=list[DeepdiveSummary])
def list_deepdives(
    status: str | None = Query(None, description="Only this status: " + ", ".join(DEEPDIVE_STATUSES)),
    service: ProjectService = Depends(require_loaded),
):
    """All deepdives, oldest first (summaries; GET /deepdive/{id} for the graph)."""
    if status is not None and status not in DEEPDIVE_STATUSES:
        raise HTTPException(status_code=400, detail=f"status must be one of: {', '.join(DEEPDIVE_STATUSES)}")
    p = service.current
    return [_summary(d, p) for d in p.deepdives if status is None or d["status"] == status]


@router.post("/deepdives", response_model=DeepdiveDetail, status_code=201)
def create_deepdive(
    body: CreateDeepdiveRequest,
    service: ProjectService = Depends(require_loaded),
    agent: Agent = Depends(require_agent),
):
    """Start a deepdive (planner). It begins with one bootstrap intent that tries
    the goal directly. Add the other directions (POST .../reason) before any is explored. Workers suggest instead: POST /deepdives/suggest."""
    p = service.current
    try:
        dd = p.create_deepdive(body.title, body.goal, origin=body.origin, endpoint_ids=body.endpoint_ids,
                               max_intents=body.max_intents, agent=agent.tag())
    except ValueError as e:
        raise _domain_error(e)
    service.save(p)
    return _detail(dd, agent, p)


@router.post("/deepdives/suggest", response_model=DeepdiveDetail, status_code=201)
def suggest_deepdive(
    body: SuggestDeepdiveRequest,
    service: ProjectService = Depends(require_loaded),
    agent: Agent = Depends(require_agent),
):
    """Suggest a deepdive (worker): something you saw is worth following in
    depth. The planner or operator accepts or dismisses it."""
    p = service.current
    try:
        dd = p.create_deepdive(body.title, body.goal, origin=body.origin, endpoint_ids=body.endpoint_ids,
                               agent=agent.tag(), suggested=True, why=body.why)
    except ValueError as e:
        raise _domain_error(e)
    service.save(p)
    return _detail(dd, agent, p)


@router.get("/deepdive/{deepdive_id}", response_model=DeepdiveDetail)
def get_deepdive(
    deepdive_id: str,
    service: ProjectService = Depends(require_loaded),
    agent: Agent = Depends(require_agent),
):
    """The whole graph: origin, goal, plan, intents and facts, plus `next`."""
    return _detail(_get(service.current, deepdive_id), agent, service.current)


def _transition(service: ProjectService, agent: Agent, deepdive_id: str, fn) -> dict:
    p = service.current
    _get(p, deepdive_id)
    try:
        fn(p)
    except ValueError as e:
        raise _domain_error(e)
    service.save(p)
    return _detail(p.get_deepdive(deepdive_id), agent, p)


@router.post("/deepdive/{deepdive_id}/accept", response_model=DeepdiveDetail)
def accept_deepdive(deepdive_id: str, body: AcceptDeepdiveRequest, service: ProjectService = Depends(require_loaded),
                    agent: Agent = Depends(require_agent)):
    """Turn a suggestion into an active deepdive (planner). Read it first, then
    send its title, goal and origin rephrased: the observations stay, every
    assumption goes. What the suggestion already says neutrally may stay as it is."""
    return _transition(service, agent, deepdive_id,
                       lambda p: p.accept_deepdive(deepdive_id, agent.tag(), rephrased=body.model_dump()))


@router.post("/deepdive/{deepdive_id}/dismiss", response_model=DeepdiveDetail)
def dismiss_deepdive(deepdive_id: str, body: CloseDeepdiveRequest, service: ProjectService = Depends(require_loaded),
                     agent: Agent = Depends(require_agent)):
    """Decline a suggestion (planner), with a reason."""
    return _transition(service, agent, deepdive_id,
                       lambda p: p.dismiss_deepdive(deepdive_id, body.reason, agent.tag()))


@router.post("/deepdive/{deepdive_id}/abandon", response_model=DeepdiveDetail)
def abandon_deepdive(deepdive_id: str, body: CloseDeepdiveRequest, service: ProjectService = Depends(require_loaded),
                     agent: Agent = Depends(require_agent)):
    """Stop an active deepdive without proving its goal (planner), with a reason.
    Open intents are dropped."""
    return _transition(service, agent, deepdive_id,
                       lambda p: p.abandon_deepdive(deepdive_id, body.reason, agent.tag()))


@router.put("/deepdive/{deepdive_id}/max-intents", response_model=DeepdiveDetail)
def set_max_intents(deepdive_id: str, body: SetMaxIntentsRequest, service: ProjectService = Depends(require_loaded),
                    agent: Agent = Depends(require_agent)):
    """Change the intent budget (planner): raise it when the deepdive is worth
    more exploring. It can't go below what is already used."""
    return _transition(service, agent, deepdive_id,
                       lambda p: p.set_max_intents(deepdive_id, body.max_intents, agent.tag()))


@router.post("/deepdive/{deepdive_id}/reason/focus", response_model=DeepdiveDetail)
def focus_reasoning(deepdive_id: str, body: FocusReasonRequest | None = Body(None),
                    service: ProjectService = Depends(require_loaded), agent: Agent = Depends(require_agent)):
    """Claim the Reason task. Only one agent reasons about a deepdive at a time
    (two would add duplicate intents); a second claim is refused 409 unless
    `take_over` is true."""
    take_over = bool(body and body.take_over)
    return _transition(service, agent, deepdive_id,
                       lambda p: p.focus_reasoning(deepdive_id, agent.tag(), take_over=take_over))


@router.post("/deepdive/{deepdive_id}/reason/release", response_model=DeepdiveDetail)
def release_reasoning(deepdive_id: str, service: ProjectService = Depends(require_loaded),
                      agent: Agent = Depends(require_agent)):
    """Give the Reason task back without submitting anything."""
    return _transition(service, agent, deepdive_id, lambda p: p.release_reasoning(deepdive_id, agent.tag()))


@router.post("/deepdive/{deepdive_id}/reason", response_model=DeepdiveDetail)
def submit_reasoning(deepdive_id: str, body: ReasonRequest, service: ProjectService = Depends(require_loaded),
                     agent: Agent = Depends(require_agent)):
    """Commit one Reason: is the goal met (send `complete` with the facts that
    prove it), which intents to explore next (`intents`, each growing from
    facts), which open ones to drop, and the updated `plan`. All or nothing.
    An active deepdive must keep at least one open intent — otherwise complete
    or abandon it. Releases the Reason task."""
    return _transition(service, agent, deepdive_id, lambda p: p.submit_reasoning(
        deepdive_id, agent.tag(),
        plan=body.plan,
        new_intents=[i.model_dump() for i in body.intents],
        drop_intent_ids=body.drop_intents,
        complete=body.complete.model_dump() if body.complete else None,
    ))


@router.post("/deepdive/{deepdive_id}/intent/{intent_id}/focus", response_model=DeepdiveDetail)
def focus_intent(deepdive_id: str, intent_id: str, service: ProjectService = Depends(require_loaded),
                 agent: Agent = Depends(require_agent)):
    """Claim an open intent to explore it (one focused intent per agent)."""
    return _transition(service, agent, deepdive_id,
                       lambda p: p.focus_intent(deepdive_id, intent_id, agent.tag()))


@router.post("/deepdive/{deepdive_id}/intent/{intent_id}/unfocus", response_model=DeepdiveDetail)
def unfocus_intent(deepdive_id: str, intent_id: str, service: ProjectService = Depends(require_loaded),
                   agent: Agent = Depends(require_agent)):
    """Give an intent back unexplored."""
    return _transition(service, agent, deepdive_id,
                       lambda p: p.unfocus_intent(deepdive_id, intent_id, agent.tag()))


@router.post("/deepdive/{deepdive_id}/intent/{intent_id}/fact", response_model=DeepdiveDetail, status_code=201)
def record_fact(deepdive_id: str, intent_id: str, body: RecordFactRequest,
                service: ProjectService = Depends(require_loaded), agent: Agent = Depends(require_agent)):
    """Write back what exploring this intent found: exactly one fact. That
    finishes the intent and makes the deepdive need reasoning again. Send the
    commands you ran as `command_log`. No notes diff is needed: GET /notes shows
    every deepdive's facts by itself (`deepdives`). One is applied if you send it."""
    p = service.current
    _get(p, deepdive_id)
    try:
        p.active_intent(deepdive_id, intent_id)
    except ValueError as e:
        raise _domain_error(e)
    entries = [e.model_dump(exclude_none=True) for e in body.command_log]
    try:
        command_log = p.validate_fact_command_log(deepdive_id, intent_id, entries) if entries else []
    except ValueError as e:
        raise HTTPException(status_code=400, detail={"error": "command_log_rejected", "message": str(e)})
    try:
        with _notes_gate_if(p, False, body):
            p.record_fact(deepdive_id, intent_id, body.text, agent.tag(), endpoint_ids=body.endpoint_ids,
                          replaces=body.replaces, command_log=command_log)
    except ValueError as e:
        raise _domain_error(e)
    service.save(p)
    return _detail(p.get_deepdive(deepdive_id), agent, p)


@router.post(
    "/deepdive/{deepdive_id}/fact/{fact_id}/raw-captures",
    response_model=RawCaptureMeta,
    status_code=201,
    summary="Add Fact Raw Capture (multipart/form-data — verbatim 3rd-party bytes: tool output, screenshots, HTTP responses, logs. Set agent_composed=false to attest. For a PoC or script you wrote, use .../artifacts instead.)",
)
def add_fact_raw_capture(
    deepdive_id: str,
    fact_id: str,
    file: UploadFile = File(
        ...,
        description="The raw capture file, sent as multipart/form-data. Post the bytes "
        "directly — do NOT base64-encode and do NOT wrap in JSON. E.g. curl -F 'file=@resp.txt'.",
    ),
    source_type: EvidenceSourceType = Form(
        ...,
        description="Origin of the bytes: tool_output, screenshot, log, raw_response, "
        "config, file_content, or other. The fact text itself stays in the fact, not here.",
    ),
    description: str = Form(
        ...,
        min_length=1,
        description="What this capture shows and why it backs the fact. Shown next to the file.",
    ),
    agent_composed: bool = Form(True, description=_AGENT_COMPOSED_DESC),
    name: str | None = Form(
        None, description="Optional override for the stored filename; defaults to the uploaded file's name."
    ),
    service: ProjectService = Depends(require_loaded),
    agent: Agent = Depends(require_agent),
):
    """Attach raw 3rd-party output (tool stdout, screenshot, log, HTTP response) to a
    deepdive fact, as the evidence behind it. A PoC or script you wrote goes to
    .../artifacts instead. Upload the file as multipart/form-data — bytes stored verbatim."""
    fname, data, mime = _read_raw_capture_upload(file, agent_composed)
    p = service.current
    try:
        entry = p.add_deepdive_fact_evidence(
            deepdive_id, fact_id, name or fname, data,
            mime_type=mime, source_type=source_type, description=description,
        )
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    service.save(p)
    return entry


@router.post(
    "/deepdive/{deepdive_id}/fact/{fact_id}/artifacts",
    response_model=RawCaptureMeta,
    status_code=201,
    summary="Add Fact Artifact (multipart/form-data — a PoC, exploit, payload or write-up you authored for this fact)",
)
def add_fact_artifact(
    deepdive_id: str,
    fact_id: str,
    file: UploadFile = File(
        ...,
        description="The file you authored (PoC, exploit, payload, helper script, ...), "
        "sent as multipart/form-data: curl -F 'file=@poc.html'. No attestation — posting "
        "it here declares it your own work.",
    ),
    description: str = Form(
        ...,
        min_length=1,
        description="What this is and how it relates to the fact. Shown next to the file.",
    ),
    name: str | None = Form(
        None, description="Optional override for the stored filename; defaults to the uploaded file's name."
    ),
    service: ProjectService = Depends(require_loaded),
    agent: Agent = Depends(require_agent),
):
    """Attach something you authored — a PoC, exploit, payload, helper script or
    write-up — to a deepdive fact, stored as an 'artifact' and kept distinct from
    captured 3rd-party evidence."""
    fname, data, mime = _read_artifact_upload(file)
    p = service.current
    try:
        entry = p.add_deepdive_fact_evidence(
            deepdive_id, fact_id, name or fname, data,
            mime_type=mime, source_type="artifact", description=description,
        )
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    service.save(p)
    return entry


@router.get("/deepdive/{deepdive_id}/fact/{fact_id}/raw-captures/{capture_id}")
def download_fact_evidence(
    deepdive_id: str,
    fact_id: str,
    capture_id: str,
    service: ProjectService = Depends(require_loaded),
):
    """Download a file attached to a fact (a raw capture or an artifact)."""
    p = service.current
    try:
        entry, abs_path = p.get_deepdive_fact_evidence(deepdive_id, fact_id, capture_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    if not abs_path.is_file():
        raise HTTPException(status_code=404, detail="evidence file missing on disk")
    return FileResponse(abs_path, media_type=entry.get("mime_type", "application/octet-stream"),
                        filename=entry["name"])
