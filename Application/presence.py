"""Live agent/oracle presence — who is active right now, for the nav icons.

Presence is runtime-only and lives in process memory: it is rebuilt from the
API requests agents make and is never written to disk (so a busy agent does not
cause a write on every call). A restart clears it, which is the right meaning of
"live" — nobody is present until they call again.

An agent is "present" on exactly one menu section: the one its most recent API
request maps to (see ``section_for``). A request that belongs to no page, such as
reading the credentials, leaves it where it was. ``by_section`` returns the agents per
section, most-recently-active first. An agent stays: its icon gets dimmer the longer it
is quiet, but doesn't go. Only a worker that finished its item leaves, a few seconds
after its last request. The nav does the glow and fade on the client (live.js), so this
module just reports ages and never has to be polled on a timer server-side.
"""

from __future__ import annotations

import time
from threading import Lock

# A worker that is done is still reported this long after its last request. The icon
# fades in 5 seconds (live.js), from when the page hears of it, which can take 5 more.
DONE_S = 10
# How long an agent's details are kept for the card on an item it still holds: a scan
# can run for minutes without a request.
KEEP_S = 30 * 60

# Longest sensible prefix of the API route -> the menu section its icon sits on.
# Checked in order, so list the more specific prefixes first. Paths are the
# mounted route templates, e.g. "/api/v1/endpoint/{endpoint_id}" — placeholders,
# never real ids, so nothing identifying is carried here or shown on hover.
_SECTION_RULES: list[tuple[str, str]] = [
    ("/api/v1/oracle", "oracles"),
    ("/api/v1/consultation", "oracles"),
    ("/api/v1/workflow", "workflow"),
    ("/api/v1/work", "workflow"),
    ("/api/v1/checklist", "checklist"),
    ("/api/v1/check", "checklist"),
    ("/api/v1/endpoint", "endpoints"),
    ("/api/v1/feature-group", "endpoints"),
    ("/api/v1/deepdive", "deepdives"),
    ("/api/v1/finding", "findings"),
    ("/api/v1/notes", "notes"),
]
# Everything else (project info, credentials, project list, bootstrap) maps here.
# The sidebar shows no mark for it: it has no page an agent would be working on,
# so ``record`` keeps the agent on the page it was on before.
_FALLBACK = "scope"

_LOCK = Lock()
_SEEN: dict[str, dict] = {}


def section_for(path: str) -> str:
    for prefix, section in _SECTION_RULES:
        if path.startswith(prefix):
            return section
    return _FALLBACK


def record(
    *,
    project_id: str | None,
    agent_id: str | None,
    alias: str | None,
    model: str | None,
    method: str,
    path: str,
    role: str | None = None,
    skills: str | None = None,
) -> None:
    """Note that this agent just made an authenticated API request. Keeps only
    the latest request per agent, so the menu never fills with copies."""
    if not (agent_id or "").strip():
        return
    names = list(dict.fromkeys(n.strip()[:64] for n in (skills or "").split(",") if n.strip()))[:12]
    now = time.time()
    section = section_for(path)
    with _LOCK:
        before = _SEEN.get(agent_id, {})
        # A request without the header keeps what the agent reported before.
        names = names or before.get("skills", [])
        if section == _FALLBACK and before and before["project_id"] == project_id and now - before["ts"] <= KEEP_S:
            section = before["section"]
        _SEEN[agent_id] = {
            "skills": names,
            "project_id": project_id,
            "alias": (alias or "").strip() or agent_id,
            "model": (model or "").strip(),
            "role": role or "",
            "method": method,
            "path": path,
            "section": section,
            "ts": now,
            **({"task": before["task"], "done": before["done"]}
               if before and before["project_id"] == project_id else {"task": {}, "done": False}),
        }


def progress(agent_id: str, *, claimed: dict, released: dict) -> None:
    """The item (its ids) that the request just recorded claimed, or settled or handed back."""
    with _LOCK:
        r = _SEEN.get(agent_id)
        if r is None:
            return
        if claimed:
            r["task"], r["done"] = claimed, False
        elif released:
            r["done"] = True


def by_section(project_id: str | None, *, now: float | None = None) -> dict[str, list[dict]]:
    """{section: [worker, ...]}, each worker most-recently-active first. ``age_ms`` lets the
    client animate the glow/fade without a reload, whatever its own clock says; ``done`` is
    a worker that finished its item; ``task`` holds the ids of the item it claimed last;
    ``what`` is the last request as method + route."""
    now = time.time() if now is None else now
    with _LOCK:
        records = list(_SEEN.items())
    out: dict[str, list[dict]] = {}
    for agent_id, r in records:
        # Keep an agent to its own project; project-less calls (bootstrap,
        # project list) show on whatever project is open.
        rp = r.get("project_id")
        if project_id is not None and rp is not None and rp != project_id:
            continue
        age = now - r["ts"]
        # Workers do one item and end. Every other agent goes on after finishing one.
        done = r["done"] and r["role"] == "worker"
        if done and age > DONE_S:
            continue
        out.setdefault(r["section"], []).append({
            "id": agent_id,
            "alias": r["alias"],
            "model": r["model"],
            "role": r["role"],
            "skills": r["skills"],
            "method": r["method"],
            "path": r["path"],
            "what": f'{r["method"]} {r["path"]}',
            "ts_ms": int(r["ts"] * 1000),
            "age_ms": int(age * 1000),
            "done": done,
            "task": r["task"],
        })
    for workers in out.values():
        workers.sort(key=lambda w: w["ts_ms"], reverse=True)
    return out


def card_for(tag: dict, project_id: str | None) -> dict:
    """The hover card for the agent behind a stored {id, alias, role?} tag (a
    focus mark). Live details are added only while the agent is remembered (KEEP_S), so
    after a restart or a long silence the card shows just what the tag holds."""
    with _LOCK:
        r = dict(_SEEN.get(tag.get("id")) or {})
    if r and (r["project_id"] not in (None, project_id) or time.time() - r["ts"] > KEEP_S):
        r = {}
    card = {
        "id": tag.get("id"),
        "alias": tag.get("alias") or tag.get("id"),
        "role": tag.get("role") or r.get("role", ""),
        "model": r.get("model", ""),
        "skills": r.get("skills", []),
    }
    if r:
        card.update(method=r["method"], path=r["path"], ts_ms=int(r["ts"] * 1000))
    return card


def clear() -> None:
    """Drop all presence (used by tests)."""
    with _LOCK:
        _SEEN.clear()
