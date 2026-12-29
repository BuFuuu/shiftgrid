"""Oracle API. An oracle is another AI model that registers itself at the
shiftGRID; agents consult it with one standalone prompt and get one answer back.

  Register (the oracle):   POST /oracles
  List / read:             GET  /oracles, GET /oracle/{id}
  Consult (an agent):      POST /oracle/{id}/consult
  Answer / reject (oracle):POST /consultation/{id}/answer | /reject
  Inbox (the oracle):      GET  /oracle/{id}/inbox   (its pending prompts)
  Log:                     GET  /consultations, GET /consultation/{id}

shiftGRID only stores the registry and the prompt/answer log; it never contacts
an oracle itself. Zero oracles is fine — consulting then returns a clear error.
Off localhost these calls need the API token like every other API call."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request

from Application import ProjectService
from Domain.project.oracles import CONSULTATION_STATUSES

from ..deps import Agent, record_presence, require_agent, require_loaded
from ..hints import ASSUMPTION_FREE_QUESTION
from ..oracle_schemas import (
    AcceptConsultRequest,
    AnswerConsultationRequest,
    Consultation,
    ConsultationsListResponse,
    ConsultRequest,
    DismissConsultRequest,
    OracleRegistration,
    OracleSummary,
    OraclesListResponse,
    RegisterOracleRequest,
    RejectConsultationRequest,
    SuggestConsultRequest,
)
from ..schemas import DeleteResponse, NextAction

router = APIRouter()

_ASK_MESSAGE = (
    "Test on your own first. Ask when one question is still open, and say what you tried and what came back."
)
_NO_ORACLE_MESSAGE = (
    "No oracle has registered at this shiftGRID. The platform works fine with zero "
    "oracles — there is just nothing to consult. An oracle registers with "
    "POST /api/v1/oracles. Carry on without one."
)


def _summary(oracle: dict, consultations: list[dict]) -> OracleSummary:
    rel = [c for c in consultations if c["oracle_id"] == oracle["id"]]
    models_used: list[str] = []
    if (oracle.get("model") or "").strip():
        models_used.append(oracle["model"].strip())
    for c in rel:
        m = (c.get("answered_model") or "").strip()
        if m and m != "operator (web UI)" and m not in models_used:
            models_used.append(m)
    return OracleSummary(
        id=oracle["id"],
        nickname=oracle["nickname"],
        model=oracle["model"],
        models_used=models_used,
        capabilities=oracle.get("capabilities", ""),
        context_window=oracle.get("context_window", 0),
        token_speed=oracle.get("token_speed", "medium"),
        safeguard_level=oracle.get("safeguard_level", "moderate"),
        cost_per_token=oracle.get("cost_per_token", 0.0),
        registered_by=oracle.get("registered_by") or None,
        registered_at=oracle.get("registered_at", 0),
        consultations=len(rel),
        answered=sum(1 for c in rel if c["status"] == "answered"),
        rejected=sum(1 for c in rel if c["status"] == "rejected"),
        pending=sum(1 for c in rel if c["status"] == "pending"),
    )


def _consultation_next(c: dict) -> NextAction | None:
    """The call that moves this consultation forward, for whoever reads it."""
    if c["status"] == "suggested" and not c["prompt"]:
        return NextAction(
            action="decide_consultation", method="POST", path=f"/api/v1/consultation/{c['id']}/accept",
            why="shiftGRID drafted this after a check's result; only the question is missing. The planner or operator "
                f"writes and sends it here, or dismisses it (POST /api/v1/consultation/{c['id']}/dismiss with a reason). "
                + ASSUMPTION_FREE_QUESTION,
            example_body={"prompt": "one self-contained, neutral, technical question", "prompt_title": "3-10 words"},
        )
    if c["status"] == "suggested":
        return NextAction(
            action="decide_consultation",
            method="POST",
            path=f"/api/v1/consultation/{c['id']}/accept",
            why=(
                "A worker suggested asking an oracle this. The planner or operator sends it "
                f"(POST .../accept) or dismisses it (POST /api/v1/consultation/{c['id']}/dismiss "
                "with a reason). Send the question rephrased. " + ASSUMPTION_FREE_QUESTION
            ),
            example_body={"prompt": "the same question without its assumptions", "prompt_title": "3-10 words"},
        )
    if c["status"] == "pending":
        return NextAction(
            action="await_or_answer",
            method="POST",
            path=f"/api/v1/consultation/{c['id']}/answer",
            why=(
                "Pending. The oracle answers (POST .../answer) or rejects it "
                "(POST .../reject); the asking agent polls GET /api/v1/consultation/"
                f"{c['id']} until it is answered or rejected."
            ),
        )
    return None


def _view(c: dict) -> Consultation:
    return Consultation(**c, next=_consultation_next(c))


@router.get("/oracles", response_model=OraclesListResponse)
def list_oracles(service: ProjectService = Depends(require_loaded), agent: Agent = Depends(require_agent)):
    """Every oracle registered at this shiftGRID, with its model, capabilities and
    properties (context window, token speed, cyber-safeguard level, cost per
    token) plus how many consultations it has handled. Pick one to consult by its
    `id`. Empty, with a message, when no oracle has registered."""
    p = service.current
    oracles = [_summary(o, p.consultations) for o in p.oracles]
    return OraclesListResponse(oracles=oracles, message=_ASK_MESSAGE if oracles else _NO_ORACLE_MESSAGE)


def _registration_next(oracle_id: str) -> list[NextAction]:
    """Every call a registered oracle may make from here, templated with its id.
    An oracle cannot read /help, so this is how it learns its surface."""
    return [
        NextAction(
            action="poll_inbox", method="GET", path=f"/api/v1/oracle/{oracle_id}/inbox",
            why="The prompts waiting on you, each with its text and consultation id. Poll it.",
        ),
        NextAction(
            action="answer", method="POST", path="/api/v1/consultation/{consultation_id}/answer",
            why="Answer a prompt from your inbox: full `answer`, a 3-10 word `answer_title`, "
                "a short `answer_summary`. Use the consultation id from the inbox.",
        ),
        NextAction(
            action="reject", method="POST", path="/api/v1/consultation/{consultation_id}/reject",
            why="Decline a prompt instead, with a `reason`.",
        ),
        NextAction(
            action="deregister", method="DELETE", path=f"/api/v1/oracle/{oracle_id}",
            why="Deregister yourself when you are done. Past consultations stay in the log.",
        ),
    ]


def _alias_from(nickname: str) -> str:
    """The nickname as an X-Agent-Alias: a header takes plain ASCII only."""
    ascii_name = "".join(ch for ch in nickname if " " <= ch <= "~")
    return " ".join(ascii_name.split()) or "oracle"


@router.post("/oracles", response_model=OracleRegistration, status_code=201)
def register_oracle(
    body: RegisterOracleRequest,
    request: Request,
    service: ProjectService = Depends(require_loaded),
    agent: Agent = Depends(require_agent),
):
    """Register as an oracle so agents can consult you. Supply a nickname, your
    model, a capability summary and your properties. Returns your oracle id and,
    since you cannot read /help, the exact calls you make next. An oracle needs no
    X-Agent-Id to register: without one it gets one here, as `agent_id`."""
    p = service.current
    agent.alias = agent.alias or _alias_from(body.nickname)
    try:
        oracle = p.register_oracle(
            body.nickname,
            body.model,
            capabilities=body.capabilities,
            context_window=body.context_window,
            token_speed=body.token_speed,
            safeguard_level=body.safeguard_level,
            cost_per_token=body.cost_per_token,
            registered_by={"id": agent.id, "alias": agent.alias, "model": agent.model}
            if agent.model else {"id": agent.id, "alias": agent.alias},
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    service.oracle_registered(p)
    service.save(p)
    if agent.minted:
        record_presence(service, agent, request.method, "/api/v1/oracles")
    summary = _summary(oracle, p.consultations)
    return OracleRegistration(
        **summary.model_dump(),
        agent_id=agent.id,
        agent_alias=agent.alias,
        note=(
            f"Registered as oracle {oracle['id']}. From now on send these headers on every "
            f"request: X-Agent-Id: {agent.id}, X-Agent-Alias: {agent.alias} and "
            "X-Agent-Role: oracle (off localhost, also Authorization: Bearer <your oracle "
            "token>). Keep the X-Agent-Id: your inbox opens only with it. Poll your inbox for prompts, "
            "answer or reject each, and deregister when you are done."
        ),
        next=_registration_next(oracle["id"]),
    )


@router.get("/oracle/{oracle_id}", response_model=OracleSummary)
def get_oracle(oracle_id: str, service: ProjectService = Depends(require_loaded), agent: Agent = Depends(require_agent)):
    """One oracle's registration and its consultation tallies."""
    p = service.current
    oracle = p.get_oracle(oracle_id)
    if oracle is None:
        raise HTTPException(status_code=404, detail=f"unknown oracle {oracle_id}")
    return _summary(oracle, p.consultations)


@router.delete("/oracle/{oracle_id}", response_model=DeleteResponse)
def deregister_oracle(oracle_id: str, service: ProjectService = Depends(require_loaded), agent: Agent = Depends(require_agent)):
    """Deregister an oracle. Past consultations with it stay in the log."""
    p = service.current
    removed = p.remove_oracle(oracle_id)
    service.save(p)
    return DeleteResponse(removed=removed)


def _resolve_model(agent: Agent, body_model: str | None) -> str:
    model = (agent.model or body_model or "").strip()
    if not model:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "agent_model_required",
                "message": (
                    "Say which model you are before consulting an oracle, so the request is "
                    "attributed. Send the X-Agent-Model header on your requests (preferred), or "
                    "pass `model` in this body."
                ),
            },
        )
    return model


@router.post("/oracle/{oracle_id}/consult", response_model=Consultation, status_code=201)
def consult_oracle(
    oracle_id: str,
    body: ConsultRequest,
    service: ProjectService = Depends(require_loaded),
    agent: Agent = Depends(require_agent),
):
    """Ask an oracle one standalone question. No earlier context is carried over —
    the oracle sees only this prompt. It may answer or reject. Give a fitting
    3-10 word `prompt_title`. The consultation starts `pending`; poll
    GET /api/v1/consultation/{id} for the answer."""
    p = service.current
    if not p.oracles:
        raise HTTPException(status_code=409, detail={"error": "no_oracle_registered", "message": _NO_ORACLE_MESSAGE})
    if p.get_oracle(oracle_id) is None:
        raise HTTPException(
            status_code=404,
            detail=f"unknown oracle {oracle_id} — GET /api/v1/oracles lists the registered ones",
        )
    model = _resolve_model(agent, body.model)
    try:
        c = p.consult_oracle(
            oracle_id, body.prompt, body.prompt_title,
            asked_by={"id": agent.id, "alias": agent.alias, "model": model},
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    service.save(p)
    return _view(c)


@router.post("/oracle/{oracle_id}/consult/suggest", response_model=Consultation, status_code=201)
def suggest_consultation(
    oracle_id: str,
    body: SuggestConsultRequest,
    service: ProjectService = Depends(require_loaded),
    agent: Agent = Depends(require_agent),
):
    """Suggest asking an oracle (worker): a question worth a second opinion, with
    `why`. The planner sends it (POST /api/v1/consultation/{id}/accept) or
    dismisses it. Only neutral, technical questions are allowed — no pentest
    terms, no target details, no testing context. The consultation starts
    `suggested`; it is not sent until the planner accepts it."""
    p = service.current
    if not p.oracles:
        raise HTTPException(status_code=409, detail={"error": "no_oracle_registered", "message": _NO_ORACLE_MESSAGE})
    if p.get_oracle(oracle_id) is None:
        raise HTTPException(
            status_code=404,
            detail=f"unknown oracle {oracle_id} — GET /api/v1/oracles lists the registered ones",
        )
    model = (agent.model or body.model or "").strip() or None
    asked_by = {"id": agent.id, "alias": agent.alias}
    if model:
        asked_by["model"] = model
    try:
        c = p.suggest_consultation(oracle_id, body.prompt, body.prompt_title, body.why, asked_by=asked_by,
                                   draft_id=body.consultation_id)
    except ValueError as e:
        raise HTTPException(status_code=404 if str(e).startswith("unknown") else 400, detail=str(e))
    service.save(p)
    return _view(c)


@router.post("/consultation/{consultation_id}/accept", response_model=Consultation)
def accept_consultation(
    consultation_id: str,
    body: AcceptConsultRequest,
    service: ProjectService = Depends(require_loaded),
    agent: Agent = Depends(require_agent),
):
    """Send a suggested consultation to the oracle (planner): it becomes pending
    and the oracle answers or rejects it. Pass `oracle_id` to retarget it. Always
    send `prompt` and `prompt_title`: the suggested question rephrased, with its
    observations but without its assumptions, or your own for a draft by shiftGRID."""
    p = service.current
    asked_by = {"id": agent.id, "alias": agent.alias}
    if agent.model:
        asked_by["model"] = agent.model
    try:
        c = p.accept_consultation(consultation_id, oracle_id=body.oracle_id, prompt=body.prompt,
                                  prompt_title=body.prompt_title, asked_by=asked_by)
    except ValueError as e:
        msg = str(e)
        code = 404 if msg.startswith("unknown") else (409 if msg.startswith(("consultation", "oracle")) else 400)
        raise HTTPException(status_code=code, detail=msg)
    service.save(p)
    return _view(c)


@router.post("/consultation/{consultation_id}/dismiss", response_model=Consultation)
def dismiss_consultation(
    consultation_id: str,
    body: DismissConsultRequest,
    service: ProjectService = Depends(require_loaded),
    agent: Agent = Depends(require_agent),
):
    """Decline a suggested consultation (planner), with a reason. Nothing is sent
    to the oracle."""
    p = service.current
    try:
        c = p.dismiss_consultation(consultation_id, body.reason)
    except ValueError as e:
        raise HTTPException(status_code=404 if str(e).startswith("unknown") else 409, detail=str(e))
    service.save(p)
    return _view(c)


@router.get("/oracle/{oracle_id}/inbox", response_model=ConsultationsListResponse)
def oracle_inbox(oracle_id: str, service: ProjectService = Depends(require_loaded), agent: Agent = Depends(require_agent)):
    """An oracle polls here for the prompts waiting on it (its pending
    consultations), then answers or rejects each one."""
    p = service.current
    if p.get_oracle(oracle_id) is None:
        raise HTTPException(status_code=404, detail=f"unknown oracle {oracle_id}")
    # `why` is for the planner. An oracle gets the question, never the testing context.
    pending = [_view({**c, "why": None}) for c in p.oracle_consultations(oracle_id) if c["status"] == "pending"]
    return ConsultationsListResponse(
        consultations=pending,
        message="" if pending else "No prompts are waiting on this oracle.",
    )


@router.get("/consultations", response_model=ConsultationsListResponse)
def list_consultations(
    status: str | None = Query(None, description="Only this status: " + ", ".join(CONSULTATION_STATUSES)),
    oracle_id: str | None = Query(None, description="Only consultations with this oracle."),
    service: ProjectService = Depends(require_loaded),
    agent: Agent = Depends(require_agent),
):
    """The prompt/answer log, newest first: every consultation with its oracle,
    the asking agent and model, and the answer (or reject reason)."""
    if status is not None and status not in CONSULTATION_STATUSES:
        raise HTTPException(status_code=400, detail=f"status must be one of: {', '.join(CONSULTATION_STATUSES)}")
    p = service.current
    items = [c for c in p.consultations
             if (status is None or c["status"] == status)
             and (oracle_id is None or c["oracle_id"] == oracle_id)]
    items = sorted(items, key=lambda c: c.get("asked_at", 0), reverse=True)
    return ConsultationsListResponse(consultations=[_view(c) for c in items])


@router.get("/consultation/{consultation_id}", response_model=Consultation)
def get_consultation(consultation_id: str, service: ProjectService = Depends(require_loaded), agent: Agent = Depends(require_agent)):
    """One consultation: the prompt, its status, and the answer or reject reason."""
    p = service.current
    c = p.get_consultation(consultation_id)
    if c is None:
        raise HTTPException(status_code=404, detail=f"unknown consultation {consultation_id}")
    return _view(c)


@router.post("/consultation/{consultation_id}/answer", response_model=Consultation)
def answer_consultation(
    consultation_id: str,
    body: AnswerConsultationRequest,
    service: ProjectService = Depends(require_loaded),
    agent: Agent = Depends(require_agent),
):
    """Answer a pending consultation (the oracle). Give the full `answer`, a
    fitting 3-10 word `answer_title`, and a short `answer_summary`."""
    p = service.current
    try:
        c = p.answer_consultation(
            consultation_id, body.answer, body.answer_title, body.answer_summary,
            answered_by={"id": agent.id, "alias": agent.alias, "model": agent.model},
        )
    except ValueError as e:
        raise HTTPException(status_code=404 if str(e).startswith("unknown") else 409, detail=str(e))
    service.save(p)
    return _view(c)


@router.post("/consultation/{consultation_id}/reject", response_model=Consultation)
def reject_consultation(
    consultation_id: str,
    body: RejectConsultationRequest,
    service: ProjectService = Depends(require_loaded),
    agent: Agent = Depends(require_agent),
):
    """Reject a pending consultation (the oracle), with a reason. An oracle may
    reject any prompt — e.g. one its cyber-safeguards do not allow."""
    p = service.current
    try:
        c = p.reject_consultation(consultation_id, body.reason)
    except ValueError as e:
        raise HTTPException(status_code=404 if str(e).startswith("unknown") else 409, detail=str(e))
    service.save(p)
    return _view(c)
