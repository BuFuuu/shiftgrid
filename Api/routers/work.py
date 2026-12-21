from __future__ import annotations

from fastapi import APIRouter, Depends

from Application import ProjectService

from ..deps import require_loaded, require_agent, Agent
from ..roles import next_for_role
from ..schemas import NextStepView, WorkResponse
from .._common import next_step_to_action

router = APIRouter()

_KINDS = ("step", "global_check", "endpoint", "deepdive_reason", "intent")


def _work_response(service: ProjectService, agent: Agent, all_phases: bool) -> WorkResponse:
    p = service.current
    wf = service.workflow_for(p)
    items = p.open_work(wf, all_phases=all_phases, agent_id=agent.id, role=agent.role)
    ns = p.resolve_next_step(wf)
    return WorkResponse(
        workflow_id=wf.id,
        current_phase_id=p.current_phase,
        all_phases=all_phases,
        counts={k: sum(1 for i in items if i["kind"] == k) for k in _KINDS},
        focusable=sum(
            1 for i in items
            if i["can_focus"] and not i["focused_by"] and (agent.role is None or i["for_role"] in (agent.role, "any"))
        ),
        items=items,
        next_step=NextStepView(
            kind=ns.kind, phase_id=ns.phase_id, label=ns.label,
            target=ns.target, waiting_on=ns.waiting_on, remaining=ns.remaining,
        ),
        next=next_for_role(agent.role, ns, next_step_to_action(ns, p, wf), wf),
    )


@router.get("/work", response_model=WorkResponse)
def get_work(
    service: ProjectService = Depends(require_loaded),
    agent: Agent = Depends(require_agent),
):
    """Ask for work: what the workflow wants done now. Lists the open steps of
    the current phase (and of any phase the operator reopened), the open global
    checks while the current phase is the checklist phase, and the open
    endpoints while it is the endpoint phase. To take an item, make its `focus`
    call — there is no claim call. Items someone else already focused are still
    listed with `focused_by`; prefer ones nobody holds. Ready work comes first.
    When nothing is left to take, follow `next` (advance, or wait for the
    operator). With X-Agent-Role the list fits your role: workers see worker
    items and steps; planners see their own items and steps first, then
    worker items to start workers for (`for_role`). Read-only."""
    return _work_response(service, agent, all_phases=False)


@router.get("/work/all", response_model=WorkResponse)
def get_work_all(
    service: ProjectService = Depends(require_loaded),
    agent: Agent = Depends(require_agent),
):
    """All open work from every phase, not only what the workflow wants now.
    Items outside the current phase carry a `note` (e.g. phase not started
    yet). Global checks and endpoints can be focused at any time; steps of a
    phase that has not started cannot (`can_focus=false`). Read-only."""
    return _work_response(service, agent, all_phases=True)
