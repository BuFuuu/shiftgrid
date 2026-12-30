from functools import wraps

from flask import Blueprint, render_template, request, redirect, url_for, current_app, flash, jsonify

from Api.roles import OPERATOR_AGENT
from Application import presence
from Domain import ProjectNotFoundError
from Infrastructure import WORKFLOW_ALIASES

web_bp = Blueprint("web", __name__)

# Identity stamped on items the human operator focuses/finishes from the Web UI,
# mirroring the agents' X-Agent-Id / X-Agent-Alias tags. Agents have no auth here;
# the operator is simply a fixed, well-known identity (OPERATOR_AGENT).


def service():
    return current_app.config["PROJECT_SERVICE"]


def _project_home():
    """Endpoint a loaded project lands on. Configurable via the PROJECT_HOME
    app config; defaults to the workflow page."""
    return current_app.config.get("PROJECT_HOME", "web.workflow")


def _projects_view():
    """Endpoint to return to after creating while a project is already loaded.
    Configurable via the PROJECTS_VIEW app config; defaults to the landing page."""
    return current_app.config.get("PROJECTS_VIEW", "web.landing")


def _require_loaded():
    if not service().is_loaded:
        return redirect(url_for("web.landing"))
    return None


def require_loaded(view):
    """View decorator: redirect to the landing page when no project is loaded,
    otherwise run the view. Replaces the `r = _require_loaded(); if r: return r`
    guard at the top of project-scoped handlers."""
    @wraps(view)
    def wrapper(*args, **kwargs):
        r = _require_loaded()
        if r:
            return r
        return view(*args, **kwargs)
    return wrapper


_ALIAS_SOURCE = {a["alias_id"]: a["source_id"] for a in WORKFLOW_ALIASES}


def _builtin_workflows(s):
    """Built-in workflows (loaded from Workflows/), in loader order. Excludes any
    definitions an extension registered later, e.g. per-project custom ones."""
    return [wf for wf in s.workflows.values() if wf.id in s.builtin_workflow_ids]


def _workflow_options(s):
    """Workflow choices enriched with the checklist they pull from, for the
    new-project picker: built-ins only, `common` ones first. For alias project
    types, surface the underlying workflow id so the UI doesn't claim a workflow
    file that doesn't exist."""
    options = []
    for wf in _builtin_workflows(s):
        cl = s.checklists.get(wf.checklist_id)
        options.append({
            "id": wf.id,
            "name": wf.name,
            "color": wf.color,
            "common": wf.common,
            "workflow_id": _ALIAS_SOURCE.get(wf.id, wf.id),
            "checklist_id": wf.checklist_id,
            "checklist_name": cl.name if cl else wf.checklist_id,
        })
    return sorted(options, key=lambda o: not o["common"])  # stable: keeps loader order


def _checklist_options(s):
    """Checklist choices for the new-project picker, so the operator can pick a
    checklist independently of the workflow's default. Built-ins only, `common`
    ones first, each group in the order the workflows using them are listed."""
    rank = {}
    for i, wf in enumerate(_builtin_workflows(s)):
        rank.setdefault(wf.checklist_id, i)
    checklists = [cl for cl in s.checklists.values() if cl.id in s.builtin_checklist_ids]
    checklists.sort(key=lambda cl: (not cl.common, rank.get(cl.id, len(rank)), cl.name.lower()))
    return [{"id": cl.id, "name": cl.name, "common": cl.common} for cl in checklists]


@web_bp.get("/project/heartbeat")
def heartbeat():
    """Cheap JSON endpoint polled by live.js to detect project changes.
    Returns the project's updated_at timestamp; the client reloads when it
    changes. Always responds (no redirect) so the poll loop is safe to run
    even on pages where no project is loaded."""
    s = service()
    if not s.is_loaded:
        return jsonify({"loaded": False, "updated_at": 0})
    return jsonify({"loaded": True, "updated_at": s.current.data.get("updated_at", 0)})


@web_bp.get("/project/presence")
def project_presence():
    """Live agent/oracle presence for the nav activity icons. Polled by live.js
    so new activity and the glow/fade appear without a full page reload. Reads
    in-memory presence only — no disk, cheap to hit often. {section: [worker]}."""
    s = service()
    if not s.is_loaded:
        return jsonify({"loaded": False, "sections": {}})
    return jsonify({"loaded": True, "sections": _live_agents(s.current, s.workflow_for(s.current))})


@web_bp.get("/")
def landing():
    s = service()
    if s.is_loaded:
        return redirect(url_for(_project_home()))
    return render_template(
        "landing.html",
        workflows=_workflow_options(s),
        checklists=_checklist_options(s),
        default_path=current_app.config.get("DEFAULT_PROJECTS_DIR", ""),
        recent_projects=s.recent_projects(),
    )


@web_bp.post("/create")
def create():
    s = service()
    return_to_projects = s.is_loaded
    name = request.form.get("name", "").strip()
    wf = request.form.get("workflow", "").strip()
    checklist = request.form.get("checklist", "").strip() or None
    scope_raw = request.form.get("scope", "")
    endpoints_raw = request.form.get("endpoints", "")
    base_path = request.form.get("path", "").strip() or None
    if not name or not wf:
        flash("name and workflow are required")
        return redirect(url_for(_projects_view() if return_to_projects else "web.landing"))
    scope = [s.strip() for s in scope_raw.splitlines() if s.strip()]
    endpoints = [{"name": s.strip()} for s in endpoints_raw.splitlines() if s.strip()]
    try:
        s.create(name=name, workflow_id=wf, scope=scope, initial_endpoints=endpoints, base_path=base_path, checklist_id=checklist)
    except ValueError as e:
        flash(str(e))
        return redirect(url_for(_projects_view() if return_to_projects else "web.landing"))
    except OSError as e:
        flash(f"could not create project folder: {e}")
        return redirect(url_for(_projects_view() if return_to_projects else "web.landing"))
    return redirect(url_for(_project_home()))


@web_bp.post("/open")
def open_project():
    s = service()
    if s.is_loaded:
        return redirect(url_for(_project_home()))
    path = request.form.get("path", "").strip()
    if not path:
        flash("path is required")
        return redirect(url_for("web.landing"))
    try:
        s.open(path)
    except ProjectNotFoundError as e:
        flash(str(e))
        return redirect(url_for("web.landing"))
    except (ValueError, OSError) as e:
        flash(str(e))
        return redirect(url_for("web.landing"))
    return redirect(url_for(_project_home()))


@web_bp.get("/project")
def project_root():
    if not service().is_loaded:
        return redirect(url_for("web.landing"))
    return redirect(url_for(_project_home()))


def _live_agents(project, wf) -> dict:
    """Who is active on which page, each with the name of the item it works on."""
    return agent_logs.name_tasks(presence.by_section(project.id), project, wf)


def _common_ctx():
    s = service()
    project = s.current
    wf = s.workflow_for(project)
    return {
        "project": project,
        "project_folder": s._display_path(project.folder),
        "workflow": wf,
        "low_risk_checks": s.low_risk_checks(project),
        "endpoint_testing_status": project.endpoint_testing_ready(),
        "focused_endpoints_workflow": project.focused_endpoints_workflow(),
        "workflow_finished": project.resolve_next_step(wf).kind == "done",
        "workflow_finished_at": project.workflow_finished_at(wf),
        "workflow_terminal": project.is_workflow_terminal(wf),
        "workflow_progress": project.workflow_progress(wf),
        "overall_progress": project.overall_progress(wf),
        "live_activity": _live_agents(project, wf),
    }


# Resource view handlers attach to web_bp on import. Imported last so web_bp and
# the shared helpers above already exist when each module binds to them.
from .views import notes, checklist, endpoints, deepdives, oracles, workflow, findings, agent_guide, agent_logs, api_docs, timezone  # noqa: E402
