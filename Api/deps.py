from __future__ import annotations

from dataclasses import dataclass

from fastapi import Depends, Header, HTTPException, Request

from Application import ProjectService

from .roles import check_call, parse_role


def get_service(request: Request) -> ProjectService:
    return request.app.state.service


def require_loaded(service: ProjectService = Depends(get_service)) -> ProjectService:
    if not service.is_loaded:
        raise HTTPException(status_code=409, detail="no project loaded")
    return service


@dataclass
class Agent:
    """The acting agent's identity, carried on every request via the
    X-Agent-Id / X-Agent-Alias headers (see require_agent). `role` comes from
    the optional X-Agent-Role header: None (a general agent), 'planner' or
    'worker' (see Api.roles). `tag()` is the shape stored on focused/finished
    items for attribution."""

    id: str
    alias: str
    role: str | None = None

    def tag(self) -> dict:
        tag = {"id": self.id, "alias": self.alias}
        if self.role:
            tag["role"] = self.role
        return tag


def require_agent(
    request: Request,
    x_agent_id: str | None = Header(default=None),
    x_agent_alias: str | None = Header(default=None),
    x_agent_role: str | None = Header(default=None),
) -> Agent:
    """Enforce that the caller identifies itself. Applied to the whole API
    surface except the two bootstrap endpoints (GET /help, GET /agent-id).
    The values are not validated for shape — the agent persists and replays
    them — only required to be present and non-blank.

    The optional X-Agent-Role header ('planner' or 'worker') is checked here
    too: a call that belongs to the other role is refused with 403 (see
    Api.roles). Without the header every call is allowed."""
    if not (x_agent_id or "").strip() or not (x_agent_alias or "").strip():
        raise HTTPException(
            status_code=400,
            detail={
                "error": "agent_identity_required",
                "message": (
                    "Every shiftGRID API request (except GET /api/v1/help and "
                    "GET /api/v1/agent-id) must carry the X-Agent-Id and X-Agent-Alias "
                    "headers so concurrent agents can be told apart and their work "
                    "attributed. If you don't have an id yet, GET /api/v1/agent-id to "
                    "obtain one and learn how to persist it."
                ),
            },
        )
    role = parse_role(x_agent_role)
    route = request.scope.get("route")
    check_call(role, request.method, getattr(route, "path", None))
    agent = Agent(id=x_agent_id.strip(), alias=x_agent_alias.strip(), role=role)
    service = get_service(request)
    if service.is_loaded and not service.current.multi_agent:
        _check_one_agent(service.current, agent, request.method)
    return agent


def _check_one_agent(project, agent: Agent, method: str) -> None:
    """The operator set this project to one agent: no planner/worker split, and
    only the agent that is already working may write. Everyone may read."""
    if agent.role:
        raise HTTPException(
            status_code=409,
            detail={
                "error": "one_agent_project",
                "message": (
                    "This project runs with one agent, so there is no planner/worker split. "
                    "Leave the X-Agent-Role header out, start no sub-agents, and plan and test yourself."
                ),
            },
        )
    if method == "GET":
        return
    working = project.claim_solo_seat(agent.tag())
    if working:
        raise HTTPException(
            status_code=409,
            detail={
                "error": "one_agent_project",
                "message": (
                    f"This project runs with one agent and {working['alias']} (id {working['id']}) is working on it. "
                    "You can read, but not write. If you are its sub-agent, report back to it instead. The place is "
                    "free again 15 minutes after its last change; the operator can allow several agents on the Scope page."
                ),
            },
        )
