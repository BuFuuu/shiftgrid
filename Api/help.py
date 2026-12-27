"""Agent-facing API front door (`GET /api/v1/help`).

Returns a single `{"help": "<everything>"}` payload. The body is a template
string (markdown): a short default ships built in (see `help.md`), or a caller
can inject its own via the factory's `help_template` knob.

A template may contain the token `{{ENDPOINTS}}`, which is replaced at request
time with a flat, token-efficient per-endpoint listing rendered from the live
OpenAPI spec. Templates without the token (e.g. the default) get no
listing.
"""
import copy
import uuid
from pathlib import Path

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.openapi.docs import get_swagger_ui_html
from pydantic import BaseModel

from Domain import QUICK_MAX_INTENTS

from .oracle_access import front_door_denied, is_oracle
from .roles import ROLES, owner_of_call, parse_role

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

_DEFAULT_TEMPLATE = (Path(__file__).resolve().parent / "help.md").read_text(encoding="utf-8")
DEFAULT_HELP_TEMPLATE = _DEFAULT_TEMPLATE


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


def _ad_fields(schema: dict, root: dict) -> str:
    resolved, _ = _ad_resolve_ref(schema, root)
    props = resolved.get("properties") or {}
    if not props:
        return _ad_type_str(resolved, root)
    required = set(resolved.get("required") or [])
    parts = []
    for name, sub in props.items():
        sep = ":" if name in required else "?:"
        parts.append(f"{name}{sep}{_ad_type_str(sub, root)}")
    return ", ".join(parts)


def _ad_params(operation: dict, root: dict) -> str:
    qs = []
    for p in operation.get("parameters") or []:
        if p.get("in") != "query":
            continue
        sep = "=" if p.get("required") else "?="
        qs.append(f"{p['name']}{sep}{_ad_type_str(p.get('schema') or {}, root)}")
    return "&".join(qs)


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


def _ad_body(operation: dict, root: dict) -> str | None:
    body = operation.get("requestBody")
    if not body:
        return None
    content = body.get("content") or {}
    json_c = content.get("application/json")
    if json_c:
        return _ad_fields(json_c.get("schema") or {}, root)
    # File-upload routes (raw captures) carry a multipart/form-data body, not JSON.
    # Render its form fields too, prefixed so the agent knows to send a real upload.
    mp = content.get("multipart/form-data")
    if mp:
        return "multipart/form-data " + _ad_fields(mp.get("schema") or {}, root)
    return None


def _top_segment(path: str) -> str:
    parts = [p for p in path.split("/") if p]
    return parts[0] if parts else ""


def _render_api_description(spec: dict, role: str | None = None) -> str:
    """Endpoint lines grouped by top-level path segment. Each line:

        METHOD /path?query  body: ...  -> ResponseType  - summary

    With a role ('planner' or 'worker'), calls that belong to the other role
    (Api.roles) are left out."""
    lines: list[str] = []
    paths = spec.get("paths") or {}
    prev_group: str | None = None
    for path in sorted(paths):
        methods = paths[path]
        group = _top_segment(path)
        first_in_group = group != prev_group
        prev_group = group
        emitted_for_path = False
        for method in ("get", "post", "put", "patch", "delete"):
            op = methods.get(method)
            if not op:
                continue
            owner = owner_of_call(method, path)
            if role is not None and owner is not None and owner != role:
                continue
            if first_in_group and not emitted_for_path and lines:
                lines.append("")
            emitted_for_path = True
            line = f"{method.upper()} {path}"
            qs = _ad_params(op, spec)
            if qs:
                line += f"?{qs}"
            body = _ad_body(op, spec)
            if body:
                line += f"  body: {body}"
            resp = _ad_response_type(op, spec)
            if resp:
                line += f"  → {resp}"
            note = (op.get("summary") or (op.get("description") or "")).strip()
            if note:
                line += f"  - { ' '.join(note.split()) }"
            lines.append(line)
    return "\n".join(lines)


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
        "Notes are mandatory: every commit needs a notes diff."
        if p.notes_required else
        "Notes are optional: write down only what the rest of the test needs.",
        "Deepdives can be long: they may use their full intent budget."
        if p.full_deepdives else
        f"Deepdives are kept short: at most {QUICK_MAX_INTENTS} intents each. Start one only for a strong lead and "
        "take the most direct way.",
    ]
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
        lines.append("All checks are tested, including low-risk ones.")
    elif checks["skipped"]:
        lines.append(
            f"Low-risk checks are skipped ({checks['skipped']} of {checks['total']}): spend no time on minor hardening "
            "topics. If the target clearly calls for a skipped check, `GET /api/v1/checklist/titles?left_out=true` "
            "lists them, and focusing a global one brings it back. Do that rarely."
        )
    else:
        lines.append("All checks are tested, but some extra review steps of the workflow are skipped.")
    return (
        "# Settings for this project\n\nSet by the operator. They win over the rest of this guide and over your "
        "skill.\n\n" + "\n".join(f"- {line}" for line in lines) + "\n\n"
    )


def help_parts(api_app, role: str | None = None) -> tuple[str, str, str]:
    """The agent guide as GET /api/v1/help builds it for `role`, in three
    parts: the text before the endpoint listing, the listing (only the calls
    the role may make), and the text after it. Used by the operator UI."""
    template = _settings_section(api_app.state) + getattr(api_app.state, "help_template", _DEFAULT_TEMPLATE)
    if ENDPOINTS_TOKEN not in template:
        return template, "", ""
    before, after = template.split(ENDPOINTS_TOKEN, 1)
    return before, _endpoint_listing(api_app.openapi, role), after


def _role_spec(spec: dict, role: str) -> dict:
    """The OpenAPI spec cut down to the calls `role` may make: calls that
    belong to the other role (Api.roles) are left out."""
    out = copy.deepcopy(spec)
    paths = {}
    for path, ops in out.get("paths", {}).items():
        kept = {m: op for m, op in ops.items()
                if owner_of_call(m, path) in (None, role)}
        if kept:
            paths[path] = kept
    out["paths"] = paths
    info = out.setdefault("info", {})
    info["title"] = f"{info.get('title', 'shiftGRID API')} — {role}"
    info["description"] = (
        f"Only the calls a **{role}** may make. Send `X-Agent-Role: {role}` with "
        "`X-Agent-Id` and `X-Agent-Alias`.\n\n" + info.get("description", "")
    )
    return out


def _known_role(role: str) -> str:
    if role not in ROLES:
        raise HTTPException(status_code=404, detail=f"no docs for role {role!r}; use planner or worker")
    return role


def _token_notice(request: Request) -> str:
    """The 'token required' paragraph while shiftGRID listens beyond
    localhost (set by the factory from auth.py), otherwise nothing."""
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
        body = _token_notice(request) + _settings_section(request.app.state) + help_template
        if ENDPOINTS_TOKEN in body:
            listing = _endpoint_listing(request.app.openapi, role)
            if role is not None:
                listing = f"(Only the calls a {role} may make.)\n\n{listing}"
            body = body.replace(ENDPOINTS_TOKEN, listing)
        return HelpResponse(help=body)

    @router.get("/openapi-{role}.json", include_in_schema=False)
    def role_openapi(role: str, request: Request) -> dict:
        """The OpenAPI spec with only the calls this role may make."""
        return _role_spec(request.app.openapi(), _known_role(role))

    @router.get("/docs/{role}", include_in_schema=False)
    def role_docs(role: str):
        """Interactive docs (Swagger UI) for one role: planner or worker."""
        _known_role(role)
        return get_swagger_ui_html(
            openapi_url=f"/api/v1/openapi-{role}.json",
            title=f"shiftGRID API — {role}",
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
