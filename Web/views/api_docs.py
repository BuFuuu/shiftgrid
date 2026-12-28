"""The API page: every call of the agent API, grouped by the page of the Web UI
it works on. Clicking one opens all its details and an Execute button, which
opens the interactive OpenAPI docs for just that call.

Everything is read from the live OpenAPI spec (Api/help.py), so a new or changed
call shows up here by itself."""

import json

from flask import abort, current_app, render_template, url_for
from markupsafe import Markup

from Api.help import call_reference
from Application import presence

from ..routes import web_bp, require_loaded, _common_ctx
from .agent_guide import inline

# (section, title, page endpoint). `section` also picks the icon and the colour.
GROUPS = (
    ("start", "Getting started", None),
    ("projects", "Projects", "management.projects"),
    ("scope", "Scope", "scope_bp.scope"),
    ("workflow", "Workflow", "web.workflow"),
    ("checklist", "Checklist", "web.checklist"),
    ("endpoints", "Endpoints", "web.endpoints"),
    ("deepdives", "Deepdives", "web.deepdives"),
    ("oracles", "Oracles", "web.oracles"),
    ("notes", "Notes", "web.notes"),
    ("findings", "Findings", "web.findings"),
)
_OPEN_CALLS = ("/help", "/agent-id")     # need no identity and no token


@web_bp.app_template_filter("api_text")
def _api_text(text: str) -> Markup:
    """A docstring line with its `code` and **bold** formatted (inline() escapes the rest)."""
    return Markup(inline(text or ""))


def _group_of(call: dict) -> str:
    if call["short"] in _OPEN_CALLS:
        return "start"
    if call["short"].startswith("/projects"):
        return "projects"
    return presence.section_for(call["path"])


def _calls() -> list[dict]:
    api_app = current_app.extensions.get("shiftgrid.api_app")
    if api_app is None:
        abort(404)
    return call_reference(api_app)


@web_bp.get("/project/api")
@require_loaded
def api_docs():
    calls = _calls()
    groups = []
    for section, title, endpoint in GROUPS:
        members = [c for c in calls if _group_of(c) == section]
        if members:
            url = url_for(endpoint) if endpoint in current_app.view_functions else None
            groups.append({"section": section, "title": title, "url": url, "calls": members})
    return render_template("api_docs.html", section="api_docs", groups=groups, call_count=len(calls), **_common_ctx())


@web_bp.get("/project/api/<call_id>")
@require_loaded
def api_call(call_id):
    """One call with everything there is to know about it (the panel on the API page)."""
    call = next((c for c in _calls() if c["id"] == call_id), None)
    if call is None:
        abort(404)
    return render_template(
        "_api_call.html",
        c=call,
        params=[p for p in call["params"] if p["in"] != "header"],
        example_line=json.dumps(call["body_example"]) if call["body_example"] else None,
        needs_identity=call["short"] not in _OPEN_CALLS,
    )
