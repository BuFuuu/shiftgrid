"""Management extension: the scope / settings hub page.

Scope editing, project context/details, the effort options (what a test may
cost in tokens and time) and credentials — everything the core deliberately
omits. Registered as an extra blueprint via the factory; endpoints live under
the `scope_bp.` namespace.
"""
from flask import Blueprint, jsonify, render_template, request, redirect, url_for, flash

from Domain import ScopeLockedError
from Web.routes import service, _require_loaded, _common_ctx

scope_bp = Blueprint("scope_bp", __name__)


@scope_bp.get("/project/scope")
def scope():
    r = _require_loaded()
    if r:
        return r
    return render_template(
        "scope.html",
        section="scope",
        effort=service().effort(service().current),
        **_common_ctx(),
    )


@scope_bp.post("/project/scope")
def scope_save():
    r = _require_loaded()
    if r:
        return r
    s = service()
    project = s.current
    if "scope" in request.form:
        scope_items = [s.strip() for s in request.form.get("scope", "").splitlines() if s.strip()]
        try:
            project.set_scope(scope_items)
        except ScopeLockedError as e:
            flash(str(e))
    for field in ("context", "details"):
        if field in request.form:
            project.set_scope_field(field, request.form.get(field, ""))
    s.save(project)
    return redirect(url_for("scope_bp.scope"))


@scope_bp.post("/project/effort")
def set_effort():
    """Set one effort option: notes, deepdives, agents and coverage are on or off,
    leads is off, warnings or all."""
    r = _require_loaded()
    if r:
        return r
    s = service()
    project = s.current
    option = request.form.get("option", "")
    raw = request.form.get("on", "").strip().lower()
    try:
        s.set_effort(project, option, raw if option == "leads" else raw in ("1", "true", "on", "yes"))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    s.save(project)
    return jsonify({**s.effort(project), "updated_at": project.data["updated_at"]})


@scope_bp.post("/project/observations-required")
def set_observations_required():
    r = _require_loaded()
    if r:
        return r
    s = service()
    project = s.current
    raw = request.form.get("observations_required", "").strip().lower()
    project.set_observations_required(raw in ("1", "true", "on", "yes"))
    s.save(project)
    return redirect(url_for("scope_bp.scope"))


@scope_bp.post("/project/scope/lock")
def scope_lock():
    r = _require_loaded()
    if r:
        return r
    s = service()
    project = s.current
    project.lock_scope()
    s.save(project)
    return redirect(url_for("scope_bp.scope"))


@scope_bp.post("/project/credentials/add")
def add_credential():
    r = _require_loaded()
    if r:
        return r
    s = service()
    project = s.current
    project.add_credential(
        username=request.form.get("username", "").strip(),
        password=request.form.get("password", ""),
        observations=request.form.get("observations", "").strip(),
        source=request.form.get("source", "manual").strip() or "manual",
    )
    s.save(project)
    return redirect(url_for("scope_bp.scope"))


@scope_bp.post("/project/credentials/<cred_id>/delete")
def delete_credential(cred_id):
    r = _require_loaded()
    if r:
        return r
    s = service()
    project = s.current
    project.remove_credential(cred_id)
    s.save(project)
    return redirect(url_for("scope_bp.scope"))
