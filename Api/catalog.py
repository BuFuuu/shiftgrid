"""What each API call is for, and when an agent is reminded of an optional feature.

Two tables, each the only place its facts are written down:

- PURPOSE_OF_CALL: (method, path) -> why an agent makes the call. The listing in
  the agent guide is sorted by it.
- MOMENTS: which optional features an agent is reminded of, and when.
  Api/hints.py builds the `suggestions` in responses from this table.

The rule behind MOMENTS: the platform reminds, only the workflow (or a setting
of the operator) obliges. A reminder never blocks a call.
"""

from __future__ import annotations

from typing import NamedTuple

_P = "/api/v1"

# key -> (title, one line for the guide), in the order the guide shows them.
PURPOSES: dict[str, tuple[str, str]] = {
    "flow": ("Main path", "Get an item, claim it, work it, finish it. Done in this order."),
    "anytime": ("Any time", "Optional tools. Use them whenever they help, in any order."),
    "manage": ("Manage", "Change what gets tested and how often. Mostly planner decisions."),
    "read": ("Read", "Look something up. Changes nothing."),
    "oracle": ("Oracle side", "Only for a model that registered as an oracle and answers prompts."),
    "operator": ("Operator only", "Refused for agents: the operator does this in the Web UI."),
}

# Reads are "read" unless listed here. Every other call must be listed; one that
# isn't shows up under "Other" in the guide, so a new route is never hidden.
PURPOSE_OF_CALL: dict[tuple[str, str], str] = {
    # ---- main path -----------------------------------------------------------
    ("GET", f"{_P}/help"): "flow",
    ("GET", f"{_P}/agent-id"): "flow",
    ("GET", f"{_P}/workflow/now"): "flow",
    ("GET", f"{_P}/work"): "flow",
    ("PUT", f"{_P}/workflow/phases/{{phase_id}}/steps/{{step_id}}"): "flow",
    ("PUT", f"{_P}/workflow/{{workflow_id}}/step/{{step_id}}"): "flow",
    ("POST", f"{_P}/workflow/phases/{{phase_id}}/steps/{{step_id}}/raw-captures"): "flow",
    ("POST", f"{_P}/workflow/phases/{{phase_id}}/steps/{{step_id}}/scripts"): "flow",
    ("POST", f"{_P}/workflow/advance"): "flow",
    ("GET", f"{_P}/checklist/next"): "flow",
    ("PUT", f"{_P}/check/{{check_id}}/status"): "flow",
    ("PUT", f"{_P}/check/{{check_id}}/observations"): "flow",
    ("POST", f"{_P}/check/{{check_id}}/raw-captures"): "flow",
    ("POST", f"{_P}/check/{{check_id}}/artifacts"): "flow",
    ("GET", f"{_P}/workflow/endpoint-testing/focused"): "flow",
    ("GET", f"{_P}/workflow/endpoint-testing/current-step"): "flow",
    ("POST", f"{_P}/feature-groups"): "flow",
    ("PUT", f"{_P}/endpoint/{{endpoint_id}}/feature-group"): "flow",
    ("POST", f"{_P}/endpoint/{{endpoint_id}}/focus"): "flow",
    ("POST", f"{_P}/endpoint/{{endpoint_id}}/unfocus"): "flow",
    ("POST", f"{_P}/endpoint/{{endpoint_id}}/checks-adjusted"): "flow",
    ("POST", f"{_P}/endpoint/{{endpoint_id}}/finish"): "flow",
    # ---- any time ------------------------------------------------------------
    ("GET", f"{_P}/notes"): "anytime",
    ("PATCH", f"{_P}/notes"): "anytime",
    ("POST", f"{_P}/endpoint"): "anytime",
    ("POST", f"{_P}/finding"): "anytime",
    ("PUT", f"{_P}/finding/{{finding_id}}"): "anytime",
    ("POST", f"{_P}/finding/{{finding_id}}/raw-captures"): "anytime",
    ("POST", f"{_P}/finding/{{finding_id}}/artifacts"): "anytime",
    ("POST", f"{_P}/deepdives"): "anytime",
    ("POST", f"{_P}/deepdives/suggest"): "anytime",
    ("POST", f"{_P}/deepdive/{{deepdive_id}}/reason/focus"): "anytime",
    ("POST", f"{_P}/deepdive/{{deepdive_id}}/reason/release"): "anytime",
    ("POST", f"{_P}/deepdive/{{deepdive_id}}/reason"): "anytime",
    ("POST", f"{_P}/deepdive/{{deepdive_id}}/intent/{{intent_id}}/focus"): "anytime",
    ("POST", f"{_P}/deepdive/{{deepdive_id}}/intent/{{intent_id}}/unfocus"): "anytime",
    ("POST", f"{_P}/deepdive/{{deepdive_id}}/intent/{{intent_id}}/fact"): "anytime",
    ("POST", f"{_P}/deepdive/{{deepdive_id}}/fact/{{fact_id}}/raw-captures"): "anytime",
    ("POST", f"{_P}/deepdive/{{deepdive_id}}/fact/{{fact_id}}/artifacts"): "anytime",
    ("GET", f"{_P}/oracles"): "anytime",
    ("POST", f"{_P}/oracle/{{oracle_id}}/consult"): "anytime",
    ("POST", f"{_P}/oracle/{{oracle_id}}/consult/suggest"): "anytime",
    ("GET", f"{_P}/consultation/{{consultation_id}}"): "anytime",
    # ---- manage --------------------------------------------------------------
    ("POST", f"{_P}/workflow/phases/{{phase_id}}/context"): "manage",
    ("PUT", f"{_P}/workflow/phases/{{phase_id}}/runs"): "manage",
    ("PUT", f"{_P}/check/{{check_id}}/runs"): "manage",
    ("PUT", f"{_P}/endpoint/{{endpoint_id}}"): "manage",
    ("PUT", f"{_P}/endpoint/{{endpoint_id}}/runs"): "manage",
    ("POST", f"{_P}/endpoint/{{endpoint_id}}/reopen"): "manage",
    ("DELETE", f"{_P}/endpoint/{{endpoint_id}}"): "manage",
    ("DELETE", f"{_P}/feature-groups/{{group_id}}"): "manage",
    ("POST", f"{_P}/deepdive/{{deepdive_id}}/accept"): "manage",
    ("POST", f"{_P}/deepdive/{{deepdive_id}}/dismiss"): "manage",
    ("POST", f"{_P}/consultation/{{consultation_id}}/accept"): "manage",
    ("POST", f"{_P}/consultation/{{consultation_id}}/dismiss"): "manage",
    ("POST", f"{_P}/deepdive/{{deepdive_id}}/abandon"): "manage",
    ("PUT", f"{_P}/deepdive/{{deepdive_id}}/max-intents"): "manage",
    ("DELETE", f"{_P}/finding/{{finding_id}}"): "manage",
    ("POST", f"{_P}/project/credentials"): "manage",
    ("POST", f"{_P}/projects"): "manage",
    ("POST", f"{_P}/projects/switch"): "manage",
    # ---- oracle side ---------------------------------------------------------
    ("POST", f"{_P}/oracles"): "oracle",
    ("DELETE", f"{_P}/oracle/{{oracle_id}}"): "oracle",
    ("GET", f"{_P}/oracle/{{oracle_id}}/inbox"): "oracle",
    ("POST", f"{_P}/consultation/{{consultation_id}}/answer"): "oracle",
    ("POST", f"{_P}/consultation/{{consultation_id}}/reject"): "oracle",
    # ---- operator only -------------------------------------------------------
    ("POST", f"{_P}/workflow/phases/{{phase_id}}/modify-mode"): "operator",
    ("POST", f"{_P}/workflow/phases/{{phase_id}}/steps/{{step_id}}/disable"): "operator",
    ("POST", f"{_P}/workflow/phases/{{phase_id}}/steps/{{step_id}}/enable"): "operator",
}


def purpose_of(method: str, path: str) -> str | None:
    """Key into PURPOSES, or None for a writing call nobody sorted yet."""
    method = method.upper()
    return PURPOSE_OF_CALL.get((method, path)) or ("read" if method == "GET" else None)


# ---------- when an agent is reminded ----------

class Moment(NamedTuple):
    label: str
    # feature -> what the reminder says or needs, most fitting first. This is
    # also the order of the hints in the response.
    hints: dict[str, str]
    # Notes at this moment when the operator made them mandatory:
    # "needed", "global" (needed for a global check only) or "".
    notes: str = ""


MOMENTS: dict[str, Moment] = {
    "endpoint_focused": Moment("Endpoint focused", {
        "deepdive": "Names the deepdives that already touch this endpoint. Nothing when there are none."}),
    "check_focused": Moment("Check claimed", {
        "deepdive": "Go deeper on a lead. Only for global checks with high risk.",
        "oracle": "Ask when stuck on one point. High-risk global checks, when an oracle is registered."}),
    "check_passed": Moment("Check passed", {}, "global"),
    "check_vulnerable": Moment("Check vulnerable", {
        "finding": "Write the weakness up now.",
        "deepdive": "No reminder: the call itself asks for a yes or no with a reason.",
        "oracle": "A technical point about the confirmed weakness you can't explain. Only when an oracle is registered and leads are set to every result."}, "global"),
    "check_warning": Moment("Check warning", {
        "deepdive": "Names the deepdive shiftGRID suggested for it. Not when the call already carried a decision.",
        "oracle": "Names the consultation shiftGRID drafted; the question is missing. Only when an oracle is registered."}, "global"),
    "check_failed": Moment("Check failed", {
        "deepdive": "Names the deepdive shiftGRID suggested: try the other ways to test it.",
        "oracle": "How else could it be tested? Only when an oracle is registered."}),
    "finding_created": Moment("Finding created", {
        "evidence": "Attach raw output or a screenshot. Not for planners.",
        "deepdive": "If it could chain. Not for info findings, and not when the agent decided at its checks."}),
    "step_done": Moment("Step done", {
        "finding": "If the step showed a weakness. Once per phase.",
        "notes": "While notes are optional and none came with the call. Once per phase."}, "needed"),
    "step_skipped": Moment("Step skipped", {}, "needed"),
    "endpoint_finished": Moment("Endpoint finished", {
        "finding": "Only when a check here is vulnerable and no finding was written since.",
        "notes": "While notes are optional and none came with the call."}, "needed"),
}
