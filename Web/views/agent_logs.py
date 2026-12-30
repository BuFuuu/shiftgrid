"""Agent logs: what each agent did, newest first.

Two sources, merged by time:
- the requests it made (Application/activity.py), turned into sentences with a link to the
  item. shiftGRID records these itself, so they are complete;
- the commands it reported in a `command_log` with a finished step, check
  or deepdive fact. Those come with the result, so not while it still works,
  and only as far as the agent reported them.

The page opens with everyone: the latest workers as lines under the planner that started
them, "nickname (task)", and below that what all agents did. With ?agent= the log is
that of one agent; the workers stay above it. A worker's task is the item it claimed first. shiftGRID doesn't see
a worker being started, only its first request; the planner that was active last before it
counts as the one."""

import re
import time
from bisect import bisect_right
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from flask import render_template, request, url_for

from Application import activity, presence
from Domain.command_log import target_commands

from ..routes import web_bp, require_loaded, service, _common_ctx, OPERATOR_AGENT

PAGE = 300
LATEST_WORKERS = 14         # shown on top before "Show all"
SILENT_MS = 10 * 60_000     # a worker that holds an item this long without a request may be gone
PAUSE_MS = 60_000           # longer without a request between two items: it wasn't working then
STARTING_MS = 100_000       # a new worker may take this long to its first item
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
        # Every deepdive's first intent has the same title, so that one goes by its deepdive.
        self.intents = {(d["id"], i["id"]): i.get("title") for d in project.deepdives
                        for i in d.get("intents") or [] if i.get("kind") != "bootstrap"}
        self.oracles = {o["id"]: o["nickname"] for o in project.oracles}
        self.consultations = {c["id"]: c for c in project.consultations}
        self.phases = {p["id"]: p.get("name") for p in workflow.phases}
        self.steps = {}
        for phase in workflow.phases:
            for step in phase.get("steps", []):
                step_id = step.get("id") or step.get("check")
                self.steps[step_id] = (phase["id"], step.get("title") or step.get("name") or self.checks.get(step_id))

    def task(self, ids: dict) -> dict | None:
        """The item an agent claimed (activity.item_of), as {name, link, section}."""
        found = self.find(ids) if ids else None
        if not found:
            return None
        section = ("deepdives" if "deepdive_id" in ids else "endpoints" if "endpoint_id" in ids
                   else "checklist" if "check_id" in ids else "workflow")
        intent = self.intents.get((ids.get("deepdive_id"), ids.get("intent_id")))
        return {"name": intent or found[0], "link": found[1], "section": section}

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


def _tell_apart(entries: list[dict]) -> dict[tuple, str]:
    """{(id, nickname): id to show it under}, for agents that worked under another one's id.
    A worker can pick up the id file of an earlier one by mistake. It gives itself away by
    its own nickname after a pause, or by a nickname that another id already has. Without
    either, the agent just changed its nickname."""
    names: dict[tuple, str] = {}
    own: dict[str, str] = {}            # id -> its first nickname
    last: dict[str, int] = {}           # id -> its last request
    for e in entries:       # oldest first
        i, alias = e["agent"]["id"], e["agent"].get("alias") or e["agent"]["id"]
        if (i, alias) not in names:
            names[(i, alias)] = i
            if own.setdefault(i, alias) != alias:
                other = next((o for o, name in own.items() if name == alias and e["ts"] - last[o] < 10 * PAUSE_MS), None)
                if other or e["ts"] - last[i] > PAUSE_MS:
                    names[(i, alias)] = other or f"{i}.{alias}"
        last[i] = e["ts"]
        last[names[(i, alias)]] = e["ts"]
    return names


def name_tasks(sections: dict[str, list[dict]], project, workflow) -> dict[str, list[dict]]:
    """presence.by_section with each agent's claimed item by name instead of its ids."""
    if any(a["task"] for agents in sections.values() for a in agents):
        items = _Items(project, workflow)
        for agents in sections.values():
            for a in agents:
                a["task"] = (items.task(a["task"]) or {}).get("name", "")
    return sections


def _span(ms: int) -> str:
    s = max(0, round(ms / 1000))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m {s % 60:02d}s"
    return f"{s // 3600}h {s % 3600 // 60:02d}m"


def _worker(agent: dict, entries: list[dict], items: _Items, now: int) -> dict:
    """One worker as its line on the page: what it was started for and how that stands."""
    held, tasks = [], []
    # A bar per item, from the first request for it to the last. What an agent reads before
    # it claims an item, and writes up after it, belongs to that item. A long pause doesn't.
    edges, pause, before = [entries[0]["ts"]], None, entries[0]["ts"]
    for e in entries:       # oldest first
        if not held and e["ts"] - before > PAUSE_MS:
            pause = (before, e["ts"])
        before = e["ts"]
        if (item := activity.claim(e)):
            if item not in tasks:
                if tasks:
                    edges += pause or (e["ts"], e["ts"])
                tasks.append(item)
            pause = None
            held = [h for h in held if h != item] + [item]
        elif (item := activity.release(e)):
            held = [h for h in held if h != item]
    first, last = entries[0]["ts"], entries[-1]["ts"]
    if held:
        state = "silent" if now - last > SILENT_MS else "working"
    elif tasks:
        state = "done"
    else:
        state = "starting" if now - last <= STARTING_MS else "none"
    end = now if state == "working" else last
    edges.append(end)
    bars = [{"task": items.task(t), "start": a, "end": b} for t, a, b in zip(tasks or [{}], edges[::2], edges[1::2])]
    return {**agent, "bars": bars, "first": first, "last": last, "end": end, "state": state,
            "task": items.task(tasks[0]) if tasks else None, "more": [t for i in tasks[1:] if (t := items.task(i))],
            "took": _span(sum(b["end"] - b["start"] for b in bars)), "quiet": _span(now - last)}


class _Axis:
    """One time line for bars above each other, in percent: what is above each other ran
    at the same time. Long pauses in which nobody worked are cut short (`cuts`)."""

    def __init__(self, spans: list[tuple[int, int]]):
        busy: list[list[int]] = []
        for a, b in sorted(spans):
            if busy and a <= busy[-1][1]:
                busy[-1][1] = max(busy[-1][1], b)
            else:
                busy.append([a, b])
        self.busy = busy
        pause = max(1, sum(b - a for a, b in busy) // 20)
        self.times, places, self.long = [], [], []
        at = 0
        for n, (a, b) in enumerate(busy):
            if n:
                gap = a - busy[n - 1][1]
                at += min(gap, pause)
                if gap > pause:
                    self.long.append((busy[n - 1][1], a))
            self.times += [a, b]
            places += [at, at + b - a]
            at += b - a
        self.places = [p / max(1, at) * 100 for p in places]

    def at(self, ts: int) -> float:
        n = bisect_right(self.times, ts)
        if n == 0:
            return 0.0
        if n == len(self.times):
            return 100.0
        a, b = self.times[n - 1], self.times[n]
        x, y = self.places[n - 1], self.places[n]
        return x + (y - x) * (ts - a) / max(1, b - a)

    def bar(self, start: int, end: int, least: float) -> dict:
        left = self.at(start)
        width = min(100, max(least, self.at(end) - left))
        return {"left": round(min(left, 100 - width), 2), "width": round(width, 2)}

    def cuts(self) -> list[dict]:
        return [{"left": round((self.at(a) + self.at(b)) / 2, 2), "took": _span(b - a)} for a, b in self.long]

    def ticks(self, clock) -> list[dict]:
        """Times to write along the axis, at most about eight."""
        total = sum(b - a for a, b in self.busy)
        step = next((s for s in (10, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200) if total / 1000 / s <= 8), 14400) * 1000
        out: list[dict] = []
        edges = [self.busy[0][0], *(t for gap in self.long for t in gap), self.busy[-1][1]]
        for a, b in zip(edges[::2], edges[1::2]):       # the parts between the long pauses
            for ts in range(-(-a // step) * step, b + 1, step):
                left = self.at(ts)
                if left <= 96 and (not out or left - out[-1]["left"] >= 7):
                    out.append({"left": round(left, 2), "label": clock(ts, step < 60_000)})
        return out


def _clock(tz_name: str | None):
    tz = _zone(tz_name)
    return lambda ts, seconds=True: f"{datetime.fromtimestamp(ts / 1000, tz=tz):{'%H:%M:%S' if seconds else '%H:%M'}}"


def _merge(marks: list[dict]) -> list[dict]:
    """Marks that would lie on top of each other as one that lists them all."""
    out: list[dict] = []
    last: dict[bool, dict] = {}
    for m in marks:
        line = f"{m['time']}  {m['text']}"
        near = last.get(m["finding"])
        if near and m["left"] - near["left"] < 0.7:
            near["lines"].append(line)
        else:
            last[m["finding"]] = {**m, "lines": [line]}
            out.append(last[m["finding"]])
    return out


def _chart(team: dict, recorded: list[dict], items: _Items, clock) -> dict:
    """The large time line of a team: the planner, then its workers in the order of
    the small one, each with a bar per item and a mark per finding."""
    planner = team["planner"]
    workers = team["workers"]
    own: dict[str, list[dict]] = {}
    for e in recorded:
        own.setdefault(e["agent"]["id"], []).append(e)
    rows = [dict(w) for w in workers]
    steps = []
    if planner:
        # A planner is not busy with one item from start to end, so its bars are only the
        # items it took itself, and everything else it did is a thin mark.
        entries = own.get(planner["id"]) or []
        bars, taken = [], {}
        for e in entries:
            if (item := activity.claim(e)):
                taken.setdefault(tuple(sorted(item.items())), e["ts"])
            elif (item := activity.release(e)) and (start := taken.pop(tuple(sorted(item.items())), None)):
                bars.append({"task": items.task(item), "start": start, "end": e["ts"]})
        first, last = (entries[0]["ts"], entries[-1]["ts"]) if entries else (0, 0)
        steps = [e for e in entries if not e["call"].startswith("GET ") and (e.get("code") or 0) < 400]
        rows.insert(0, {**planner, "bars": bars, "first": first, "last": last, "end": last, "state": None,
                        "task": None, "more": [], "took": _span(last - first), "is_planner": True})
    spans = [(b["start"], b["end"]) for r in rows for b in r["bars"]] + [(e["ts"], e["ts"]) for e in steps]
    axis = _Axis(spans)
    for r in rows:
        r["bars"] = [{**b, **axis.bar(b["start"], b["end"], 0.6), "from": clock(b["start"]), "to": clock(b["end"]),
                      "took": _span(b["end"] - b["start"])} for b in r["bars"]]
        r["marks"] = []
        for e in (steps if r.get("is_planner") else own.get(r["id"]) or []):
            found = e["call"] == "POST /finding" and (e.get("code") or 0) < 400
            if found or r.get("is_planner"):
                a = _action(e, items)
                r["marks"].append({"left": round(axis.at(e["ts"]), 2), "finding": found, "time": clock(e["ts"]),
                                   "link": a["item"][1] if a["item"] else None,
                                   "text": f"{a['before']}{a['item'][0] if a['item'] else a['plain'] or ''}{a['after']}"})
        r["findings"] = sum(1 for m in r["marks"] if m["finding"])
        r["marks"] = _merge(r["marks"])
        r["from"], r["to"] = clock(r["first"]), clock(r["end"])
    # How many workers ran at once, from every start and end.
    work = [b for w in workers for b in w["bars"]]
    edges = sorted([(b["start"], 1) for b in work] + [(b["end"], -1) for b in work])
    now_at, most, idle, before = 0, 0, 0, None
    for ts, step in edges:
        if now_at == 0 and before is not None:
            idle += ts - before
        now_at += step
        most, before = max(most, now_at), ts
    sections = [k for k in ("workflow", "checklist", "endpoints", "deepdives")
                if any(b["task"] and b["task"]["section"] == k for r in rows for b in r["bars"])]
    return {"rows": rows, "ticks": axis.ticks(clock), "cuts": axis.cuts(), "most": most, "idle": _span(idle) if idle >= 1000 else None,
            "took": _span(max(w["end"] for w in workers) - min(w["first"] for w in workers)), "sections": sections,
            "findings": sum(r["findings"] for r in rows)}


def _teams(recorded: list[dict], agents: list[dict], items: _Items) -> list[dict]:
    """[{planner, workers}], the last active team first and in it the newest worker first.
    `planner` is None for workers without one."""
    now = int(time.time() * 1000)
    by_agent: dict[str, list[dict]] = {}
    for e in recorded:
        by_agent.setdefault(e["agent"]["id"], []).append(e)
    planners = {a["id"]: [e["ts"] for e in by_agent[a["id"]]] for a in agents
                if a["role"] == "planner" and a["id"] in by_agent}

    def started_by(ts: int) -> str | None:
        """The planner whose last request before `ts` is the most recent one."""
        before = {p: seen[i - 1] for p, seen in planners.items() if (i := bisect_right(seen, ts))}
        return max(before, key=before.get) if before else next(iter(planners), None)

    teams: dict[str | None, dict] = {a["id"]: {"planner": a, "workers": []} for a in agents if a["id"] in planners}
    for a in agents:
        if a["role"] == "worker" and a["id"] in by_agent:
            w = _worker(a, by_agent[a["id"]], items, now)
            teams.setdefault(started_by(w["first"]), {"planner": None, "workers": []})["workers"].append(w)
    out = [t for t in teams.values() if t["workers"]]
    for t in out:
        t["workers"].sort(key=lambda w: -w["first"])
        t["working"] = sum(1 for w in t["workers"] if w["state"] == "working")
    return out


def _starts(teams: list[dict]) -> list[dict]:
    """A line in the planner's log for each worker it started."""
    return [{"kind": "start", "ts": w["first"], "agent": t["planner"], "worker": w, "read": False, "outcome": None,
             "section": w["task"]["section"] if w["task"] else ""}
            for t in teams if t["planner"] for w in t["workers"]]


def _zone(tz_name: str | None):
    try:
        return ZoneInfo(tz_name or "Europe/Berlin")
    except (ZoneInfoNotFoundError, ValueError):
        return timezone.utc


def _by_day(rows: list[dict], tz_name: str | None) -> list[dict]:
    tz = _zone(tz_name)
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
    # Twice a minute anyway: how long a worker has been at it changes by itself.
    return f"{project.id}-{seen}-{project.data.get('updated_at', 0)}-{int(time.time() // 30)}"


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
    show = request.args.get("show") if request.args.get("show") in SHOW else "all"
    limit = max(PAGE, min(request.args.get("limit", PAGE, type=int), 20_000))
    every_worker = request.args.get("workers") == "all"

    items = _Items(project, s.workflow_for(project))
    recorded = activity.read(project.folder)
    commands = _commands(project, items)
    shown_as = _tell_apart(recorded)
    for e in recorded + commands:
        i = e["agent"].get("id")
        e["agent"] = {**e["agent"], "id": shown_as.get((i, e["agent"].get("alias") or i), i)}
    rows = [_action(e, items) for e in recorded] + commands
    rows.sort(key=lambda r: r["ts"])
    agents = _agents(rows)
    refused = lambda r: (r["outcome"] or ("",))[0] in ("refused", "failed")     # noqa: E731
    wanted = {
        "actions": lambda r: not r["read"] or refused(r),
        "commands": lambda r: r["kind"] == "command",
        "refused": refused,
        "all": lambda r: True,
    }[show]
    teams = _teams(recorded, agents, items)
    workers = {w["id"]: {**w, "planner": t["planner"]} for t in teams for w in t["workers"]}
    rows = [r for r in sorted(rows + _starts(teams), key=lambda r: -r["ts"]) if wanted(r)]
    clock = _clock(project.timezone)
    latest = {w["id"] for w in sorted(workers.values(), key=lambda w: -w["first"])[:LATEST_WORKERS]}
    for t in teams:
        t["shown"] = [w for w in t["workers"] if every_worker or w["id"] in latest or w["id"] == agent or w["state"] == "working"]
        axis = _Axis([(b["start"], b["end"]) for w in t["shown"] for b in w["bars"]])
        # Its points, so that the page knows which time is under the mouse.
        t["ticks"] = axis.ticks(clock)
        t["axis"] = [[ts, round(x, 3)] for ts, x in zip(axis.times, axis.places)]
        for w in t["shown"]:
            w["small"] = [{**b, **axis.bar(b["start"], b["end"], 1.5), "from": clock(b["start"]), "to": clock(b["end"]),
                           "took": _span(b["end"] - b["start"])} for b in w["bars"]]
        t["chart"] = _chart(t, recorded, items, clock)
    if agent:
        rows = [r for r in rows if r["agent"]["id"] == agent]
    if back := request.args.get("back", 0, type=int):       # the page wants to show this moment
        limit = min(20_000, max(limit, sum(1 for r in rows if r["ts"] >= back) + 40))
    return render_template(
        "_agent_logs_list.html" if part else "agent_logs.html",
        section="agent_logs",
        version=version,
        agents=agents,
        agent=agent,
        teams=[t for t in teams if t["shown"]],
        hidden_workers=len(workers) - sum(len(t["shown"]) for t in teams),
        worker=workers.get(agent),
        workers=workers,
        every_worker=every_worker,
        show=show,
        show_options=SHOW,
        days=_by_day(rows[:limit], project.timezone),
        total=len(rows),
        limit=limit,
        page=PAGE,
        nothing_recorded=not recorded,
        **({} if part else _common_ctx()),
    )
