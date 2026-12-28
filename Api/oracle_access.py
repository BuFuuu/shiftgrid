"""Oracle access scoping (the `X-Agent-Role: oracle` header).

An oracle is another AI model that registers at the shiftGRID to answer agents'
consultations. When a caller identifies with `X-Agent-Role: oracle`, the API is
closed to it by default: it may touch only the handful of oracle endpoints, and
only its own oracle record and the consultations waiting on it. Every other
route -- including the `/help` and `/agent-id` front doors and the oracle
registry listing -- is refused with 403.

This is **deny-by-default**: a route an oracle may use must be named in
`ORACLE_ENDPOINTS` below, so a newly added route is automatically closed to
oracles until it is listed here on purpose.

Like the planner/worker split (`Api.roles`), the header is the caller's own
word. Off localhost a separate, hard-restricted oracle token backs it, so the
restriction does not rest on the header alone (see `Server/auth.py`).
"""
from __future__ import annotations

from fastapi import HTTPException

ORACLE_ROLE = "oracle"

_P = "/api/v1"

# (METHOD, route-template) an oracle may call. Nothing else is allowed.
ORACLE_ENDPOINTS: frozenset[tuple[str, str]] = frozenset(
    {
        ("POST", f"{_P}/oracles"),  # register itself
        ("GET", f"{_P}/oracle/{{oracle_id}}/inbox"),  # read its own inbox
        ("POST", f"{_P}/consultation/{{consultation_id}}/answer"),  # answer its own
        ("POST", f"{_P}/consultation/{{consultation_id}}/reject"),  # reject its own
        ("DELETE", f"{_P}/oracle/{{oracle_id}}"),  # deregister itself
    }
)

# Plain-language list of what an oracle may do, reused in the 403 messages so an
# oracle learns its surface from the refusal itself (it cannot read /help).
ALLOWED_SUMMARY = (
    "register (POST /api/v1/oracles), read your own inbox "
    "(GET /api/v1/oracle/{id}/inbox), answer or reject a consultation waiting on you "
    "(POST /api/v1/consultation/{id}/answer or .../reject), and deregister yourself "
    "(DELETE /api/v1/oracle/{id})"
)


def is_oracle(role: str | None) -> bool:
    return role == ORACLE_ROLE


def is_registration(method: str, path: str) -> bool:
    return (method.upper(), path) == ("POST", f"{_P}/oracles")


def identity_required() -> HTTPException:
    """400 for an oracle call without its identity headers. Points it at
    registering, not at /agent-id, which it may not call."""
    return HTTPException(
        status_code=400,
        detail={
            "error": "agent_identity_required",
            "message": (
                "Send the X-Agent-Id and X-Agent-Alias you registered with on this request. "
                "Not registered yet? POST /api/v1/oracles needs no id: the response gives "
                "you one, as `agent_id` and `agent_alias`."
            ),
        },
    )


def front_door_denied() -> HTTPException:
    """403 for an oracle that reaches `/help` or `/agent-id`. Points it at the
    one call it needs (register), not at the help it may not read."""
    return HTTPException(
        status_code=403,
        detail={
            "error": "oracle_endpoint_only",
            "message": (
                "You sent X-Agent-Role: oracle. An oracle works only through the oracle "
                "endpoints and registers with POST /api/v1/oracles; the help and agent-id "
                "front doors are not available to it. You need no id to register: the response "
                "gives you one to send from then on. Register, then read your own inbox "
                "and answer or reject the prompts waiting on you."
            ),
        },
    )


def _denied(method: str, path: str) -> HTTPException:
    return HTTPException(
        status_code=403,
        detail={
            "error": "oracle_endpoint_only",
            "message": (
                f"You sent X-Agent-Role: oracle, so you may only {ALLOWED_SUMMARY}. "
                f"{method.upper()} {path} is not one of those."
            ),
        },
    )


def _not_yours(kind: str) -> HTTPException:
    return HTTPException(
        status_code=403,
        detail={
            "error": "not_your_oracle",
            "message": (
                f"This {kind} belongs to another oracle. An oracle reaches only its own "
                "inbox and the consultations waiting on it, keyed to the X-Agent-Id it "
                "registered with."
            ),
        },
    )


def check_oracle_call(service, agent, method: str, path: str, path_params: dict) -> None:
    """Deny-by-default scoping for an `X-Agent-Role: oracle` caller. Refuses any
    route not in `ORACLE_ENDPOINTS`, then confirms the oracle owns the record it
    names: its own inbox, its own consultation, its own registration."""
    if (method.upper(), path) not in ORACLE_ENDPOINTS:
        raise _denied(method, path)
    if not getattr(service, "is_loaded", False):
        return  # no project loaded: require_loaded handles the 409
    project = service.current
    oracle_id = path_params.get("oracle_id")
    if oracle_id is not None:
        _require_own_oracle(project, agent, oracle_id)
    consultation_id = path_params.get("consultation_id")
    if consultation_id is not None:
        _require_own_consultation(project, agent, consultation_id)


def _owns(oracle: dict | None, agent) -> bool:
    return bool(oracle) and (oracle.get("registered_by") or {}).get("id") == agent.id


def _require_own_oracle(project, agent, oracle_id: str) -> None:
    oracle = project.get_oracle(oracle_id)
    if oracle is None:
        raise HTTPException(status_code=404, detail=f"unknown oracle {oracle_id}")
    if not _owns(oracle, agent):
        raise _not_yours("oracle")


def _require_own_consultation(project, agent, consultation_id: str) -> None:
    c = project.get_consultation(consultation_id)
    if c is None:
        raise HTTPException(status_code=404, detail=f"unknown consultation {consultation_id}")
    if not _owns(project.get_oracle(c["oracle_id"]), agent):
        raise _not_yours("consultation")
