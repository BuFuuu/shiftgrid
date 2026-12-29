"""Planner and worker roles (the X-Agent-Role header).

An agent may send `X-Agent-Role: planner` or `X-Agent-Role: worker`. Without
the header it is a general agent and may make every call, like the operator in
the Web UI. The project's Agents option decides who is let in: one general
agent, or planners and workers only (Api.deps). With the header, the API
splits in two:

- planners plan and decide, but never test;
- workers test, but never plan or decide.

The split is one table, ROLE_OF_CALL: (method, path) -> the only role that may
make the call. Calls not in the table are open to both roles (every read,
/work, notes, findings, adding an endpoint, creating feature groups and
putting endpoints in them, suggesting a deepdive or an oracle consultation, and workflow steps). On a step, a planner may not send a command_log (see
check_step_command_log); attaching raw captures, scripts and artifacts is worker work.
PUT /endpoint/{id} is open too, but its status moves follow the dedicated
calls (see endpoint_status_owner).

This is a guard rail, not security: the header is the agent's own word. The point is to keep each role on its own kind of work, so a
planner's context never fills with tool output.
"""

from __future__ import annotations

from fastapi import HTTPException

from .oracle_access import ORACLE_ROLE
from .schemas import NextAction

ROLES = ("planner", "worker")

# The operator's identity: on what they do in the Web UI, and on calls they run
# from the API page (Execute).
OPERATOR_AGENT = {"id": "13337", "alias": "op"}

_P = "/api/v1"

ROLE_OF_CALL: dict[tuple[str, str], str] = {
    # ---- planner: plan and decide ------------------------------------------
    ("POST", f"{_P}/workflow/advance"): "planner",
    ("POST", f"{_P}/workflow/phases/{{phase_id}}/context"): "planner",
    ("PUT", f"{_P}/workflow/phases/{{phase_id}}/runs"): "planner",
    ("PUT", f"{_P}/check/{{check_id}}/runs"): "planner",
    ("PUT", f"{_P}/endpoint/{{endpoint_id}}/runs"): "planner",
    ("POST", f"{_P}/endpoint/{{endpoint_id}}/reopen"): "planner",
    ("DELETE", f"{_P}/endpoint/{{endpoint_id}}"): "planner",
    ("DELETE", f"{_P}/feature-groups/{{group_id}}"): "planner",
    ("POST", f"{_P}/deepdives"): "planner",
    ("POST", f"{_P}/deepdive/{{deepdive_id}}/accept"): "planner",
    ("POST", f"{_P}/deepdive/{{deepdive_id}}/dismiss"): "planner",
    ("POST", f"{_P}/deepdive/{{deepdive_id}}/abandon"): "planner",
    ("PUT", f"{_P}/deepdive/{{deepdive_id}}/max-intents"): "planner",
    ("POST", f"{_P}/deepdive/{{deepdive_id}}/reason/focus"): "planner",
    ("POST", f"{_P}/deepdive/{{deepdive_id}}/reason/release"): "planner",
    ("POST", f"{_P}/deepdive/{{deepdive_id}}/reason"): "planner",
    ("DELETE", f"{_P}/finding/{{finding_id}}"): "planner",
    ("POST", f"{_P}/projects"): "planner",
    ("POST", f"{_P}/projects/switch"): "planner",
    ("POST", f"{_P}/oracle/{{oracle_id}}/consult"): "planner",
    ("POST", f"{_P}/consultation/{{consultation_id}}/accept"): "planner",
    ("POST", f"{_P}/consultation/{{consultation_id}}/dismiss"): "planner",
    # ---- worker: test --------------------------------------------------------
    ("PUT", f"{_P}/check/{{check_id}}/status"): "worker",
    ("PUT", f"{_P}/check/{{check_id}}/observations"): "worker",
    ("POST", f"{_P}/check/{{check_id}}/raw-captures"): "worker",
    ("POST", f"{_P}/endpoint/{{endpoint_id}}/focus"): "worker",
    ("POST", f"{_P}/endpoint/{{endpoint_id}}/unfocus"): "worker",
    ("POST", f"{_P}/endpoint/{{endpoint_id}}/checks-adjusted"): "worker",
    ("POST", f"{_P}/endpoint/{{endpoint_id}}/finish"): "worker",
    ("POST", f"{_P}/deepdive/{{deepdive_id}}/intent/{{intent_id}}/focus"): "worker",
    ("POST", f"{_P}/deepdive/{{deepdive_id}}/intent/{{intent_id}}/unfocus"): "worker",
    ("POST", f"{_P}/deepdive/{{deepdive_id}}/intent/{{intent_id}}/fact"): "worker",
    ("POST", f"{_P}/deepdive/{{deepdive_id}}/fact/{{fact_id}}/raw-captures"): "worker",
    ("POST", f"{_P}/deepdive/{{deepdive_id}}/fact/{{fact_id}}/artifacts"): "worker",
    ("POST", f"{_P}/workflow/phases/{{phase_id}}/steps/{{step_id}}/raw-captures"): "worker",
    ("POST", f"{_P}/workflow/phases/{{phase_id}}/steps/{{step_id}}/scripts"): "worker",
    ("POST", f"{_P}/finding/{{finding_id}}/raw-captures"): "worker",
    ("POST", f"{_P}/check/{{check_id}}/artifacts"): "worker",
    ("POST", f"{_P}/finding/{{finding_id}}/artifacts"): "worker",
    ("POST", f"{_P}/oracle/{{oracle_id}}/consult/suggest"): "worker",
}

_WHAT = {"planner": "planner work (planning and deciding)", "worker": "worker work (testing)"}


def parse_role(value: str | None) -> str | None:
    """The role from the header: None (no header or empty), one of ROLES, or
    'oracle' (a registering/answering oracle, scoped in Api.oracle_access).
    Anything else is refused, so a typo never silently gives full rights."""
    role = (value or "").strip().lower()
    if not role:
        return None
    if role not in ROLES and role != ORACLE_ROLE:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "unknown_role",
                "message": (
                    f"X-Agent-Role must be 'planner', 'worker' or 'oracle' (or left out "
                    f"for a general agent); got {value.strip()!r}."
                ),
            },
        )
    return role


def role_error(role: str, owner: str, what: str) -> HTTPException:
    """403 for a call (or step) that belongs to the other role."""
    if role == "worker":
        advice = (
            "Workers test, they don't plan or decide. Record what you found in your "
            "item's observations and leave this to a planner."
        )
    else:
        advice = "Planners never test. Start a worker for this item instead."
    return HTTPException(
        status_code=403,
        detail={
            "error": "role_not_allowed",
            "message": f"{what} is {_WHAT[owner]}; you sent X-Agent-Role: {role}. {advice}",
            "role": role,
            "allowed_role": owner,
        },
    )


def owner_of_call(method: str, path: str) -> str | None:
    return ROLE_OF_CALL.get((method.upper(), path))


def check_call(role: str | None, method: str, path: str | None) -> None:
    """Refuse a call that belongs to the other role. `path` is the route's
    declared path (e.g. /api/v1/endpoint/{endpoint_id}/focus)."""
    if role is None or path is None:
        return
    owner = owner_of_call(method, path)
    if owner is not None and owner != role:
        raise role_error(role, owner, f"{method.upper()} {path}")


def endpoint_status_owner(current: str, new: str) -> str | None:
    """Who may make an endpoint status move through PUT /endpoint/{id}, the
    same as through the dedicated calls: out of scope, back into scope and
    reopening a tested endpoint are planner decisions; focusing, releasing
    and marking it tested are worker moves. None when nothing moves."""
    if new == current:
        return None
    if new == "out-of-scope" or (new == "todo" and current in ("tested", "out-of-scope")):
        return "planner"
    return "worker"


def check_step_command_log(role: str | None, sends_command_log: bool) -> None:
    """Steps are open to both roles, but a command_log records commands that
    were run, which is testing: a planner never sends one."""
    if role == "planner" and sends_command_log:
        raise HTTPException(
            status_code=403,
            detail={
                "error": "role_not_allowed",
                "message": (
                    "A command_log records commands you ran; you sent X-Agent-Role: planner. "
                    "Planners never test, so leave command_log out."
                ),
                "role": role,
                "allowed_role": "worker",
            },
        )


# The resolver's next-step kinds and who does them. Steps (do_step) are open to
# both roles, so they are not listed.
_KIND_OWNER = {
    "work_checklist": "worker",
    "test_endpoints": "worker",
    "advance_phase": "planner",
    "close_modify": "planner",
}


def next_for_role(role: str | None, next_step, action: NextAction, workflow) -> NextAction:
    """Make a `next` hint fit the caller's role. When the workflow waits on the
    other role's work, say so instead of pointing at a call that would be
    refused."""
    if role is None:
        return action
    if action.action in ("wait_for_operator", "assign_feature_groups"):
        return action   # either role can act on these (or nobody but the operator)
    owner = _KIND_OWNER.get(next_step.kind)
    if owner is None or owner == role:
        return action
    if role == "worker":
        return NextAction(
            action="planner_work", method="GET", path="/api/v1/work",
            why=(
                f"the workflow is waiting on planner work ({next_step.label}). Nothing for a "
                "worker here: finish your own item, then stop."
            ),
        )
    return NextAction(
        action="start_worker", method="GET", path="/api/v1/work",
        why=(
            f"the workflow needs testing work ({next_step.label}): start a worker for it. "
            "GET /api/v1/work lists those items with for_role=worker."
        ),
    )
