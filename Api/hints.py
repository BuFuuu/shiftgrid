"""Reminders of optional features: the `suggestions` in responses.

Which feature comes up when is one table, MOMENTS in Api/catalog.py. Here is
how each reminder is worded and when it stays out.

- A reminder is advice, never a gate, and sits beside the required `next`.
- The same reminder is not repeated: an agent gets it once per moment and item.
  An agent that reads the same line fifty times stops reading it, and pays for
  it in tokens every time.
- The text names ids and counts, never text an agent copied from the target
  (titles, observations). A response is where agents look for instructions, so
  target text must not end up in one of these.
"""

from __future__ import annotations

from collections import OrderedDict

from .catalog import MOMENTS
from .schemas import NextAction

# What was already shown: (project, agent, moment, feature, item). In memory
# only; after a restart a reminder may come once more, which is fine.
_SHOWN: OrderedDict[tuple, None] = OrderedDict()
_SHOWN_MAX = 5000


def _first_time(key: tuple) -> bool:
    if key in _SHOWN:
        return False
    _SHOWN[key] = None
    while len(_SHOWN) > _SHOWN_MAX:
        _SHOWN.popitem(last=False)
    return True


def suggest(moment: str, project, agent, item: str, **ctx) -> list[NextAction]:
    """The reminders for `moment`, most fitting first; often none. `item` is what
    the agent just worked on: each reminder comes once per agent, moment and item."""
    out = []
    for feature in MOMENTS[moment].hints:
        action = _BUILDERS[feature](moment, project, agent, ctx)
        if action is not None and _first_time((project.id, agent.id, moment, feature, item)):
            out.append(action)
    return out


# ---------- one builder per feature: the reminder, or None when it doesn't fit ----------

_FINDING_EXAMPLE = {
    "title": "short name of the weakness", "severity": "medium",
    "description": "what it is, every affected place, how to reproduce it",
    "recommendation": "how to fix it",
}


def _finding(moment, project, agent, ctx) -> NextAction | None:
    if moment == "endpoint_finished":
        endpoint = ctx["endpoint"]
        vulnerable = sum(
            1 for c in project.checklist
            if ((c.get("results") or {}).get(endpoint["id"]) or {}).get("status") == "vulnerable"
        )
        since = endpoint.get("focused_at") or 0
        if not vulnerable or any((f.get("updated_at") or 0) >= since for f in project.findings):
            return None
        why = (f"{vulnerable} check(s) on this endpoint are vulnerable, and no finding was written or updated "
               "since it was claimed. ")
    elif moment == "step_done":
        why = "Did this step show a weakness you have not written up yet? "
    else:
        why = "You confirmed a weakness. If it has no finding yet, write it now. "
    return NextAction(
        action="write_finding", method="POST", path="/api/v1/finding",
        why=why + "One finding per weakness, listing every affected place; "
            "PUT /api/v1/finding/{finding_id} extends an existing one.",
        example_body=dict(_FINDING_EXAMPLE),
    )


def _evidence(moment, project, agent, ctx) -> NextAction | None:
    if agent.role == "planner":   # attaching captures is worker work
        return None
    base = f"/api/v1/finding/{ctx['finding']['id']}"
    return NextAction(
        action="attach_evidence", method="POST", path=f"{base}/raw-captures",
        why="Attach the proof: raw tool output, a captured response or a screenshot (multipart, `file`, "
            f"`source_type`, `description`, agent_composed=false). A PoC you wrote goes to {base}/artifacts.",
    )


def _existing_deepdives(project, endpoint_id: str) -> list[dict]:
    """Active and complete deepdives about an endpoint, active ones first."""
    def touches(dd):
        nodes = [dd, *dd.get("intents", []), *dd.get("facts", [])]
        return any(endpoint_id in (n.get("endpoint_ids") or []) for n in nodes)
    found = [d for d in project.deepdives if d.get("status") in ("active", "complete") and touches(d)]
    return sorted(found, key=lambda d: d["status"] != "active")


def _deepdive(moment, project, agent, ctx) -> NextAction | None:
    if moment == "endpoint_focused":
        found = _existing_deepdives(project, ctx["endpoint"]["id"])
        if not found:
            return None
        named = ", ".join(f"{d['id']} ({d['status']})" for d in found[:3])
        more = f" and {len(found) - 3} more" if len(found) > 3 else ""
        return NextAction(
            action="read_deepdive", method="GET", path=f"/api/v1/deepdive/{found[0]['id']}",
            why=f"Already explored in depth here: deepdive {named}{more}. Read what it proved before you test.",
        )
    if moment == "check_focused":
        if (ctx.get("check") or {}).get("risk_potential") != "high":
            return None
        worker = agent.role == "worker"
        why = ("Test it on your own first. If that opens a lead worth chasing in depth -- an attack chain, or "
               "several directions to try one by one -- a deepdive plans those directions and works through them.")
        return NextAction(
            action="suggest_deepdive" if worker else "consider_deepdive", method="POST",
            path="/api/v1/deepdives/suggest" if worker else "/api/v1/deepdives", why=why,
        )
    if moment == "check_vulnerable":
        return None     # the call asked for a decision (Api/routers/checklist.py)
    origin = "the weakness this builds on"
    if moment == "finding_created":
        finding = ctx["finding"]
        if finding.get("severity") == "info" or project.decides_on_deepdives(agent.id):
            return None
        origin = f"finding {finding['id']}: what it gives you"
        lead = ""
    elif moment == "check_warning":
        lead = "This isn't confirmed yet, but if it holds up it may go further. "
    else:
        lead = ""
    chain = lead + ("If it could chain into something bigger (another user or tenant, an admin action, "
                    "a second service), ")
    if agent.role == "worker":
        return NextAction(
            action="suggest_deepdive", method="POST", path="/api/v1/deepdives/suggest",
            why=chain + "suggest a deepdive so the planner can pursue the chain. Skip it if it stands alone.",
            example_body={"title": "short name of the chain", "origin": origin,
                          "goal": "what the chain would prove", "why": "what you saw that makes it worth it"},
        )
    return NextAction(
        action="consider_deepdive", method="POST", path="/api/v1/deepdives",
        why=chain + "a deepdive pursues that chain from origin to goal. Skip it if it stands alone.",
        example_body={"title": "short name of the chain", "origin": origin, "goal": "what the chain would prove"},
    )


# An oracle is a standing offer, not a fallback for anything: another model to ask
# one technical question when you are stuck or lack knowledge. These are the moments
# where being stuck is most likely; it can always be reached through GET /oracles.
_ORACLE_WHY = {
    "check_focused": "A high-risk check. Test it yourself, but if you get stuck on a single technical point, an "
                     "oracle can give a second opinion or knowledge you lack -- one self-contained question. ",
    "check_warning": "This is suspicious but unconfirmed. If your own tests can't settle it, an oracle can give a "
                     "second opinion: is it real, and how could you prove it? ",
    "check_failed": "The check could not run. An oracle may know another way to test it. ",
}


def _oracle(moment, project, agent, ctx) -> NextAction | None:
    if not project.oracles:
        return None
    if moment == "check_focused" and (ctx.get("check") or {}).get("risk_potential") != "high":
        return None
    return NextAction(
        action="consider_oracle", method="GET", path="/api/v1/oracles",
        why=_ORACLE_WHY[moment] + "Pick one from the list, then consult it with one self-contained prompt.",
    )


def _notes(moment, project, agent, ctx) -> NextAction | None:
    # Where notes are mandatory the call itself asks for them.
    if project.notes_required or ctx.get("noted"):
        return None
    return NextAction(
        action="edit_notes", method="PATCH", path="/api/v1/notes",
        why="Did this show something the rest of the test needs to know? Then add it to the notes, else skip this.",
    )


_BUILDERS = {"notes": _notes, "finding": _finding, "evidence": _evidence, "deepdive": _deepdive, "oracle": _oracle}
