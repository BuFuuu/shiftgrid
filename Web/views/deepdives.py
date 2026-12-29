from flask import render_template, request, redirect, url_for, flash, send_file

from Domain import ObservationsTooLongError
from Domain.command_log import target_commands
from Domain.project.deepdive import deepdive_summary, graph_layout

from ..routes import web_bp, service, require_loaded, _common_ctx, OPERATOR_AGENT


# Suggestions wait for a decision, so they lead; finished deepdives sink, newest first.
_STATUS_ORDER = {"suggested": 0, "active": 1, "complete": 2, "abandoned": 3, "dismissed": 4}


def _sorted(deepdives):
    return sorted(
        deepdives,
        key=lambda d: (_STATUS_ORDER.get(d.get("status"), 9),
                       -int(d.get("closed_at") or d.get("created_at") or 0)),
    )


def _card_data(dd):
    """What the page's dialogs need about one deepdive (filled in by deepdives.js)."""
    return {
        "id": dd["id"],
        "title": dd["title"],
        "plan": dd.get("plan", ""),
        "facts": [{"id": f["id"], "text": f["text"]} for f in dd.get("facts", []) if not f.get("replaced_by")],
        "intents": {
            i["id"]: {
                "title": i["title"],
                "status": i.get("status"),
                "by": (i.get("focused_by") or {}).get("alias"),
            }
            for i in dd.get("intents", [])
        },
    }


@web_bp.get("/project/deepdives")
@require_loaded
def deepdives():
    project = service().current
    items = []
    command_logs = {}
    for dd in _sorted(project.deepdives):
        items.append({"dd": dd, "summary": deepdive_summary(dd), "layout": graph_layout(dd), "data": _card_data(dd)})
        for fact in dd.get("facts", []):
            log = target_commands(fact.get("command_log"))
            if log:
                # A fact has one author, stored on the fact rather than per command.
                command_logs[f"dd/{dd['id']}/{fact['id']}"] = [
                    {**entry, "agent": fact.get("created_by")} for entry in log
                ]
    endpoint_names = {e["id"]: e.get("name", e["id"]) for e in project.endpoints}
    return render_template(
        "deepdives.html",
        section="deepdives",
        items=items,
        endpoint_names=endpoint_names,
        step_logs=command_logs,
        **_common_ctx(),
    )


def _back(deepdive_id=None):
    url = url_for("web.deepdives")
    return redirect(f"{url}#deepdive-{deepdive_id}" if deepdive_id else url)


def _act(deepdive_id, fn):
    s = service()
    project = s.current
    try:
        fn(project)
    except (ValueError, ObservationsTooLongError) as e:
        flash(str(e))
        return _back(deepdive_id)
    s.save(project)
    return _back(deepdive_id)


@web_bp.post("/project/deepdives")
@require_loaded
def add_deepdive():
    created = {}

    def create(project):
        created["dd"] = project.create_deepdive(
            request.form.get("title", ""),
            request.form.get("goal", ""),
            origin=request.form.get("origin", ""),
            endpoint_ids=request.form.getlist("endpoint_ids"),
            max_intents=request.form.get("max_intents") or None,
            agent=OPERATOR_AGENT,
        )

    response = _act(None, create)
    return _back(created["dd"]["id"]) if "dd" in created else response


@web_bp.post("/project/deepdive/<deepdive_id>/accept")
@require_loaded
def accept_deepdive(deepdive_id):
    return _act(deepdive_id, lambda p: p.accept_deepdive(deepdive_id, OPERATOR_AGENT))


@web_bp.post("/project/deepdive/<deepdive_id>/dismiss")
@require_loaded
def dismiss_deepdive(deepdive_id):
    return _act(deepdive_id, lambda p: p.dismiss_deepdive(deepdive_id, request.form.get("reason", ""), OPERATOR_AGENT))


@web_bp.post("/project/deepdive/<deepdive_id>/delete")
@require_loaded
def delete_deepdive(deepdive_id):
    s = service()
    project = s.current
    project.remove_deepdive(deepdive_id)
    s.save(project)
    return redirect(url_for("web.deepdives"))


@web_bp.post("/project/deepdive/<deepdive_id>/abandon")
@require_loaded
def abandon_deepdive(deepdive_id):
    return _act(deepdive_id, lambda p: p.abandon_deepdive(deepdive_id, request.form.get("reason", ""), OPERATOR_AGENT))


# ---- the operator works the graph directly, like an agent can over the API.
# These edits change the graph but are not a Reason: they don't need or release
# the Reason task and don't mark new facts as reasoned about (operator=True).

def _edit(deepdive_id, **changes):
    return _act(deepdive_id, lambda p: p.submit_reasoning(deepdive_id, OPERATOR_AGENT, operator=True, **changes))


@web_bp.post("/project/deepdive/<deepdive_id>/intents")
@require_loaded
def add_deepdive_intent(deepdive_id):
    return _edit(deepdive_id, new_intents=[{
        "title": request.form.get("title", ""),
        "from_facts": request.form.getlist("from_facts"),
        "endpoint_ids": request.form.getlist("endpoint_ids"),
    }])


@web_bp.post("/project/deepdive/<deepdive_id>/intent/<intent_id>/drop")
@require_loaded
def drop_deepdive_intent(deepdive_id, intent_id):
    return _edit(deepdive_id, drop_intent_ids=[intent_id])


@web_bp.post("/project/deepdive/<deepdive_id>/plan")
@require_loaded
def set_deepdive_plan(deepdive_id):
    return _edit(deepdive_id, plan=request.form.get("plan", ""))


@web_bp.post("/project/deepdive/<deepdive_id>/complete")
@require_loaded
def complete_deepdive(deepdive_id):
    return _edit(deepdive_id, complete={
        "proof_fact_ids": request.form.getlist("proof_fact_ids"),
        "outcome": request.form.get("outcome", ""),
    })


@web_bp.post("/project/deepdive/<deepdive_id>/intent/<intent_id>/fact")
@require_loaded
def record_deepdive_fact(deepdive_id, intent_id):
    return _act(deepdive_id, lambda p: p.record_fact(
        deepdive_id, intent_id, request.form.get("text", ""), OPERATOR_AGENT,
        endpoint_ids=request.form.getlist("endpoint_ids"),
        replaces=request.form.get("replaces") or None, operator=True,
    ))


@web_bp.get("/project/deepdive/<deepdive_id>/fact/<fact_id>/evidence/<evidence_id>")
@require_loaded
def download_deepdive_fact_evidence(deepdive_id, fact_id, evidence_id):
    project = service().current
    try:
        entry, abs_path = project.get_deepdive_fact_evidence(deepdive_id, fact_id, evidence_id)
    except ValueError as e:
        flash(str(e))
        return redirect(url_for("web.deepdives"))
    if not abs_path.is_file():
        flash("evidence file missing on disk")
        return redirect(url_for("web.deepdives"))
    return send_file(
        abs_path,
        mimetype=entry.get("mime_type", "application/octet-stream"),
        as_attachment=True,
        download_name=entry["name"],
    )


@web_bp.post("/project/deepdive/<deepdive_id>/intent/<intent_id>/release")
@require_loaded
def release_deepdive_intent(deepdive_id, intent_id):
    return _act(deepdive_id, lambda p: p.unfocus_intent(deepdive_id, intent_id, OPERATOR_AGENT))


@web_bp.post("/project/deepdive/<deepdive_id>/reason/release")
@require_loaded
def release_deepdive_reasoning(deepdive_id):
    return _act(deepdive_id, lambda p: p.release_reasoning(deepdive_id, OPERATOR_AGENT))


@web_bp.post("/project/deepdive/<deepdive_id>/max-intents")
@require_loaded
def set_deepdive_max_intents(deepdive_id):
    return _act(deepdive_id, lambda p: p.set_max_intents(deepdive_id, request.form.get("max_intents"), OPERATOR_AGENT))
