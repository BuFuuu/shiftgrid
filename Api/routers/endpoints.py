from __future__ import annotations

import random

from fastapi import APIRouter, Body, Depends, HTTPException

from Application import ProjectService
from Domain import RunAgainError

from ..deps import require_loaded, require_agent, Agent
from ..roles import endpoint_status_owner, role_error
from ..schemas import (
    AddEndpointRequest,
    Endpoint,
    EndpointDetail,
    EndpointSlim,
    EndpointUpdateResponse,
    SavedEndpoint,
    UnfocusEndpointRequest,
    CreateFeatureGroupRequest,
    FeatureGroup,
    FeatureGroupSummary,
    DeleteResponse,
    SetEndpointFeatureGroupRequest,
    UpdateEndpointRequest,
    EndpointActionResponse,
    FinishEndpointRequest,
    AdjustChecksRequest,
    SetRunsRequest,
    EndpointRunsResponse,
)
from ..hints import suggest
from .._common import (
    _notes_applied,
    _notes_gate_if,
    _optional_notes_gate,
    _auto_focus_endpoint,
    _domain_error,
    _endpoint_loop_next,
    _guard_observation_overwrite,
)

router = APIRouter()


def _focused_suggestions(p, agent: Agent, endpoint: dict) -> list:
    return suggest("endpoint_focused", p, agent, endpoint["id"], endpoint=endpoint)


def _finished_suggestions(p, agent: Agent, endpoint: dict, body) -> list:
    # Per claim: an endpoint that was reopened and tested again may get it again.
    return suggest("endpoint_finished", p, agent, f"{endpoint['id']}@{endpoint.get('focused_at')}",
                   endpoint=endpoint, noted=_notes_applied(body) or body.no_new_notes)


@router.get("/endpoints", response_model=list[Endpoint])
def list_endpoints(service: ProjectService = Depends(require_loaded)):
    return service.current.endpoints


@router.get("/endpoint/{endpoint_id}", response_model=EndpointDetail)
def get_endpoint(endpoint_id: str, service: ProjectService = Depends(require_loaded)):
    p = service.current
    endpoint = p.get_endpoint(endpoint_id)
    if endpoint is None:
        raise HTTPException(status_code=404, detail=f"unknown endpoint {endpoint_id}")
    return EndpointDetail(
        **endpoint,
        checklist_links=p.checklist_links_for_endpoint(endpoint_id),
        deepdive_facts=p.deepdive_facts_for_endpoint(endpoint_id),
    )


@router.post("/endpoint", response_model=SavedEndpoint, status_code=201)
def add_endpoint(body: AddEndpointRequest, service: ProjectService = Depends(require_loaded)):
    p = service.current
    endpoint = p.add_endpoint(
        body.name,
        source=body.source,
        observations=body.observations,
    )
    service.save(p)
    return endpoint


@router.put("/endpoint/{endpoint_id}", response_model=EndpointUpdateResponse, response_model_exclude_none=True)
def update_endpoint(
    endpoint_id: str,
    body: UpdateEndpointRequest,
    service: ProjectService = Depends(require_loaded),
    agent: Agent = Depends(require_agent),
):
    """Update an endpoint's type/observations and/or move it through the status
    state machine via `status`. Transitions are guarded and identical to the UI:
    todo <-> focused -> tested ; todo <-> out-of-scope ; tested -> todo (reopen).
    'focused' needs a feature group; 'tested' needs checks adjusted + all per-endpoint
    checks non-pending; 'out-of-scope' only from 'todo'. Illegal moves return 409.
    Dedicated shortcuts: POST .../focus, .../unfocus, .../checks-adjusted, .../finish,
    .../reopen."""
    p = service.current
    # Roles: type and observations are open to both roles; a status move
    # belongs to the same role as its dedicated call (Api.roles).
    existing_ep = p.get_endpoint(endpoint_id)
    if agent.role and body.status is not None and existing_ep is not None:
        current_status = existing_ep.get("status") or "todo"
        owner = endpoint_status_owner(current_status, body.status)
        if owner is not None and owner != agent.role:
            raise role_error(
                agent.role, owner,
                f"moving endpoint {endpoint_id} from {current_status} to {body.status}",
            )
    # Read-before-overwrite: refuse to clobber an existing observation unless the
    # agent echoed back the text it last read (see _guard_observation_overwrite).
    if body.observations is not None:
        existing = p.get_endpoint(endpoint_id)
        _guard_observation_overwrite(
            (existing or {}).get("observations", ""),
            body.observations, body.base_observations,
            field=f"endpoint {endpoint_id} observations",
            read_path=f"/api/v1/endpoint/{endpoint_id}",
        )
    fields = body.model_dump(
        exclude_unset=True, exclude={"base_observations", "notes_old_string", "notes_new_string", "no_new_notes"})
    # Marking it tested here closes the endpoint just like POST .../finish does.
    finishes = body.status == "tested" and (existing_ep or {}).get("status") != "tested"
    try:
        with _notes_gate_if(p, finishes, body):
            endpoint = p.update_endpoint(endpoint_id, agent=agent.tag(), **fields)
    except RunAgainError:
        # Runs gate reset this endpoint for another testing run; persist the reset
        # and let the global handler format the 409.
        service.save(p)
        raise
    except ValueError as e:
        status_code = 404 if str(e).startswith("unknown endpoint") else 409
        raise HTTPException(status_code=status_code, detail=str(e))
    service.save(p)
    return EndpointUpdateResponse(
        id=endpoint["id"], name=endpoint["name"], status=endpoint["status"],
        observations=(endpoint.get("observations") or None) if body.observations is None else None,
        next=_endpoint_loop_next(p, service.workflow_for(p), endpoint_id),
        suggestions=(
            _finished_suggestions(p, agent, endpoint, body) if finishes
            else _focused_suggestions(p, agent, endpoint) if body.status == "focused" else []
        ),
    )


@router.put("/endpoint/{endpoint_id}/runs", response_model=EndpointRunsResponse)
def put_endpoint_runs(
    endpoint_id: str,
    body: SetRunsRequest,
    service: ProjectService = Depends(require_loaded),
):
    """Set how many times this specific endpoint must be tested before it settles.
    Scoped to this one endpoint only. Accepts a positive int (capped at 20) or
    'indefinite' for an unbounded loop; 1 = once."""
    p = service.current
    try:
        p.set_endpoint_runs(endpoint_id, body.runs)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    service.save(p)
    return EndpointRunsResponse(endpoint_id=endpoint_id, runs=p.endpoint_runs(endpoint_id))


@router.post("/endpoint/{endpoint_id}/focus", response_model=EndpointActionResponse)
def focus_endpoint(
    endpoint_id: str,
    service: ProjectService = Depends(require_loaded),
    agent: Agent = Depends(require_agent),
):
    p = service.current
    try:
        endpoint = p.focus_endpoint(endpoint_id, agent=agent.tag())
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))
    service.save(p)
    return {**endpoint, "next": _endpoint_loop_next(p, service.workflow_for(p), endpoint_id),
            "suggestions": _focused_suggestions(p, agent, endpoint)}


@router.post("/endpoint/{endpoint_id}/unfocus", response_model=Endpoint)
def unfocus_endpoint(
    endpoint_id: str,
    body: UnfocusEndpointRequest = Body(default=UnfocusEndpointRequest()),
    service: ProjectService = Depends(require_loaded),
):
    """Hand a focused endpoint back to 'todo' (stop working on it). A notes diff
    (`notes_old_string` + `notes_new_string`) is welcome but never required."""
    p = service.current
    with _optional_notes_gate(p, body.notes_old_string, body.notes_new_string):
        try:
            endpoint = p.unfocus_endpoint(endpoint_id)
        except ValueError as e:
            raise HTTPException(status_code=409, detail=str(e))
    service.save(p)
    return endpoint


@router.post("/endpoint/{endpoint_id}/checks-adjusted", response_model=EndpointActionResponse)
def confirm_endpoint_checks_adjusted(
    endpoint_id: str,
    body: AdjustChecksRequest,
    service: ProjectService = Depends(require_loaded),
    agent: Agent = Depends(require_agent),
):
    """Decide, for EVERY check assigned to this endpoint, whether you will test it
    here (`run: true`) or it does not apply (`run: false` + `reason`). One call,
    one decision per check; a missing check, a duplicate or a run=false without
    a reason rejects the whole call and changes nothing. Checks that don't apply
    become 'not applicable' with the reason as their observation. Only after
    this can results be recorded. Claims a 'todo' endpoint for you if you hold
    no other endpoint."""
    p = service.current
    _auto_focus_endpoint(p, endpoint_id, agent)
    try:
        endpoint = p.adjust_endpoint_checks(
            endpoint_id, [d.model_dump() for d in body.decisions], agent=agent.tag()
        )
    except ValueError as e:
        raise _domain_error(e)
    service.save(p)
    return {**endpoint, "next": _endpoint_loop_next(p, service.workflow_for(p), endpoint_id),
            "suggestions": _focused_suggestions(p, agent, endpoint)}


@router.post("/endpoint/{endpoint_id}/finish", response_model=EndpointUpdateResponse, response_model_exclude_none=True)
def finish_endpoint(
    endpoint_id: str,
    body: FinishEndpointRequest | None = Body(default=None),
    service: ProjectService = Depends(require_loaded),
    agent: Agent = Depends(require_agent),
):
    """Mark a focused endpoint tested — the endpoint loop's closing verb. Same guards
    as PUT {"status": "tested"}: observations recorded (may be sent in this
    body), checks adjusted, every per-endpoint check non-pending — 409 otherwise.
    When the project has notes_required=true, send `notes_old_string` +
    `notes_new_string`, or `no_new_notes=true`. The `next` hint then points at
    the next candidate (or phase advance). A multi-run endpoint with runs left
    is not finished: the response says `finished: false, looped: true` and the
    endpoint is back to todo for the next run."""
    body = body or FinishEndpointRequest()
    p = service.current
    if body.observations is not None:
        existing = p.get_endpoint(endpoint_id)
        _guard_observation_overwrite(
            (existing or {}).get("observations", ""),
            body.observations, body.base_observations,
            field=f"endpoint {endpoint_id} observations",
            read_path=f"/api/v1/endpoint/{endpoint_id}",
        )
    current = p.get_endpoint(endpoint_id)
    obs_before = (current or {}).get("observations", "")
    try:
        with _notes_gate_if(p, True, body):
            if body.observations is not None:
                p.update_endpoint(endpoint_id, agent=agent.tag(), observations=body.observations)
            try:
                endpoint = p.set_endpoint_status(endpoint_id, "tested", agent=agent.tag())
            except RunAgainError:
                raise
            except BaseException:
                # A failed finish changes nothing: put the observations back.
                if current is not None:
                    current["observations"] = obs_before
                raise
    except RunAgainError:
        # Runs gate reset this endpoint for another testing run; persist the reset
        # and let the global handler format the 409.
        service.save(p)
        raise
    except ValueError as e:
        status_code = 404 if str(e).startswith("unknown endpoint") else 409
        raise HTTPException(status_code=status_code, detail=str(e))
    service.save(p)
    return EndpointUpdateResponse(
        id=endpoint["id"], name=endpoint["name"], status=endpoint["status"],
        next=_endpoint_loop_next(p, service.workflow_for(p), endpoint_id),
        suggestions=_finished_suggestions(p, agent, endpoint, body),
    )


@router.post("/endpoint/{endpoint_id}/reopen", response_model=Endpoint)
def reopen_endpoint(
    endpoint_id: str,
    service: ProjectService = Depends(require_loaded),
    agent: Agent = Depends(require_agent),
):
    """Send an endpoint back to 'todo' from whatever state it is in, so it can be
    worked (focused) again: a tested endpoint is reopened (its tested stamp is
    cleared), a focused one is unfocused, an out-of-scope one is rescoped. A
    'todo' endpoint is returned unchanged."""
    p = service.current
    endpoint = p.get_endpoint(endpoint_id)
    if endpoint is None:
        raise HTTPException(status_code=404, detail=f"unknown endpoint {endpoint_id}")
    status = endpoint.get("status", "todo")
    try:
        if status == "focused":
            endpoint = p.unfocus_endpoint(endpoint_id)
        elif status != "todo":
            endpoint = p.set_endpoint_status(endpoint_id, "todo", agent=agent.tag())
    except ValueError as e:
        raise _domain_error(e)
    service.save(p)
    return endpoint


@router.delete("/endpoint/{endpoint_id}", response_model=DeleteResponse)
def delete_endpoint(endpoint_id: str, service: ProjectService = Depends(require_loaded)):
    p = service.current
    removed = p.remove_endpoint(endpoint_id)
    service.save(p)
    return DeleteResponse(removed=removed)


# -------- feature groups --------

UNASSIGNED_GROUP_ID = "_unassigned"


def _slim_endpoint(a: dict) -> dict:
    return {"id": a["id"], "name": a.get("name", ""), "status": a.get("status", "todo")}


@router.get("/feature-groups", response_model=list[FeatureGroupSummary])
def list_feature_groups(service: ProjectService = Depends(require_loaded)):
    """Return all feature groups with slim endpoint titles. Includes a synthetic '_unassigned' group."""
    p = service.current
    groups = [{"id": UNASSIGNED_GROUP_ID, "name": "Unassigned", "endpoints": []}]
    by_id = {UNASSIGNED_GROUP_ID: groups[0]}
    for g in p.feature_groups:
        entry = {"id": g["id"], "name": g["name"], "endpoints": []}
        groups.append(entry)
        by_id[g["id"]] = entry
    for a in p.endpoints:
        gid = a.get("feature_group") or UNASSIGNED_GROUP_ID
        target = by_id.get(gid, by_id[UNASSIGNED_GROUP_ID])
        target["endpoints"].append(_slim_endpoint(a))
    return groups


@router.post("/feature-groups", response_model=FeatureGroup, status_code=201)
def create_feature_group(body: CreateFeatureGroupRequest, service: ProjectService = Depends(require_loaded)):
    p = service.current
    group = p.add_feature_group(body.name)
    service.save(p)
    return group


@router.delete("/feature-groups/{group_id}", response_model=DeleteResponse)
def delete_feature_group(group_id: str, service: ProjectService = Depends(require_loaded)):
    p = service.current
    if group_id == UNASSIGNED_GROUP_ID:
        raise HTTPException(status_code=400, detail="cannot delete the synthetic unassigned group")
    removed = p.remove_feature_group(group_id)
    service.save(p)
    return DeleteResponse(removed=removed)


@router.put("/endpoint/{endpoint_id}/feature-group", response_model=Endpoint)
def set_endpoint_feature_group(
    endpoint_id: str,
    body: SetEndpointFeatureGroupRequest,
    service: ProjectService = Depends(require_loaded),
):
    """Move an endpoint into a feature group. Pass group_id=null (or empty) to mark as unassigned."""
    p = service.current
    gid = body.group_id
    if gid == UNASSIGNED_GROUP_ID:
        gid = ""
    try:
        endpoint = p.set_endpoint_feature_group(endpoint_id, gid)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    service.save(p)
    return endpoint


@router.get("/feature-groups/{group_id}/next-endpoint", response_model=EndpointSlim)
def next_endpoint_in_feature_group(group_id: str, service: ProjectService = Depends(require_loaded)):
    """Return one random endpoint from the given feature group whose status is 'todo'."""
    p = service.current
    if group_id == UNASSIGNED_GROUP_ID:
        candidates = [a for a in p.endpoints if not a.get("feature_group")]
    else:
        if not any(g["id"] == group_id for g in p.feature_groups):
            raise HTTPException(status_code=404, detail=f"unknown feature group {group_id}")
        candidates = [a for a in p.endpoints if a.get("feature_group") == group_id]
    todo = [a for a in candidates if a.get("status", "todo") == "todo"]
    if not todo:
        raise HTTPException(status_code=404, detail="no 'todo' endpoints in this feature group")
    return _slim_endpoint(random.choice(todo))
