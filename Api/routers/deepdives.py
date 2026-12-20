"""Deepdive API. A deepdive is a graph from an origin toward a goal; agents
work it only through these calls (and find the work via GET /work):

  Reason:  POST /deepdive/{id}/reason/focus, then POST /deepdive/{id}/reason
  Explore: POST /deepdive/{id}/intent/{intent_id}/focus, then .../fact
"""
from __future__ import annotations

from fastapi import APIRouter, Body, Depends, HTTPException, Query

from Application import ProjectService
from Domain.project.deepdive import DEEPDIVE_STATUSES, deepdive_summary

from ..deps import require_loaded, require_agent, Agent
from ..schemas import NextAction
from ..deepdive_schemas import (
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
from .._common import _domain_error, _notes_gate

router = APIRouter()


def _summary(dd: dict) -> dict:
    s = deepdive_summary(dd)
    return {
        "id": dd["id"],
        "title": dd["title"],
        "goal": dd["goal"],
        "status": dd["status"],
        "needs_reasoning": s["needs_reasoning"],
        "reason_focused_by": s["reason_focused_by"],
        "intents": s["intents"],
        "fact_count": s["fact_count"],
        "max_intents": dd.get("max_intents", 25),
    }


def _next(dd: dict, agent: Agent) -> NextAction:
    """The next call for this agent on this deepdive."""
    did = dd["id"]
    base = f"/api/v1/deepdive/{did}"
    if dd["status"] == "suggested":
        return NextAction(
            action="decide_suggestion", method="POST", path=f"{base}/accept",
            why="A worker suggested this deepdive. The planner or operator accepts it "
                f"(POST {base}/accept) or dismisses it (POST {base}/dismiss with a reason).",
        )
    if dd["status"] != "active":
        return NextAction(action="ask_for_work", method="GET", path="/api/v1/work",
                          why=f"this deepdive is {dd['status']}; nothing left to do here")
    holder = dd.get("reason_focused_by") or {}
    if holder.get("id") == agent.id:
        return NextAction(
            action="submit_reasoning", method="POST", path=f"{base}/reason",
            why="You hold the Reason task: read the facts, then add intents, drop open ones, "
                "update the plan, or complete it with the facts that prove the goal.",
            example_body={"plan": "1) … 2) …", "intents": [{"title": "Try X", "from_facts": ["f1"]}]},
        )
    summary = deepdive_summary(dd)
    if summary["needs_reasoning"] and not holder:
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
        if intent.get("status") == "open":
            return NextAction(action="focus_intent", method="POST", path=f"{base}/intent/{intent['id']}/focus",
                              why=f"Open intent: {intent['title']}")
    return NextAction(action="ask_for_work", method="GET", path="/api/v1/work",
                      why="Every intent here is taken or explored; GET /work for something else.")


def _detail(dd: dict, agent: Agent) -> dict:
    return {
        **_summary(dd),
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
    return [_summary(d) for d in service.current.deepdives if status is None or d["status"] == status]


@router.post("/deepdives", response_model=DeepdiveDetail, status_code=201)
def create_deepdive(
    body: CreateDeepdiveRequest,
    service: ProjectService = Depends(require_loaded),
    agent: Agent = Depends(require_agent),
):
    """Start a deepdive (planner). It begins with one bootstrap intent that tries
    the goal directly. Workers suggest instead: POST /deepdives/suggest."""
    p = service.current
    try:
        dd = p.create_deepdive(body.title, body.goal, origin=body.origin, endpoint_ids=body.endpoint_ids,
                               max_intents=body.max_intents, agent=agent.tag())
    except ValueError as e:
        raise _domain_error(e)
    service.save(p)
    return _detail(dd, agent)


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
    return _detail(dd, agent)


@router.get("/deepdive/{deepdive_id}", response_model=DeepdiveDetail)
def get_deepdive(
    deepdive_id: str,
    service: ProjectService = Depends(require_loaded),
    agent: Agent = Depends(require_agent),
):
    """The whole graph: origin, goal, plan, intents and facts, plus `next`."""
    return _detail(_get(service.current, deepdive_id), agent)


def _transition(service: ProjectService, agent: Agent, deepdive_id: str, fn) -> dict:
    p = service.current
    _get(p, deepdive_id)
    try:
        fn(p)
    except ValueError as e:
        raise _domain_error(e)
    service.save(p)
    return _detail(p.get_deepdive(deepdive_id), agent)


@router.post("/deepdive/{deepdive_id}/accept", response_model=DeepdiveDetail)
def accept_deepdive(deepdive_id: str, service: ProjectService = Depends(require_loaded),
                    agent: Agent = Depends(require_agent)):
    """Turn a suggestion into an active deepdive (planner)."""
    return _transition(service, agent, deepdive_id, lambda p: p.accept_deepdive(deepdive_id, agent.tag()))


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
    commands you ran as `command_log`. When the project has notes_required=true,
    also send `notes_old_string` + `notes_new_string`."""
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
        with _notes_gate(p, body.notes_old_string, body.notes_new_string):
            p.record_fact(deepdive_id, intent_id, body.text, agent.tag(), endpoint_ids=body.endpoint_ids,
                          replaces=body.replaces, command_log=command_log)
    except ValueError as e:
        raise _domain_error(e)
    service.save(p)
    return _detail(p.get_deepdive(deepdive_id), agent)
