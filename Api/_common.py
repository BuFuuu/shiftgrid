from __future__ import annotations

from contextlib import contextmanager

from fastapi import HTTPException, UploadFile

from Domain import (
    RunAgainError,
    NotesOldStringNotFound,
    NotesOldStringNotUnique,
    NotesImmutableRegionViolation,
)

from .schemas import NextAction


def _optional_notes_hint(project) -> NextAction:
    return NextAction(
        action="edit_notes",
        method="PATCH",
        path="/api/v1/notes",
        why=(
            (
                "MUST PATCH /api/v1/notes if you gathered any important info during this action. "
                if project.notes_required
                else "Notes are optional in this project: PATCH /api/v1/notes only with what the rest of the test needs. "
            )
            + "Edit-tool semantics: provide `old_string` (must match current notes verbatim and "
            "uniquely) and `new_string`. Read GET /api/v1/notes first so you know the current "
            "content. Header inside <immutable>…</immutable> is read-only. "
            "Keep notes brief — short-term memory only, not a transcript."
        ),
        example_body={"old_string": "# Weaknesses\n", "new_string": "# Weaknesses\n- SQLi at /login (finding: ab12cd34)\n"},
    )


def _update_notes_hint(project) -> NextAction:
    if project.notes_required:
        return NextAction(
            action="edit_notes",
            method="PATCH",
            path="/api/v1/notes",
            why=(
                "This project has notes_required=true. Notes were updated inline with this "
                "action (via notes_old_string/notes_new_string in the body) and the next "
                "step-finish/unfocus/check-result call MUST do the same — same Edit-tool "
                "semantics as this endpoint. (Phase advance is exempt: it never requires a "
                "notes diff.) PATCH /api/v1/notes is still available between "
                "those actions if you need to record free-form context. Read GET /api/v1/notes "
                "first so your old_string matches verbatim. <immutable>…</immutable> is read-only."
            ),
            example_body={"old_string": "# Weaknesses\n", "new_string": "# Weaknesses\n- SQLi at /login (finding: ab12cd34)\n"},
        )
    return _optional_notes_hint(project)


_NOTES_REQUIRED_EXAMPLE = {
    "notes_old_string": "# Weaknesses\n",
    "notes_new_string": "# Weaknesses\n- ... what you learned this step ...\n",
}


def _guard_observation_overwrite(current, new, base, *, field: str, read_path: str) -> None:
    """Hard 409 read-before-overwrite guard for an observations field. Fires only
    when there is already a non-empty observation and the incoming value differs
    from it: the caller must have read the current text and echo it back as
    `base_observations`. A missing base means the agent never confirmed what it is
    about to clobber; a stale base means someone wrote since it last read. Either
    way the write is refused and the current value is handed back so the agent can
    re-read and merge instead of silently overwriting a concurrent write."""
    current = current or ""
    if not current.strip():
        return  # nothing to overwrite — the first observation is written freely
    if new == current:
        return  # idempotent re-send: nothing is clobbered
    if base is None:
        raise HTTPException(
            status_code=409,
            detail={
                "error": "observations_overwrite_unconfirmed",
                "message": (
                    f"{field} already has content; overwriting it blindly is refused so a "
                    "concurrent agent's or the operator's write isn't silently clobbered. "
                    f"Read the current value (GET {read_path}), merge your update into it, "
                    "and resend with `base_observations` set to the exact text you read."
                ),
                "current": current,
            },
        )
    if base != current:
        raise HTTPException(
            status_code=409,
            detail={
                "error": "observations_changed",
                "message": (
                    f"{field} changed since you read it — another agent or the operator "
                    f"wrote to it. Re-read the current value (GET {read_path}), merge your "
                    "update into it, and resend with `base_observations` matching it."
                ),
                "current": current,
            },
        )


def _scope_item_results(item: dict, endpoint_id: str | None) -> dict:
    """Shallow copy of a checklist item with its `results` dict projected down to
    the one relevant result: the endpoint's result for a per-endpoint check, or
    `_global` for a global check. A per-endpoint check needs an `endpoint_id` to
    scope — without one it is returned untouched (the full matrix). Missing keys
    yield an empty `results` (nothing tested there yet). Purely a serialization
    trim, so callers asking about one endpoint don't get all of them."""
    results = item.get("results") or {}
    if item.get("scope") == "per_endpoint":
        if endpoint_id is None:
            return item
        scoped = {endpoint_id: results[endpoint_id]} if endpoint_id in results else {}
    else:
        scoped = {"_global": results["_global"]} if "_global" in results else {}
    return {**item, "results": scoped}


@contextmanager
def _notes_gate(project, notes_old_string, notes_new_string):
    """Wrap a notes-gated action so its inline notes diff is all-or-nothing.

        with _notes_gate(p, body.notes_old_string, body.notes_new_string):
            p.some_transition(...)

    The diff is validated and applied up front (so diff errors are reported
    before transition errors), then rolled back if the wrapped transition
    raises. Without the rollback a failed action would leave the edit in the
    in-memory project — persisted by the next save — and a retry with the same
    diff would fail with old_string_not_found. RunAgainError is not a failure:
    the route persists the runs-gate reset, so the notes edit is kept with it."""
    before = project.data.get("notes", "")
    _enforce_notes_update(project, notes_old_string, notes_new_string)
    after = project.data.get("notes", "")
    try:
        yield
    except RunAgainError:
        raise
    except BaseException:
        # Only undo our own edit; leave notes alone if something else wrote since.
        if project.data.get("notes", "") == after:
            project.data["notes"] = before
        raise


@contextmanager
def _optional_notes_gate(project, notes_old_string, notes_new_string):
    """Like `_notes_gate`, but never requires a diff: apply one when the caller
    sent it (all-or-nothing with the wrapped action), do nothing otherwise. Used
    by calls where a notes diff is welcome but not mandatory (finish verbs that
    carry no new result, unfocus)."""
    if notes_old_string is None and notes_new_string is None:
        yield
        return
    if notes_old_string is None or notes_new_string is None:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "notes_diff_incomplete",
                "message": "send both notes_old_string and notes_new_string, or neither.",
            },
        )
    before = project.data.get("notes", "")
    _apply_notes_edit(project, notes_old_string, notes_new_string)
    after = project.data.get("notes", "")
    try:
        yield
    except RunAgainError:
        raise
    except BaseException:
        if project.data.get("notes", "") == after:
            project.data["notes"] = before
        raise


def _domain_error(e: ValueError) -> HTTPException:
    """Map a domain ValueError to 404 (unknown thing) or 409 (state conflict)."""
    msg = str(e)
    return HTTPException(status_code=404 if msg.startswith("unknown") else 409, detail=msg)


# -------- auto-focus --------
#
# The first result write by an agent that holds nothing claims the item for it,
# so the agent no longer needs a separate "set focused" call. An agent that
# already holds another item of the same kind is still refused (the domain's
# one-focused-item-per-agent rule), which keeps work strictly one at a time.
# Only a fresh (pending / todo) item is claimed automatically: re-focusing a
# settled item would reopen it, and that stays an explicit decision.

def _auto_focus_step(project, workflow, phase_id: str, step_id: str, agent) -> None:
    state = project.get_step_state(phase_id, step_id, workflow=workflow)
    if state.get("disabled") or state.get("status", "pending") != "pending":
        return
    project.update_workflow_step(workflow, phase_id, step_id, status="focused", agent=agent.tag())


def _auto_focus_endpoint(project, endpoint_id: str, agent) -> None:
    endpoint = project.get_endpoint(endpoint_id)
    if endpoint is None:
        raise HTTPException(status_code=404, detail=f"unknown endpoint {endpoint_id}")
    if endpoint.get("status", "todo") != "todo":
        return
    try:
        project.focus_endpoint(endpoint_id, agent=agent.tag())
    except ValueError as e:
        raise _domain_error(e)


def _auto_focus_check(project, check_id: str, endpoint_id: str | None, agent) -> None:
    """Claim a global check, or the endpoint a per-endpoint check belongs to."""
    try:
        item = project.get_check(check_id)
    except ValueError as e:
        raise _domain_error(e)
    if item.get("scope") == "global":
        if endpoint_id:
            return  # let the domain report the scope mismatch
        r = (item.get("results") or {}).get("_global") or {}
        if r.get("status", "pending") != "pending":
            return
        try:
            project.set_check_status(check_id, "focused", agent=agent.tag())
        except ValueError as e:
            raise _domain_error(e)
    elif endpoint_id:
        _auto_focus_endpoint(project, endpoint_id, agent)


def _reject_misplaced_notes_diff(body, *, diff_goes_on: str) -> None:
    """For finish verbs that take no notes diff: refuse one instead of silently
    dropping it, and say where it belongs. Previously FastAPI ignored the body,
    so agents believed the diff was applied here."""
    if body is not None and (body.notes_old_string is not None or body.notes_new_string is not None):
        raise HTTPException(
            status_code=400,
            detail={
                "error": "notes_diff_not_accepted_here",
                "message": (
                    "this call takes no notes diff and nothing was changed. "
                    f"The diff belongs on {diff_goes_on}. Resend this call with an empty body."
                ),
            },
        )


def _enforce_notes_update(project, notes_old_string, notes_new_string) -> None:
    """When `project.notes_required` is True, apply an Edit-tool-style notes
    update in-line with a finish/done action. No-op when the flag is
    off. Raises HTTPException(409) when the fields are missing or unchanged,
    HTTPException(400) on edit validation failures (same shape as PATCH /notes).
    Routes should use `_notes_gate` so the edit is undone if the action fails."""
    if not project.notes_required:
        return
    if notes_old_string is None or notes_new_string is None:
        raise HTTPException(
            status_code=409,
            detail={
                "error": "notes_required",
                "message": (
                    "this project enforces note-taking on finish/done actions. "
                    "Re-call this endpoint with `notes_old_string` and `notes_new_string` "
                    "in the body — Edit-tool semantics, same as PATCH /api/v1/notes. "
                    "Read GET /api/v1/notes first so you know the current contents, then "
                    "encode what you learned in this step into a single targeted edit."
                ),
                "fix": {
                    "example_body": {
                        "notes_old_string": "# Weaknesses\n",
                        "notes_new_string": "# Weaknesses\n- ... what you just learned ...\n",
                    },
                },
            },
        )
    if notes_old_string == notes_new_string:
        raise HTTPException(
            status_code=409,
            detail={
                "error": "notes_unchanged",
                "message": (
                    "notes_old_string and notes_new_string are identical — encode what you "
                    "learned this step into the diff. If you truly have nothing to add, "
                    "still record a one-line breadcrumb (what you did, even if uneventful)."
                ),
            },
        )
    _apply_notes_edit(project, notes_old_string, notes_new_string)


def _apply_notes_edit(project, notes_old_string, notes_new_string) -> None:
    """Apply one Edit-tool-style notes edit, mapping edit failures to the same
    400 shapes PATCH /api/v1/notes uses."""
    try:
        project.edit_notes(notes_old_string, notes_new_string)
    except NotesOldStringNotFound as e:
        raise HTTPException(status_code=400, detail={"error": "old_string_not_found", "message": str(e)})
    except NotesOldStringNotUnique as e:
        raise HTTPException(
            status_code=400,
            detail={"error": "old_string_not_unique", "message": str(e), "match_count": e.count},
        )
    except NotesImmutableRegionViolation as e:
        raise HTTPException(status_code=400, detail={"error": "immutable_region", "message": str(e)})


# Flat map of every top-level resource. Lets agents discover paths without
# guessing and powers the 404 fallback (see `api_resource_map`).
RESOURCES: dict[str, Any] = {
    "openapi": "/api/v1/openapi.json",
    "docs": "/api/v1/docs",
    "notes": {"get": "/api/v1/notes", "patch": "/api/v1/notes"},
    "project": {
        "info": "/api/v1/project/info",
    },
    "workflow": {
        "now": "/api/v1/workflow/now",
        "state": "/api/v1/workflow/state",
        "current_phase": "/api/v1/workflow/current-phase",
        "phases": "/api/v1/workflow/phases",
        "phase": "/api/v1/workflow/phases/{phase_id}",
        "phase_steps": "/api/v1/workflow/phases/{phase_id}/steps",
        "step": "/api/v1/workflow/phases/{phase_id}/steps/{step_id}",
        "step_raw_captures": "/api/v1/workflow/phases/{phase_id}/steps/{step_id}/raw-captures",
        "advance": "/api/v1/workflow/advance",
        "endpoint_testing_focused": "/api/v1/workflow/endpoint-testing/focused",
        "endpoint_testing_status": "/api/v1/workflow/endpoint-testing/status",
    },
    "work": {
        "get": "/api/v1/work",
        "all": "/api/v1/work/all",
    },
    "checklist": {
        "all": "/api/v1/checklist",
        "categories": "/api/v1/checklist/categories",
        "titles": "/api/v1/checklist/titles",
        "next": "/api/v1/checklist/next",
        "filter": "/api/v1/checklist/filter",
    },
    "check": {
        "get": "/api/v1/check/{check_id}",
        "status": "/api/v1/check/{check_id}/status",
        "observations": "/api/v1/check/{check_id}/observations",
        "raw_captures": "/api/v1/check/{check_id}/raw-captures",
    },
    "endpoints": "/api/v1/endpoints",
    "endpoint": {
        "get": "/api/v1/endpoint/{endpoint_id}",
        "create": "/api/v1/endpoint",
        "update": "/api/v1/endpoint/{endpoint_id}",
        "focus": "/api/v1/endpoint/{endpoint_id}/focus",
        "unfocus": "/api/v1/endpoint/{endpoint_id}/unfocus",
        "checks_adjusted": "/api/v1/endpoint/{endpoint_id}/checks-adjusted",
        "reopen": "/api/v1/endpoint/{endpoint_id}/reopen",
        "feature_group": "/api/v1/endpoint/{endpoint_id}/feature-group",
    },
    "feature_groups": "/api/v1/feature-groups",
    "deepdives": {
        "all": "/api/v1/deepdives",
        "create": "/api/v1/deepdives",
        "suggest": "/api/v1/deepdives/suggest",
    },
    "deepdive": {
        "get": "/api/v1/deepdive/{deepdive_id}",
        "accept": "/api/v1/deepdive/{deepdive_id}/accept",
        "dismiss": "/api/v1/deepdive/{deepdive_id}/dismiss",
        "abandon": "/api/v1/deepdive/{deepdive_id}/abandon",
        "max_intents": "/api/v1/deepdive/{deepdive_id}/max-intents",
        "reason_focus": "/api/v1/deepdive/{deepdive_id}/reason/focus",
        "reason": "/api/v1/deepdive/{deepdive_id}/reason",
        "reason_release": "/api/v1/deepdive/{deepdive_id}/reason/release",
        "intent_focus": "/api/v1/deepdive/{deepdive_id}/intent/{intent_id}/focus",
        "intent_unfocus": "/api/v1/deepdive/{deepdive_id}/intent/{intent_id}/unfocus",
        "fact": "/api/v1/deepdive/{deepdive_id}/intent/{intent_id}/fact",
    },
    "findings": "/api/v1/findings",
    "oracles": {
        "all": "/api/v1/oracles",
        "register": "/api/v1/oracles",
        "consultations": "/api/v1/consultations",
    },
    "oracle": {
        "get": "/api/v1/oracle/{oracle_id}",
        "consult": "/api/v1/oracle/{oracle_id}/consult",
        "inbox": "/api/v1/oracle/{oracle_id}/inbox",
    },
    "consultation": {
        "get": "/api/v1/consultation/{consultation_id}",
        "answer": "/api/v1/consultation/{consultation_id}/answer",
        "reject": "/api/v1/consultation/{consultation_id}/reject",
    },
    "finding": {
        "get": "/api/v1/finding/{finding_id}",
        "create": "/api/v1/finding",
        "raw_captures": "/api/v1/finding/{finding_id}/raw-captures",
    },
}


def api_resource_map() -> dict[str, Any]:
    return RESOURCES


def _step_id(step: dict) -> str | None:
    return step.get("id") or step.get("check")


def _finish_gating(state: dict, project=None, phase_id: str | None = None, step_id: str | None = None) -> tuple[bool, list[str]]:
    """Return (can_complete, missing). A step can be completed — set done|skipped,
    which commits it (there is no separate finish) — once it is focused and its
    observations field is non-empty. Step-specific blockers (e.g. endpoint_testing
    wrap-up steps requiring all endpoints settled) are appended when
    project + phase_id + step_id are provided."""
    missing: list[str] = []
    if state.get("status", "pending") == "pending":
        missing.append("focus")
    if not (state.get("observations") or "").strip():
        missing.append("observations")
    if project is not None and phase_id and step_id:
        missing.extend(project.step_finish_blockers(phase_id, step_id))
    return (not missing, missing)


_COMMAND_LOG_EXAMPLE = {
    "ts": "2026-11-11T14:03:22.481Z",
    "title": "Check which TLS versions the server accepts",
    "command": "nmap -Pn -p 443 --script ssl-enum-ciphers target.example",
}


def _next_action_for_step(project, workflow, phase: dict, step: dict, state: dict) -> NextAction:
    sid = _step_id(step)
    # Focus is mandatory before any result write: a pending step must be claimed
    # (PUT status='focused') before its observations/status can be recorded.
    path = f"/api/v1/workflow/phases/{phase['id']}/steps/{sid}"
    if state.get("status", "pending") == "pending":
        return NextAction(
            action="focus_step",
            method="PUT",
            path=path,
            why=(
                "claim this step before working on it: set its status to 'focused' first. "
                "While working, note every command you run (UTC timestamp, short why, exact command line) "
                "— you send them as `command_log` on the done|skipped call that completes the step"
            ),
            example_body={"status": "focused"},
        )
    can_complete, missing = _finish_gating(state, project, phase["id"], sid)
    if "observations" in missing:
        return NextAction(
            action="set_observations",
            method="PUT",
            path=path,
            why="record what you did and what you found — observations are empty",
            example_body={"observations": "what you did and what you found"},
        )
    blockers = [m for m in missing if m not in ("focus", "observations")]
    if blockers:
        return NextAction(
            action="blocked",
            method="PUT",
            path=path,
            why="; ".join(blockers),
        )
    # Focused with observations: set done|skipped to complete the step. This is the
    # commit — there is no separate finish — so send the command_log with it.
    return NextAction(
        action="complete_step",
        method="PUT",
        path=path,
        why=(
            "observations are set — set status to 'done' (or 'skipped') to complete the step. "
            "Send `command_log`: every command you executed for this step, verbatim, with its UTC "
            "timestamp and a ~10-word why; for a script you wrote, upload it (POST .../scripts, "
            "curl -F file=@probe.py) and add `script` {sha256, key_lines: [{line, why, values?}]}"
            + ("; project requires inline notes diff (notes_old_string + notes_new_string)" if project.notes_required else "")
        ),
        example_body={
            "status": "done",
            "command_log": [dict(_COMMAND_LOG_EXAMPLE)],
            **(_NOTES_REQUIRED_EXAMPLE if project.notes_required else {}),
        },
    )


def next_step_to_action(next_step, project, workflow) -> NextAction:
    """AI-hint layer: decorate the structural NextStep with the concrete call to
    make. For a step it reuses the per-step gating; for checklist/endpoint phases
    it points at the relevant sub-flow; otherwise advance / done."""
    if next_step.kind == "do_step":
        phase = workflow.phase(next_step.phase_id)
        step = next((s for s in (phase or {}).get("steps", []) if _step_id(s) == next_step.target), None)
        if step is not None:
            state = project.get_step_state(next_step.phase_id, next_step.target, workflow=workflow)
            return _next_action_for_step(project, workflow, phase, step, state)
    if next_step.kind == "work_checklist":
        return NextAction(
            action="work_next_check", method="GET", path="/api/v1/checklist/next",
            why=f"{next_step.remaining} global-scope check(s) remain; focus one, then record its result status + observations (which settles it)",
        )
    if next_step.kind == "test_endpoints":
        # An endpoint can only be focused once it is in a feature group. When no
        # endpoint left to test has one (and none is being tested), the next
        # thing to do is grouping, not testing — say so, or agents wait forever.
        todo = [e for e in project.endpoints if e.get("status", "todo") == "todo"]
        ungrouped = [e for e in todo if not e.get("feature_group")]
        in_progress = any(e.get("status") == "focused" for e in project.endpoints)
        if ungrouped and len(ungrouped) == len(todo) and not in_progress:
            return NextAction(
                action="assign_feature_groups", method="PUT",
                path=f"/api/v1/endpoint/{ungrouped[0]['id']}/feature-group",
                why=(
                    f"{len(ungrouped)} endpoint(s) still need testing, but none is in a feature group "
                    "yet, and an endpoint can only be focused once it is: create a group "
                    "(POST /api/v1/feature-groups) or pick one (GET /api/v1/feature-groups), then "
                    "put each endpoint in a group"
                ),
                example_body={"group_id": "<group_id>"},
            )
        return NextAction(
            action="test_endpoint", method="GET", path="/api/v1/workflow/endpoint-testing/current-step",
            why=f"{next_step.remaining} endpoint(s) still need testing; follow the endpoint-testing steps",
        )
    if next_step.kind == "close_modify":
        return NextAction(
            action="close_modify_mode", method="POST", path="/api/v1/workflow/advance",
            why=(
                f"phase {next_step.phase_id} is reopened in modify mode with no unfinished steps; "
                "edit its steps or close modify mode by advancing that phase"
            ),
            example_body={"phase_id": next_step.phase_id, "skip_optional": False},
        )
    if next_step.kind == "advance_phase":
        # Don't point agents at /advance when only the operator may advance this
        # phase (the same gate the advance route enforces): it would 403 them.
        current = workflow.phase(project.current_phase)
        operator_only = (not project.agent_advance_allowed) or bool(
            current is not None and current.get("human_advance")
        )
        if operator_only:
            return NextAction(
                action="wait_for_operator", method="GET", path="/api/v1/workflow/now",
                why=(
                    "all work in this phase is complete, but only the human operator can "
                    "advance it — stop here and wait for them to move to the next phase"
                ),
            )
        return NextAction(
            action="advance_phase", method="POST", path="/api/v1/workflow/advance",
            why="all work in this phase is complete (advancing never requires a notes diff)",
            example_body={"skip_optional": False},
        )
    return NextAction(
        action="workflow_complete", method="GET", path="/api/v1/workflow/state",
        why="all phases are complete",
    )


def _endpoint_loop_next(project, workflow, endpoint_id: str | None = None) -> NextAction:
    """AI-hint layer for the endpoint loop: decorate the per-endpoint state
    machine with the concrete call to make. A focused endpoint stays workable
    even outside the endpoint-testing phase, so its own cycle
    (focused_endpoint_step) is consulted first and holds regardless of
    current_phase — finish the item you just acted on before the linear workflow
    reclaims you. With no focused endpoint here it retries without an id — "focus
    the next candidate", the phase-scoped pool that deliberately names no
    endpoint so concurrent agents don't pile onto one — and when that too is
    silent falls back to the workflow resolver, handing the agent back to the
    outer loop (advance, etc.)."""
    step = project.focused_endpoint_step(endpoint_id) if endpoint_id is not None else None
    if step is None:
        step = project.current_endpoint_testing_step(endpoint_id)
    if step is None and endpoint_id is not None:
        step = project.current_endpoint_testing_step(None)
    if step is None:
        return next_step_to_action(project.resolve_next_step(workflow), project, workflow)
    kind = step["kind"]
    eid = step["endpoint_id"]
    if kind == "focus_endpoint":
        return NextAction(
            action="focus_endpoint", method="GET", path="/api/v1/workflow/endpoint-testing/focused",
            why=(
                "pick the next candidate from the pool (prefer unfocused ones), "
                "then POST /api/v1/endpoint/{endpoint_id}/focus"
            ),
        )
    if kind == "adjust_checks":
        return NextAction(
            action="adjust_checks", method="POST", path=f"/api/v1/endpoint/{eid}/checks-adjusted",
            why=(
                f"think through EVERY check assigned to endpoint {step['endpoint_name']} "
                "(GET /api/v1/endpoint/{endpoint_id} lists them in checklist_links) and send one "
                "decision per check: run=true, or run=false with the reason it does not apply here"
            ),
            example_body={"decisions": [
                {"check_id": "<check_id>", "run": True},
                {"check_id": "<check_id>", "run": False, "reason": "why it does not apply to this endpoint"},
            ]},
        )
    if kind == "run_check":
        return NextAction(
            action="run_check", method="PUT", path=f"/api/v1/check/{step['check_id']}/status",
            why=(
                f"run check '{step['check_title']}' against endpoint {step['endpoint_name']} now, "
                "then record status + observations + command_log (every command you ran for THIS "
                "check, with the UTC time you ran it) in this one call"
            ),
            example_body={
                "status": "passed", "endpoint_id": eid,
                "observations": "what you tested and what you saw",
                "command_log": [{"ts": "2026-11-11T14:03:22.481Z", "title": "why you ran it",
                                 "command": "the exact command line"}],
            },
        )
    return NextAction(
        action="finish_endpoint", method="POST", path=f"/api/v1/endpoint/{eid}/finish",
        why=f"every assigned check on endpoint {step['endpoint_name']} is settled; mark it tested",
    )


def _raw_capture_rejection_message(agent_composed: bool) -> str:
    return (
        "This slot stores raw 3rd-party capture bytes kept verbatim: tool stdout, a "
        "screenshot, a server log, a captured HTTP response, or a file pulled from the "
        "target unchanged. Keeping them untouched is what lets a reader trust they were "
        "not composed after the fact — so real tool output is the strongest evidence; "
        "lead with it wherever you can.\n\n"
        "To upload here, attest that these are such bytes by setting agent_composed=false. "
        f"You sent agent_composed={agent_composed!s} (the default), which says you "
        "produced or shaped the bytes yourself.\n\n"
        "If you did author them, nothing is lost — they have a home:\n"
        "  - A PoC, exploit, payload or helper script you wrote (or its output) -> "
        "upload it to this item's authored-content slot: POST .../artifacts on a check "
        "or finding, or POST .../scripts on a workflow step. Authored work is welcome "
        "there, stored alongside the evidence and kept distinct from captures.\n"
        "  - Prose — analysis, plans, summaries -> the item's observations, or PATCH "
        "/api/v1/notes.\n\n"
        "Tip: if you wrapped real tool output with your own headers or narration, "
        "re-upload just the raw bytes here (agent_composed=false) and keep the "
        "commentary in observations."
    )


def _reject_unless_attested(agent_composed: bool) -> None:
    if agent_composed:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "raw_capture_attestation_failed",
                "message": _raw_capture_rejection_message(agent_composed),
            },
        )


def _read_raw_capture_upload(
    file: UploadFile, agent_composed: bool
) -> tuple[str, bytes, str]:
    """Shared reader for the multipart raw-capture endpoints: enforce the
    capture attestation (agent_composed must be false), then read the uploaded
    file's bytes verbatim.

    Returns ``(filename, data, mime_type)``. No base64 anywhere — the client
    posts the file bytes directly as the ``file`` part of a multipart/form-data
    request, so newlines and binary content need no escaping or encoding.

    Raises a 400 HTTPException on a failed attestation or an empty upload."""
    _reject_unless_attested(agent_composed)
    data = file.file.read()
    if not data:
        raise HTTPException(
            status_code=400,
            detail="uploaded file is empty — send the capture bytes as the `file` part",
        )
    name = (file.filename or "").strip() or "capture"
    mime = file.content_type or "application/octet-stream"
    return name, data, mime


ARTIFACT_MAX_BYTES = 5 * 1024 * 1024


def _read_artifact_upload(file: UploadFile) -> tuple[str, bytes, str]:
    """Reader for the /artifacts endpoints: content you authored (a PoC, an
    exploit or helper script, a payload, a write-up). No attestation — posting it
    here is you declaring it your own work — but an empty-file check and a size
    cap still apply. Returns ``(filename, data, mime_type)``."""
    data = file.file.read()
    if not data:
        raise HTTPException(
            status_code=400,
            detail="uploaded file is empty — send the bytes as the `file` part",
        )
    if len(data) > ARTIFACT_MAX_BYTES:
        raise HTTPException(
            status_code=400,
            detail=f"artifact is {len(data)} bytes (max {ARTIFACT_MAX_BYTES})",
        )
    name = (file.filename or "").strip() or "artifact"
    mime = file.content_type or "application/octet-stream"
    return name, data, mime
