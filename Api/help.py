"""Agent-facing API front door (`GET /api/v1/help`).

Returns a single `{"help": "<everything>"}` payload. The body is a template
string (markdown): a short default ships built in (see `help.md`), or a caller
can inject its own via the factory's `help_template` knob.

A template may contain the token `{{ENDPOINTS}}`, which is replaced at request
time with a compact list of calls and their fields, rendered from the live
OpenAPI spec and sorted by what a call is for (Api/catalog.py). Templates
without the token get no listing.
"""
import copy
import re
import uuid
from pathlib import Path

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.openapi.docs import get_swagger_ui_html
from pydantic import BaseModel

from Domain import QUICK_MAX_INTENTS

from .catalog import PURPOSE_OF_CALL, PURPOSES, purpose_of
from .oracle_access import front_door_denied, is_oracle
from .roles import OPERATOR_AGENT, owner_of_call, parse_role

ENDPOINTS_TOKEN = "{{ENDPOINTS}}"


# Served by GET /api/v1/agent-id alongside a freshly minted id. Explains why an
# identity is needed, how to persist it, and the subagent variant. Kept as a
# constant (not a template file) because it is short and self-contained.
_AGENT_ID_HELP = """\
# Your shiftGRID agent identity

shiftGRID is worked **concurrently** — a planner, its workers (or one general agent), and the human
operator all act on one shared project. So every request must say *who* is
acting, so work can be claimed (avoiding two agents on the same thing) and
attributed once done.

**Every API request except `GET /api/v1/help` and `GET /api/v1/agent-id` must
carry two headers:**

    X-Agent-Id: <your id>
    X-Agent-Alias: <your alias>
    X-Agent-Model: <the model you are>
    X-Agent-Skills: <skills you have loaded, comma-separated, if any>

Calls without them are rejected (HTTP 400).

## First, check for an existing identity
Before using the `agent_id` served with this response, look for a
`.shiftgrid-agent-id` file in your current working directory.

- **If it exists**, use it as-is: line 1 is your id, line 2 is your alias. Do
  NOT mint a new one — you were probably just restarted and should keep the
  same identity.
- **If it does not exist**, adopt the `agent_id` from this response and:
  1. Think up a funny alias, **4–7 characters** long (e.g. `zorp`, `mr-byte`).
  2. Write the file with exactly two lines —

         <agent_id>
         <alias>

Then send these on every request via the headers above. Send `X-Agent-Model`
with the model you are too, so your work and oracle consultations are attributed.

## Subagents
If you know you are a **subagent** (shorter-lived, more temporal), do not touch
`.shiftgrid-agent-id`. Instead create your own file at
`/tmp/.shiftgrid-agent-id-<uuid>` with the same two lines (id on line 1, alias
on line 2), and use those values in your headers.

## Role
If you were started as a **planner** or a **worker**, also send
`X-Agent-Role: planner` or `X-Agent-Role: worker` on every request. Planners
plan and decide but never test; workers test but never plan or decide. Calls
that belong to the other role are refused (403). Without the header you are a
general agent and may do everything. The operator decides per project whether it
takes one general agent or planners and workers. See the Roles section of `GET /api/v1/help`.
"""

_TEMPLATE_FILE = Path(__file__).resolve().parent / "help.md"
_DEFAULT_TEMPLATE = _TEMPLATE_FILE.read_text(encoding="utf-8")
DEFAULT_HELP_TEMPLATE = _DEFAULT_TEMPLATE


def _current(template: str) -> str:
    """The guide as help.md says it right now, so an edit needs no restart. A
    template the app was started with instead of help.md is used as it is."""
    if template is not _DEFAULT_TEMPLATE:
        return template
    try:
        return _TEMPLATE_FILE.read_text(encoding="utf-8")
    except OSError:
        return template


class HelpResponse(BaseModel):
    """The whole front door, as one string. `help` carries the configured
    template with the endpoint listing (if requested) already spliced in."""

    help: str


class AgentIdResponse(BaseModel):
    """A freshly minted agent id plus the instructions for using and persisting
    it. `agent_id` is a 5-char hex token; `help` is markdown."""

    agent_id: str
    help: str


# Per-endpoint listing for {{ENDPOINTS}}: rendered from the OpenAPI spec on
# first request, then cached for the process lifetime.

_api_description_cache: dict[str | None, str] = {}


def _ad_resolve_ref(schema: dict, root: dict) -> tuple[dict, str | None]:
    ref = schema.get("$ref")
    if not ref or not ref.startswith("#/components/schemas/"):
        return schema, None
    name = ref.rsplit("/", 1)[-1]
    return root.get("components", {}).get("schemas", {}).get(name, {}), name


def _ad_type_str(schema: dict, root: dict) -> str:
    if not schema:
        return "any"
    if schema.get("format") == "binary":
        return "file"
    if "$ref" in schema:
        _, name = _ad_resolve_ref(schema, root)
        return name or "object"
    if "anyOf" in schema or "oneOf" in schema:
        parts = [_ad_type_str(s, root) for s in schema.get("anyOf") or schema.get("oneOf") or []]
        non_null = [p for p in parts if p != "null"]
        if len(non_null) == 1 and "null" in parts:
            return non_null[0] + "?"
        return "|".join(parts)
    if "allOf" in schema:
        return "&".join(_ad_type_str(s, root) for s in schema["allOf"])
    t = schema.get("type")
    if t == "array":
        return f"list[{_ad_type_str(schema.get('items', {}), root)}]"
    if t == "object":
        return "object"
    if isinstance(t, list):
        return "|".join(t)
    return t or "any"


def _ad_response_type(operation: dict, root: dict) -> str | None:
    responses = operation.get("responses") or {}
    for code in ("200", "201", "default"):
        resp = responses.get(code)
        if not resp:
            continue
        content = (resp.get("content") or {}).get("application/json")
        if not content:
            continue
        return _ad_type_str(content.get("schema") or {}, root)
    return None


# The listing agents read. One line per call, without what the guide's text or
# the path already says, because every agent pays for it in tokens.

_LISTING_LEGEND = (
    # {command} is filled in from the live spec.
    "Paths start with `/api/v1`. `?` marks optional fields, fields without a type are strings, `upload` means "
    "multipart/form-data, `+notes` stands for notes_old_string?, notes_new_string?, no_new_notes?: boolean. "
    "A `Command` is {command}."
)
_NOTES_FIELDS = ("notes_old_string", "notes_new_string", "no_new_notes")

# Not listed: calls an agent is refused anyway, and the guide itself.
_UNLISTED_PURPOSES = ("oracle", "operator")
_UNLISTED_CALLS = {("GET", "/api/v1/help")}

_OPERATOR_HEADERS = {"x-agent-id": OPERATOR_AGENT["id"], "x-agent-alias": OPERATOR_AGENT["alias"]}


def _compact_type(schema: dict, root: dict) -> str:
    """'' for a string, else a short type. Objects are spelled out as {a, b?}."""
    options = [s for s in schema.get("anyOf") or [schema] if s.get("type") != "null"]
    if len(options) > 1:
        return "|".join(_compact_type(s, root) or "string" for s in options)
    schema, name = _ad_resolve_ref(options[0], root)
    if name == "CommandLogEntry":
        return "Command"   # used in several calls; the legend spells it out
    if schema.get("properties"):
        return "{" + _compact_fields(schema, root) + "}"
    kind = schema.get("type", "string")
    if kind == "array":
        return f"list[{_compact_type(schema.get('items', {}), root) or 'string'}]"
    return "" if kind == "string" else kind


def _compact_fields(schema: dict, root: dict) -> str:
    schema, _ = _ad_resolve_ref(schema, root)
    props = schema.get("properties") or {}
    required = set(schema.get("required") or [])
    takes_notes = all(f in props for f in _NOTES_FIELDS)
    parts = []
    for name, sub in props.items():
        if takes_notes and name in _NOTES_FIELDS:
            continue
        kind = _compact_type(sub, root)
        parts.append(name + ("" if name in required else "?") + (f": {kind}" if kind else ""))
    return ", ".join(parts + ["+notes"] * takes_notes)


def _compact_call(path: str, op: dict, root: dict) -> str:
    """Path, query names and body fields of one call."""
    line = path.removeprefix("/api/v1")
    query = [p["name"] for p in op.get("parameters") or [] if p.get("in") == "query"]
    if query:
        line += "?" + "&".join(query)
    content = (op.get("requestBody") or {}).get("content") or {}
    if "application/json" in content:
        line += "  " + _compact_fields(content["application/json"].get("schema") or {}, root)
    elif "multipart/form-data" in content:
        line += "  upload: " + _compact_fields(content["multipart/form-data"].get("schema") or {}, root)
    return line.rstrip()


def _render_api_description(spec: dict, role: str | None = None) -> str:
    """The calls sorted by what they are for, one per line; the reads, which
    need no explanation, together per resource. With a role ('planner' or
    'worker'), calls that belong to the other role (Api.roles) are left out."""
    by_purpose: dict[str | None, list[tuple[str, str, dict]]] = {}
    for path, methods in (spec.get("paths") or {}).items():
        for method, op in methods.items():
            method = method.upper()
            owner = owner_of_call(method, path)
            if (method, path) in _UNLISTED_CALLS or (role is not None and owner not in (None, role)):
                continue
            by_purpose.setdefault(purpose_of(method, path), []).append((method, path, op))

    order = {call: i for i, call in enumerate(PURPOSE_OF_CALL)}   # written down in working order
    command = _compact_fields({"$ref": "#/components/schemas/CommandLogEntry"}, spec)
    blocks = [_LISTING_LEGEND.replace("{command}", f"`{{{command}}}`")]
    for key in [*PURPOSES, None]:
        calls = by_purpose.get(key)
        if not calls or key in _UNLISTED_PURPOSES:
            continue
        lines = [f"## {PURPOSES[key][0] if key else 'Other'}", ""]
        if key == "read":
            groups: dict[str, list[str]] = {}
            for _, path, op in sorted(calls, key=lambda c: c[1]):
                resource = path.removeprefix("/api/v1/").split("/", 1)[0].rstrip("s")
                groups.setdefault(resource, []).append(_compact_call(path, op, spec))
            lines += ["GET " + ", ".join(paths) for paths in groups.values()]
        else:
            calls.sort(key=lambda c: (order.get(c[:2], len(order)), c[1]))
            lines += [f"{method} {_compact_call(path, op, spec)}" for method, path, op in calls]
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def _doc_text(op: dict) -> str:
    """An operation's docstring with its line breaks inside paragraphs undone."""
    paragraphs = re.split(r"\n\s*\n", (op.get("description") or "").strip())
    return "\n".join(" ".join(p.split()) for p in paragraphs if p.strip())


def _first_sentence(text: str) -> str:
    """Up to the first full stop that ends a sentence ("e.g." doesn't)."""
    line = text.split("\n", 1)[0]
    m = re.search(r"(?<!e\.g)(?<!i\.e)\.(?=\s+[A-Z`'(]|$)", line)
    return line[:m.start() + 1] if m else line


def _field_rows(schema: dict, root: dict, prefix: str = "", depth: int = 0) -> list[dict]:
    """An object's fields as rows; those of nested objects follow with a dotted name."""
    schema, _ = _ad_resolve_ref(schema, root)
    required = set(schema.get("required") or [])
    rows = []
    for name, sub in (schema.get("properties") or {}).items():
        options = [s for s in sub.get("anyOf") or [sub] if s.get("type") != "null"]
        inner, _ = _ad_resolve_ref(options[0], root) if options else ({}, None)
        rows.append({
            "name": prefix + name, "type": _ad_type_str(sub, root), "required": name in required,
            "text": " ".join((sub.get("description") or inner.get("description") or "").split()),
            "values": [str(v) for v in sub.get("enum") or inner.get("enum") or []],
            "default": sub.get("default"),
        })
        many = inner.get("type") == "array"
        nested, _ = _ad_resolve_ref(inner.get("items") or {}, root) if many else (inner, None)
        if nested.get("properties") and depth < 2:
            rows += _field_rows(nested, root, f"{prefix}{name}{'[]' if many else ''}.", depth + 1)
    return rows


def _example_value(schema: dict, root: dict):
    schema = next((s for s in schema.get("anyOf") or [schema] if s.get("type") != "null"), {})
    schema, _ = _ad_resolve_ref(schema, root)
    if schema.get("enum"):
        return schema["enum"][0]
    if schema.get("properties"):
        required = set(schema.get("required") or [])
        return {n: _example_value(s, root) for n, s in schema["properties"].items() if n in required}
    return {"array": [], "boolean": True, "integer": 1, "number": 1, "object": {}}.get(schema.get("type"), "...")


def call_reference(api_app) -> list[dict]:
    """Every call with all its details, as data: what the operator UI's API page
    shows. Read from the live OpenAPI spec, so it always matches the API."""
    spec = api_app.openapi()
    order = {call: i for i, call in enumerate(PURPOSE_OF_CALL)}
    calls = []
    for path, methods in (spec.get("paths") or {}).items():
        for method, op in methods.items():
            method = method.upper()
            text = _doc_text(op) or (op.get("summary") or "")
            params = [{
                "name": p["name"], "in": p["in"], "required": bool(p.get("required")),
                "type": _ad_type_str(p.get("schema") or {}, spec), "default": (p.get("schema") or {}).get("default"),
                "text": " ".join((p.get("description") or "").split()), "values": (p.get("schema") or {}).get("enum") or [],
            } for p in op.get("parameters") or []]
            content = (op.get("requestBody") or {}).get("content") or {}
            kind = "json" if "application/json" in content else "upload" if "multipart/form-data" in content else ""
            schema = (content.get("application/json") or content.get("multipart/form-data") or {}).get("schema") or {}
            answer = next(((r.get("content") or {}).get("application/json", {}).get("schema") or {}
                           for code, r in (op.get("responses") or {}).items() if code.startswith("2")), {})
            if answer.get("type") == "array":
                answer = answer.get("items") or {}
            purpose = purpose_of(method, path)
            calls.append({
                "id": op["operationId"], "method": method, "path": path, "short": path.removeprefix("/api/v1"),
                "purpose": PURPOSES[purpose][0] if purpose else "",
                "by": {"oracle": "oracle", "operator": "operator"}.get(purpose) or owner_of_call(method, path),
                "summary": _first_sentence(text), "text": text,
                "params": params, "body_kind": kind, "body": _field_rows(schema, spec) if kind else [],
                "body_example": _example_value(schema, spec) if kind == "json" else None,
                "returns": _ad_response_type(op, spec) or "", "fields": _field_rows(answer, spec),
                "order": order.get((method, path), len(order)),
            })
    calls.sort(key=lambda c: (c["method"] == "GET", c["order"], c["path"]))
    return calls


def _endpoint_listing(spec_provider, role: str | None = None) -> str:
    if role not in _api_description_cache:
        _api_description_cache[role] = _render_api_description(spec_provider(), role)
    return _api_description_cache[role]


def _settings_section(state) -> str:
    """What the operator set for the loaded project (the options on the Scope
    page), as the guide's first section. Nothing without a project."""
    service = getattr(state, "service", None)
    if service is None or not service.is_loaded:
        return ""
    p = service.current
    checks = service.effort(p)["checks"]
    lines = [
        "Notes are mandatory: finishing a step, a global check or an endpoint needs a notes diff or "
        "`no_new_notes: true`."
        if p.notes_required else
        "Notes are optional: write down only what the rest of the test needs.",
        "Deepdives can be long: they may use their full intent budget."
        if p.full_deepdives else
        f"Deepdives are kept short: at most {QUICK_MAX_INTENTS} intents each. Start one only for a strong lead and "
        "take the most direct way.",
    ]
    lines.append({
        "off": "shiftGRID does not suggest deepdives or oracles after a result; reach for them yourself.",
        "warnings": "After a warning or failed result on a check that is not low-priority, shiftGRID adds a suggested "
                    "deepdive and, if an oracle is registered, a drafted consultation. Accept or dismiss them.",
        "all": "After every warning, failed or vulnerable result, low-priority included, shiftGRID adds a suggested "
               "deepdive (for a weakness, your own deepdive decision replaces it) and, if an oracle is registered, "
               "a drafted consultation. Accept or dismiss them.",
    }[p.auto_leads])
    if not p.agent_mode_set:
        lines.append(
            "One general agent, or a planner with workers: both are allowed. A planner starts one worker per item. "
            "Agents don't talk to each other; they share results through shiftGRID."
        )
    elif p.multi_agent:
        lines.append(
            "Multiple agents are allowed: a planner and its workers. Every request needs `X-Agent-Role`; general "
            "agents are refused. If you were started without a role and can start sub-agents, be the planner; if you "
            "can't, stop and ask the operator to set Agents to 'only one'. The planner starts one worker per item. "
            "Agents don't talk to each other; they share results through shiftGRID."
        )
    else:
        lines.append(
            "Only one agent is allowed: do the whole test yourself, start no sub-agents and send no `X-Agent-Role`. "
            "Planners and workers are refused."
        )
    if p.full_coverage:
        lines.append("All checks are tested, including low-priority ones.")
    elif checks["skipped"]:
        lines.append(
            f"Low-priority checks are skipped ({checks['skipped']} of {checks['total']}): spend no time on minor hardening "
            "topics. If the target clearly calls for a skipped check, `GET /api/v1/checklist/titles?left_out=true` "
            "lists them, and focusing a global one brings it back. Do that rarely."
        )
    else:
        lines.append("All checks are tested, but some extra review steps of the workflow are skipped.")
    return (
        "# Settings for this project\n\nSet by the operator. They win over the rest of this guide and over your "
        "skill.\n\n" + "\n".join(f"- {line}" for line in lines) + "\n\n"
    )


def guide_text(api_app) -> str:
    """The agent guide as GET /api/v1/help builds it, with {{ENDPOINTS}} left in
    for the listing. Used by the operator UI, which has its own API page."""
    return _settings_section(api_app.state) + _current(getattr(api_app.state, "help_template", _DEFAULT_TEMPLATE))


def _call_spec(spec: dict, operation_id: str) -> dict:
    """The OpenAPI spec cut down to one call. The identity headers are filled in, so
    the operator can run it right away under their own mark."""
    for path, methods in spec.get("paths", {}).items():
        for method, op in methods.items():
            if op.get("operationId") != operation_id:
                continue
            op = copy.deepcopy(op)
            for p in op.get("parameters") or []:
                mine = _OPERATOR_HEADERS.get(p["name"].lower())
                if p["in"] == "header" and mine:
                    p["schema"] = {"type": "string", "default": mine}
            return {**spec, "paths": {path: {method: op}}}
    raise HTTPException(status_code=404, detail=f"no call {operation_id!r}")


def _token_notice(request: Request) -> str:
    """The 'token required' paragraph while shiftGRID listens beyond
    localhost (set by the factory from Server/auth.py), otherwise nothing."""
    return getattr(request.app.state, "token_notice", "")


def build_help_router(help_template: str = _DEFAULT_TEMPLATE) -> APIRouter:
    """Router exposing `GET /help` for the given template. The endpoint listing
    is spliced in lazily only when the template uses the `{{ENDPOINTS}}` token."""
    router = APIRouter()

    @router.get("/help", response_model=HelpResponse)
    def api_help(request: Request, x_agent_role: str | None = Header(default=None)) -> HelpResponse:
        """Front door for agents. Always start here. With X-Agent-Role, the
        endpoint listing shows only the calls your role may make."""
        role = parse_role(x_agent_role)
        if is_oracle(role):
            raise front_door_denied()
        body = _token_notice(request) + _settings_section(request.app.state) + _current(help_template)
        if ENDPOINTS_TOKEN in body:
            listing = _endpoint_listing(request.app.openapi, role)
            if role is not None:
                listing = f"(Only the calls a {role} may make.)\n\n{listing}"
            body = body.replace(ENDPOINTS_TOKEN, listing)
        return HelpResponse(help=body)

    @router.get("/openapi-call/{operation_id}.json", include_in_schema=False)
    def call_openapi(operation_id: str, request: Request) -> dict:
        """The OpenAPI spec with only this call."""
        return _call_spec(request.app.openapi(), operation_id)

    @router.get("/docs/call/{operation_id}", include_in_schema=False)
    def call_docs(operation_id: str, request: Request):
        """Interactive docs (Swagger UI) for one call, ready to execute."""
        _call_spec(request.app.openapi(), operation_id)     # 404 for an unknown one
        return get_swagger_ui_html(
            openapi_url=f"/api/v1/openapi-call/{operation_id}.json",
            title=f"shiftGRID API - {operation_id}",
            swagger_ui_parameters={"docExpansion": "full", "tryItOutEnabled": True, "defaultModelsExpandDepth": -1},
        )

    @router.get("/agent-id", response_model=AgentIdResponse)
    def api_agent_id(request: Request, x_agent_role: str | None = Header(default=None)) -> AgentIdResponse:
        """Mint a new 5-char agent id and explain how to persist and send it.
        One of the two endpoints (with /help) that need no identity headers
        and, off localhost, no token."""
        if is_oracle(parse_role(x_agent_role)):
            raise front_door_denied()
        return AgentIdResponse(
            agent_id=uuid.uuid4().hex[:5],
            help=_token_notice(request) + _AGENT_ID_HELP,
        )

    return router
