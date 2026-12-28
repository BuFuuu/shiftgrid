from __future__ import annotations

import uuid
from dataclasses import dataclass

from fastapi import Depends, Header, HTTPException, Request

from Application import ProjectService

import presence

from .oracle_access import check_oracle_call, identity_required, is_oracle, is_registration
from .roles import OPERATOR_AGENT, check_call, parse_role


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
    the X-Agent-Role header: None (a general agent), 'planner' or
    'worker' (see Api.roles). `tag()` is the shape stored on focused/finished
    items for attribution. `minted` marks an oracle that registers without an id:
    it was given this one, and the registration response tells it so."""

    id: str
    alias: str
    role: str | None = None
    model: str | None = None
    minted: bool = False
    skills: str | None = None   # X-Agent-Skills, shown on the hover card

    def tag(self) -> dict:
        tag = {"id": self.id, "alias": self.alias}
        if self.role:
            tag["role"] = self.role
        return tag


def new_agent_id() -> str:
    return uuid.uuid4().hex[:5]


def record_presence(service: ProjectService, agent: Agent, method: str, path: str) -> None:
    """Record live presence: who is active, where, from any authenticated call.
    In-memory only (no disk write per request); drives the nav activity icons."""
    presence.record(
        project_id=service.current.id if service.is_loaded else None,
        agent_id=agent.id,
        alias=agent.alias,
        role=agent.role,
        model=agent.model,
        skills=agent.skills,
        method=method,
        path=path,
    )


def require_agent(
    request: Request,
    x_agent_id: str | None = Header(default=None),
    x_agent_alias: str | None = Header(default=None),
    x_agent_role: str | None = Header(default=None),
    x_agent_model: str | None = Header(default=None),
    x_agent_skills: str | None = Header(default=None),
) -> Agent:
    """Enforce that the caller identifies itself. Applied to the whole API
    surface except the two bootstrap endpoints (GET /help, GET /agent-id).
    One exception: an oracle may register without an id. It cannot reach
    /agent-id, so registering gives it one (see register_oracle).
    The values are not validated for shape — the agent persists and replays
    them — only required to be present and non-blank.

    The X-Agent-Role header ('planner' or 'worker') is checked here
    too: a call that belongs to the other role is refused with 403 (see
    Api.roles). Whether the header must be there or must be missing is the
    operator's choice per project (see _check_agent_mode)."""
    role = parse_role(x_agent_role)
    route = request.scope.get("route")
    path = getattr(route, "path", None) or ""
    agent_id, alias = (x_agent_id or "").strip(), (x_agent_alias or "").strip()
    minted = False
    if is_oracle(role):
        if is_registration(request.method, path):
            minted = not agent_id
            agent_id = agent_id or new_agent_id()
        elif not agent_id or not alias:
            raise identity_required()
    elif not agent_id or not alias:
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
    agent = Agent(id=agent_id, alias=alias, role=role,
                  model=(x_agent_model or "").strip() or None, minted=minted,
                  skills=(x_agent_skills or "").strip() or None)
    request.state.agent = agent     # for the agent's log (activity.Recorder), refusals included
    service = get_service(request)
    if is_oracle(role):
        # An oracle is not one of the project's pentesting agents: it skips the
        # planner/worker split and the Agents-option check, and is instead closed
        # to everything but its own oracle endpoints (deny-by-default).
        check_oracle_call(service, agent, request.method, path, dict(request.path_params or {}))
    else:
        # Listing, creating and switching projects isn't work on the loaded one.
        if service.is_loaded and service.current.agent_mode_set and not path.startswith("/api/v1/projects"):
            _check_agent_mode(service.current, agent, request.method)
        check_call(role, request.method, path)
    # A minted id only counts once the registration succeeds (register_oracle
    # records it), so failed attempts don't show up as agents.
    if not minted:
        record_presence(service, agent, request.method, path)
    return agent


def _check_agent_mode(project, agent: Agent, method: str) -> None:
    """The Agents option on the Scope page. One agent: a single general agent,
    no roles. Several agents: planners and workers only. The messages say who
    should do what next, so an agent stops instead of swapping its header."""
    if agent.tag() == OPERATOR_AGENT:
        return      # the operator runs a call from the API page; that takes no agent's place
    if project.multi_agent:
        if not agent.role:
            raise _mode_error(
                "role_required",
                "This project is set to several agents, so only planners and workers may use it: every request "
                "needs X-Agent-Role: planner or worker. If you were started as one of them, send that role. "
                "If you are a general agent that plans and tests alone, don't pick a role to get past this: stop and "
                "tell the operator to set Agents to 'only one' (Web UI, Scope page, Effort), or to start a planner "
                "(skill shiftgrid-planner) instead of you.",
            )
        return
    if agent.role:
        raise _mode_error(
            "one_agent_project",
            f"Only one general agent is allowed in this project, and you sent X-Agent-Role: {agent.role}. "
            "Don't drop the header to get past this. "
            + (
                "Stop and report this to the agent that started you."
                if agent.role == "worker" else
                "Start no workers, stop, and tell the operator: for a planner with workers, set Agents to 'many allowed' "
                "(Web UI, Scope page, Effort); otherwise start one general agent (skill shiftgrid-agent)."
            ),
        )
    if method == "GET":
        return
    working = project.claim_solo_seat(agent.tag())
    if working:
        raise _mode_error(
            "one_agent_project",
            f"Only one general agent is allowed in this project, and {working['alias']} (id {working['id']}) is "
            "working on it. You can read, but not write. If it started you, report back to it. Otherwise stop and "
            "tell the operator. The place is free again 5 minutes after its last change; for several agents, the "
            "operator sets Agents to 'many allowed' (Web UI, Scope page, Effort).",
        )


def _mode_error(error: str, message: str) -> HTTPException:
    return HTTPException(status_code=409, detail={"error": error, "message": message})
