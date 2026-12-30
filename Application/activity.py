"""What each agent did at the API, kept with the project for the Agent logs page.

shiftGRID sees every request an agent makes, so agents send nothing extra for
this. One line per request goes to activity.jsonl in the project folder: who, which
call, on which item, and how it ended. Never the texts or evidence themselves:
those are stored on the item, which the page links to.

The file is apart from project.json on purpose. Writing it does not count as a
change of the project, so a busy agent doesn't make open pages reload.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from . import presence

FILE = "activity.jsonl"
MAX_BYTES = 5_000_000       # then the older half goes
_MAX_BODY = 256_000         # bigger bodies are passed on but not looked at

# The last request of each agent: repeating a read (polling) is stored once.
_LAST: dict[str, tuple] = {}


def append(folder: Path, entry: dict) -> None:
    """Add one entry. A log must never break the call it is about."""
    path = Path(folder) / FILE
    try:
        if path.exists() and path.stat().st_size > MAX_BYTES:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
            path.write_text("".join(lines[len(lines) // 2:]), encoding="utf-8")
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n")
    except OSError:
        pass


def read(folder: Path) -> list[dict]:
    """All entries, oldest first. A broken line is skipped."""
    out = []
    try:
        with (Path(folder) / FILE).open(encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if isinstance(entry, dict) and isinstance(entry.get("agent"), dict):
                    out.append(entry)
    except OSError:
        pass
    return out


# What a call means for the item it is about. An agent claims an item before it
# works on it, and settles it with a result or hands it back.
_STEP_CALLS = ("PUT /workflow/phases/{phase_id}/steps/{step_id}", "PUT /workflow/{workflow_id}/step/{step_id}")
_CHECK = "PUT /check/{check_id}/status"
_INTENT = "POST /deepdive/{deepdive_id}/intent/{intent_id}/"
_ENDPOINT = "POST /endpoint/{endpoint_id}/"
_RESULTS = ("done", "skipped", "passed", "vulnerable", "warning", "failed", "not applicable")


def item_of(ids: dict) -> dict:
    """The ids that name the item an agent claims: an intent, an endpoint, a check
    or a step. A check on an endpoint belongs to the endpoint."""
    for keys in (("deepdive_id", "intent_id"), ("endpoint_id",), ("check_id",), ("step_id",)):
        if all(ids.get(k) for k in keys):
            return {k: ids[k] for k in keys}
    return {}


def claim(entry: dict) -> dict:
    """The item this call claimed, or {}."""
    call, ids, status = entry.get("call", ""), entry.get("ids") or {}, entry.get("set")
    if (entry.get("code") or 0) >= 400:
        return {}
    if call in (_INTENT + "focus", _ENDPOINT + "focus"):
        return item_of(ids)
    if status == "focused" and (call in _STEP_CALLS or (call == _CHECK and not ids.get("endpoint_id"))):
        return item_of(ids)
    return {}


def release(entry: dict) -> dict:
    """The item this call settled or handed back, or {}."""
    call, ids, status = entry.get("call", ""), entry.get("ids") or {}, entry.get("set")
    if (entry.get("code") or 0) >= 400:
        return {}
    if call in (_INTENT + "fact", _INTENT + "unfocus", _ENDPOINT + "finish", _ENDPOINT + "unfocus"):
        return item_of(ids)
    if status in (*_RESULTS, "pending") and (call in _STEP_CALLS or (call == _CHECK and not ids.get("endpoint_id"))):
        return item_of(ids)
    if call == "PUT /endpoint/{endpoint_id}" and status == "tested":
        return item_of(ids)
    return {}


def _json(raw: bytes) -> dict:
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _short(value, limit: int = 80) -> str | None:
    return value[:limit] if isinstance(value, str) and value else None


def _why_refused(answer: dict) -> str | None:
    """The error code of a refusal, or the start of its message."""
    detail = answer.get("detail")
    if isinstance(detail, list):    # a body or parameter that doesn't fit: name the fields
        where = [str((e.get("loc") or ["?"])[-1]) for e in detail if isinstance(e, dict)]
        return "invalid " + ", ".join(dict.fromkeys(where))[:120]
    source = detail if isinstance(detail, dict) else answer
    return _short(source.get("error")) or _short(source.get("message"), 160) or _short(detail, 160)


class Recorder:
    """Pure-ASGI middleware around the agent API. require_agent (Api/deps.py) puts
    the agent on the request; without one nothing is recorded."""

    def __init__(self, app, service):
        self.app = app
        self.service = service

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        # Filled by `request.state` further in, which writes into this very dict.
        state = scope.setdefault("state", {})
        headers = dict(scope.get("headers") or [])
        is_json = b"json" in headers.get(b"content-type", b"")
        sent, got = bytearray(), bytearray()
        status = 0

        async def watch_receive():
            message = await receive()
            if is_json and message["type"] == "http.request" and len(sent) <= _MAX_BODY:
                sent.extend(message.get("body", b""))
            return message

        async def watch_send(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            elif message["type"] == "http.response.body" and len(got) <= _MAX_BODY:
                got.extend(message.get("body", b""))
            await send(message)

        await self.app(scope, watch_receive, watch_send)
        agent = state.get("agent")
        if agent is not None and self.service.is_loaded:
            self._record(scope, agent, status,
                         _json(bytes(sent)) if len(sent) <= _MAX_BODY else {},
                         _json(bytes(got)) if len(got) <= _MAX_BODY else {})

    def _record(self, scope, agent, status: int, body: dict, answer: dict) -> None:
        route = getattr(scope.get("route"), "path", None)
        if not route:
            return
        ids = {k: str(v)[:80] for k, v in (scope.get("path_params") or {}).items()}
        if _short(body.get("endpoint_id")):
            ids["endpoint_id"] = _short(body["endpoint_id"])
        entry = {
            "ts": int(time.time() * 1000),
            "agent": {"id": agent.id[:80], "alias": agent.alias[:80], "role": agent.role},
            "model": _short(agent.model),
            "call": f"{scope['method']} {route.removeprefix('/api/v1')}",
            "ids": ids,
            "code": status,
        }
        same = (entry["call"], tuple(sorted(ids.items())), status, self.service.current.id)
        if scope["method"] == "GET" and _LAST.get(agent.id) == same:
            return
        _LAST[agent.id] = same
        if _short(body.get("status"), 20):
            entry["set"] = _short(body["status"], 20)
        if status >= 400:
            entry["error"] = _why_refused(answer)
        else:
            decision = body.get("deepdive_decision")
            if isinstance(decision, dict):
                entry["deepdive"] = bool(decision.get("start"))
            if answer.get("looped"):
                entry["looped"] = True
            if scope["method"] == "POST" and _short(answer.get("id")):
                entry["new_id"] = _short(answer["id"])
        append(self.service.current.folder, entry)
        presence.progress(agent.id, claimed=claim(entry), released=release(entry))
