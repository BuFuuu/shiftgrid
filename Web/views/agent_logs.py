"""Agent logs: what each agent did, newest first.

Two sources, merged by time:
- the requests it made (Application/activity.py), turned into sentences with a link to the
  item. shiftGRID records these itself, so they are complete;
- the commands it reported in a `command_log` with a finished step, check
  or deepdive fact. Those come with the result, so not while it still works,
  and only as far as the agent reported them."""

import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from flask import render_template, request, url_for

from Application import activity, presence
from Domain.command_log import target_commands

from ..routes import web_bp, require_loaded, service, _common_ctx, OPERATOR_AGENT

PAGE = 300
SHOW = {
    "actions": "Actions",
    "commands": "Commands",
    "refused": "Refused",
    "all": "With reads",
}

# What a call does, starting with the verb. {item} is the item's name and link,
# {set} the status it sent. A call that is not listed shows as method and path.
_STEP = "/workflow/phases/{phase_id}/steps/{step_id}"
_DOES = {
    "POST /projects": "create a project",
    "POST /projects/switch": "switch to another project",
    "POST /project/credentials": "add credentials",
    "GET /project/info": "read the scope",
    "GET /workflow/now": "ask what to do next",
    "POST /workflow/advance": "advance to the next phase",
    "POST /workflow/phases/{phase_id}/context": "change the instructions of {item}",
    "PUT /workflow/phases/{phase_id}/runs": "change how often {item} runs",
    f"PUT {_STEP}": "update {item}",
    "PUT /workflow/{workflow_id}/step/{step_id}": "update {item}",
    f"POST {_STEP}/raw-captures": "attach evidence to {item}",
    f"POST {_STEP}/scripts": "upload a script to {item}",
    "GET /work": "look for work",
    "GET /work/all": "look for work",
    "GET /checklist/next": "ask for the next check",
    "PUT /check/{check_id}/status": "update {item}",
    "PUT /check/{check_id}/observations": "write observations on {item}",
    "PUT /check/{check_id}/runs": "change how often {item} runs",
    "POST /check/{check_id}/raw-captures": "attach evidence to {item}",
    "POST /check/{check_id}/artifacts": "attach a file of its own to {item}",
    "POST /endpoint": "add the endpoint {item}",
    "PUT /endpoint/{endpoint_id}": "change the endpoint {item}",
    "DELETE /endpoint/{endpoint_id}": "delete an endpoint",
    "PUT /endpoint/{endpoint_id}/runs": "change how often {item} is tested",
    "PUT /endpoint/{endpoint_id}/feature-group": "put {item} in a group",
    "POST /endpoint/{endpoint_id}/focus": "start the endpoint {item}",
    "POST /endpoint/{endpoint_id}/unfocus": "hand back the endpoint {item}",
    "POST /endpoint/{endpoint_id}/checks-adjusted": "choose the checks for {item}",
    "POST /endpoint/{endpoint_id}/finish": "finish the endpoint {item}",
    "POST /endpoint/{endpoint_id}/reopen": "reopen the endpoint {item}",
    "POST /feature-groups": "add a group of endpoints",
    "DELETE /feature-groups/{group_id}": "delete a group of endpoints",
    "POST /deepdives": "start the deepdive {item}",
    "POST /deepdives/suggest": "suggest the deepdive {item}",
    "POST /deepdive/{deepdive_id}/accept": "accept the deepdive {item}",
    "POST /deepdive/{deepdive_id}/dismiss": "dismiss the deepdive {item}",
    "POST /deepdive/{deepdive_id}/abandon": "abandon the deepdive {item}",
    "PUT /deepdive/{deepdive_id}/max-intents": "change the budget of {item}",
    "POST /deepdive/{deepdive_id}/reason/focus": "start planning the deepdive {item}",
    "POST /deepdive/{deepdive_id}/reason/release": "stop planning the deepdive {item}",
    "POST /deepdive/{deepdive_id}/reason": "plan the next ideas of the deepdive {item}",
    "POST /deepdive/{deepdive_id}/intent/{intent_id}/focus": "start an idea of the deepdive {item}",
    "POST /deepdive/{deepdive_id}/intent/{intent_id}/unfocus": "hand back an idea of the deepdive {item}",
    "POST /deepdive/{deepdive_id}/intent/{intent_id}/fact": "record a result in the deepdive {item}",
    "POST /deepdive/{deepdive_id}/fact/{fact_id}/raw-captures": "attach evidence to the deepdive {item}",
    "POST /deepdive/{deepdive_id}/fact/{fact_id}/artifacts": "attach a file of its own to the deepdive {item}",
    "POST /oracles": "register as the oracle {item}",
    "DELETE /oracle/{oracle_id}": "remove an oracle",
    "POST /oracle/{oracle_id}/consult": "ask the oracle {item}",
    "GET /oracle/{oracle_id}/inbox": "check its inbox",
    "POST /consultation/{consultation_id}/answer": "answer the question {item}",
    "POST /consultation/{consultation_id}/reject": "reject the question {item}",
    "GET /notes": "read the notes",
    "PATCH /notes": "change the notes",
    "GET /findings": "read the findings",
    "POST /finding": "write the finding {item}",
    "PUT /finding/{finding_id}": "change the finding {item}",
    "DELETE /finding/{finding_id}": "delete a finding",
    "POST /finding/{finding_id}/raw-captures": "attach evidence to the finding {item}",
    "POST /finding/{finding_id}/artifacts": "attach a file of its own to the finding {item}",
}
# The same three calls do different things depending on the status they send.
_BY_STATUS = {
    "focused": "start {item}", "pending": "hand back {item}", "done": "finish {item}", "skipped": "skip {item}",
}
_STATUS_CALLS = (f"PUT {_STEP}", "PUT /workflow/{workflow_id}/step/{step_id}", "PUT /check/{check_id}/status")
_CREATES = {"POST /endpoint": "endpoint_id", "POST /finding": "finding_id", "POST /deepdives": "deepdive_id",
            "POST /deepdives/suggest": "deepdive_id", "POST /oracles": "oracle_id",
            "POST /oracle/{oracle_id}/consult": "consultation_id"}
_PAST = {"read": "read", "write": "wrote", "choose": "chose", "put": "put", "skip": "skipped", "stop": "stopped",
         "plan": "planned"}


_NAMED = re.compile(r"the (\w+) \{item\}")      # without a name, "the finding X" becomes "a finding"


def _past(sentence: str) -> str:
    verb, _, rest = sentence.partition(" ")
    done = _PAST.get(verb) or verb + ("d" if verb.endswith("e") else "ed")
    return f"{done} {rest}".strip()


class _Items:
    """Names and links of the project's items. An item that is gone keeps its id."""

    def __init__(self, project, workflow):
        self.checks = {c["id"]: c["title"] for c in project.checklist}
        self.endpoints = {e["id"]: e["name"] for e in project.endpoints}
        self.findings = {f["id"]: f["title"] for f in project.findings}
        self.deepdives = {d["id"]: d.get("title") for d in project.deepdives}
        self.oracles = {o["id"]: o["nickname"] for o in project.oracles}
        self.consultations = {c["id"]: c for c in project.consultations}
        self.phases = {p["id"]: p.get("name") for p in workflow.phases}
        self.steps = {}
        for phase in workflow.phases:
            for step in phase.get("steps", []):
                step_id = step.get("id") or step.get("check")
                self.steps[step_id] = (phase["id"], step.get("title") or step.get("name") or self.checks.get(step_id))

    def find(self, ids: dict) -> tuple[str, str | None] | None:
        """(name, link) of the most specific item the ids point at."""
        def at(endpoint, anchor):
            return f"{url_for(endpoint)}#{anchor}"

        if i := ids.get("consultation_id"):
            c = self.consultations.get(i) or {}
            name = self.oracles.get(c.get("oracle_id")) if "oracle_id" in ids else c.get("title")
            return (name or i, at("web.oracles", f"consultation-{i}") if c else None)
        if i := ids.get("oracle_id"):
            return (self.oracles.get(i) or i, url_for("web.oracles"))
        if i := ids.get("deepdive_id"):
            return (self.deepdives.get(i) or i, at("web.deepdives", f"deepdive-{i}") if i in self.deepdives else None)
        if i := ids.get("finding_id"):
            return (self.findings.get(i) or i, at("web.findings", f"finding-{i}") if i in self.findings else None)
        e = ids.get("endpoint_id")
        if i := ids.get("check_id"):
            name = self.checks.get(i) or i
            if e:
                return (f"{name} on {self.endpoints.get(e) or e}", at("web.endpoints", f"endpoint-check-{i}-{e}"))
            return (name, at("web.checklist", f"check-{i}"))
        if e:
            return (self.endpoints.get(e) or e, at("web.endpoints", f"endpoint-{e}") if e in self.endpoints else None)
        if i := ids.get("step_id"):
            phase, name = self.steps.get(i) or (ids.get("phase_id"), None)
            return (name or i, at("web.workflow", f"phase-{phase}") if phase else None)
        if i := ids.get("phase_id"):
            return (self.phases.get(i) or i, at("web.workflow", f"phase-{i}"))
        return None


def _action(entry: dict, items: _Items) -> dict:
    """One recorded request as a line of the log."""
    call, ids, status = entry.get("call", ""), dict(entry.get("ids") or {}), entry.get("set")
    if call in _CREATES and entry.get("new_id"):
        ids[_CREATES[call]] = entry["new_id"]
    code = entry.get("code") or 0
    does = _DOES.get(call)
    if call in _STATUS_CALLS and status:
        does = _BY_STATUS.get(status, f"mark {{item}} as {status}")
    item = items.find(ids)
    if does is None and call.startswith("GET ") and item:
        does = "read {item}"
    if does and "{item}" in does and item is None:
        does = _NAMED.sub(lambda m: ("an " if m[1][0] in "aeiou" else "a ") + m[1], does).replace(" {item}", "")
    if does and code >= 400:
        does = "try to " + does
        text = "tried" + does.removeprefix("try")
    else:
        text = _past(does) if does else None
    plain = None
    if text is None:    # not in the table: the call itself says it best
        text, plain = ("read", call.removeprefix("GET ")) if call.startswith("GET ") else ("called", call)
    before, _, after = text.partition("{item}")
    outcome = None
    if code >= 400:
        reason = str(entry.get("error") or code)
        outcome = ("failed" if code >= 500 else "refused",
                   reason.replace("_", " ") if " " not in reason else reason)
    elif entry.get("deepdive") is not None:
        outcome = ("note", "decided to start a deepdive" if entry["deepdive"] else "decided against a deepdive")
    elif entry.get("looped"):
        outcome = ("note", "another run starts")
    return {
        "kind": "action", "ts": entry.get("ts") or 0, "agent": entry["agent"], "model": entry.get("model"),
        "read": call.startswith("GET "), "call": call, "before": before, "after": after,
        "item": item if "{item}" in text else None, "plain": plain, "outcome": outcome,
        "section": presence.section_for("/api/v1" + call.partition(" ")[2]),
    }


def _ms(ts) -> int:
    """An agent's UTC timestamp ("2026-11-11T14:03:22.481Z") as epoch ms."""
    try:
        at = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return 0
    return int((at if at.tzinfo else at.replace(tzinfo=timezone.utc)).timestamp() * 1000)


def _commands(project, items: _Items) -> list[dict]:
    """Every command the project's command logs hold."""
    logs = []
    for key, state in project.workflow_steps.items():
        phase_id, _, step_id = key.partition("/")
        logs.append((state.get("command_log"), {"phase_id": phase_id, "step_id": step_id}, "workflow"))
    for check in project.checklist:
        for endpoint_id, result in (check.get("results") or {}).items():
            if endpoint_id == "_global":
                logs.append((result.get("command_log"), {"check_id": check["id"]}, "checklist"))
            else:
                logs.append((result.get("command_log"), {"check_id": check["id"], "endpoint_id": endpoint_id}, "endpoints"))
    for dd in project.deepdives:
        for fact in dd.get("facts") or []:
            # The entries of a fact don't name the agent; the fact does.
            log = [{**e, "agent": fact.get("created_by")} for e in fact.get("command_log") or []]
            logs.append((log, {"deepdive_id": dd["id"]}, "deepdives"))
    out = []
    for log, ids, section in logs:
        for e in target_commands(log):
            agent = e.get("agent") or {}
            out.append({
                "kind": "command", "ts": _ms(e.get("ts")), "section": section, "read": False, "outcome": None,
                "agent": agent if agent.get("id") else {"id": "", "alias": "unknown"},
                "title": e.get("title") or "", "command": str(e.get("command") or ""), "item": items.find(ids),
            })
    return out


def _agents(rows: list[dict]) -> list[dict]:
    """Everyone in the log, the last active first. The latest name, role and model win."""
    seen: dict[str, dict] = {}
    for r in rows:      # oldest first
        a = seen.setdefault(r["agent"]["id"], {"id": r["agent"]["id"], "count": 0, "model": None, "role": None})
        a["alias"] = r["agent"].get("alias") or a["id"]
        a["role"] = r["agent"].get("role") or a["role"]
        a["model"] = r.get("model") or a["model"]
        a["count"] += not r["read"]
        a["last"] = r["ts"]
    if OPERATOR_AGENT["id"] in seen:
        seen[OPERATOR_AGENT["id"]]["role"] = "operator"
    return sorted(seen.values(), key=lambda a: -a["last"])


def _by_day(rows: list[dict], tz_name: str | None) -> list[dict]:
    try:
        tz = ZoneInfo(tz_name or "Europe/Berlin")
    except (ZoneInfoNotFoundError, ValueError):
        tz = timezone.utc
    days: list[dict] = []
    for r in rows:
        at = datetime.fromtimestamp(r["ts"] / 1000, tz=tz)
        day = f"{at:%A}, {at.day} {at:%B %Y}" if r["ts"] else "Time not known"
        if not days or days[-1]["day"] != day:
            days.append({"day": day, "rows": []})
        days[-1]["rows"].append({**r, "time": at.strftime("%H:%M:%S") if r["ts"] else ""})
    return days


def _version(project) -> str:
    """Changes whenever the log may have, so the page can ask cheaply."""
    try:
        stat = (project.folder / activity.FILE).stat()
        seen = f"{stat.st_mtime_ns}-{stat.st_size}"
    except OSError:
        seen = "0"
    return f"{project.id}-{seen}-{project.data.get('updated_at', 0)}"


@web_bp.get("/project/agent-logs")
@require_loaded
def agent_logs():
    s = service()
    project = s.current
    version = _version(project)
    part = request.args.get("part") == "1"
    if part and request.args.get("v") == version:
        return "", 204
    agent = request.args.get("agent") or None
    show = request.args.get("show") if request.args.get("show") in SHOW else "actions"
    limit = max(PAGE, min(request.args.get("limit", PAGE, type=int), 20_000))

    items = _Items(project, s.workflow_for(project))
    recorded = activity.read(project.folder)
    rows = [_action(e, items) for e in recorded] + _commands(project, items)
    rows.sort(key=lambda r: r["ts"])
    agents = _agents(rows)
    refused = lambda r: (r["outcome"] or ("",))[0] in ("refused", "failed")     # noqa: E731
    wanted = {
        "actions": lambda r: not r["read"] or refused(r),
        "commands": lambda r: r["kind"] == "command",
        "refused": refused,
        "all": lambda r: True,
    }[show]
    rows = [r for r in reversed(rows) if wanted(r) and (agent is None or r["agent"]["id"] == agent)]
    return render_template(
        "_agent_logs_list.html" if part else "agent_logs.html",
        section="agent_logs",
        version=version,
        agents=agents,
        agent=agent,
        show=show,
        show_options=SHOW,
        days=_by_day(rows[:limit], project.timezone),
        total=len(rows),
        limit=limit,
        page=PAGE,
        nothing_recorded=not recorded,
        **({} if part else _common_ctx()),
    )
