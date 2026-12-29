from flask import render_template, request, redirect, url_for, flash

from ..routes import web_bp, service, require_loaded, _common_ctx, OPERATOR_AGENT

# The operator acts as an oracle's asker and (when answering from the UI) as the
# oracle itself, the same way the operator can work a deepdive's graph directly.
OPERATOR_ORACLE_TAG = {**OPERATOR_AGENT, "model": "operator (web UI)"}

# Consultations newest first; within equal times, pending lead so they stand out.
_STATUS_ORDER = {"suggested": 0, "pending": 1, "answered": 2, "rejected": 3, "dismissed": 4}


def _sorted(consultations):
    return sorted(
        consultations,
        key=lambda c: (-int(c.get("asked_at") or 0), _STATUS_ORDER.get(c.get("status"), 9)),
    )


@web_bp.get("/project/oracles")
@require_loaded
def oracles():
    project = service().current
    oracle_list = sorted(project.oracles, key=lambda o: -int(o.get("registered_at") or 0))
    consultations = _sorted(project.consultations)
    counts = {s: sum(1 for c in consultations if c.get("status") == s)
              for s in ("suggested", "pending", "answered", "rejected", "dismissed")}
    # Every model each oracle has answered with so far (registered model first).
    oracle_models = {o["id"]: project.oracle_models_used(o["id"]) for o in oracle_list}
    return render_template(
        "oracles.html",
        section="oracles",
        oracles=oracle_list,
        consultations=consultations,
        counts=counts,
        oracle_models=oracle_models,
        **_common_ctx(),
    )


def _back(anchor=None):
    url = url_for("web.oracles")
    return redirect(f"{url}#{anchor}" if anchor else url)


def _act(fn, anchor=None):
    s = service()
    project = s.current
    try:
        fn(project)
    except ValueError as e:
        flash(str(e))
        return _back(anchor)
    s.save(project)
    return _back(anchor)


@web_bp.post("/project/oracles")
@require_loaded
def register_oracle():
    f = request.form

    def register(p):
        p.register_oracle(
            f.get("nickname", ""),
            f.get("model", ""),
            capabilities=f.get("capabilities", ""),
            context_window=f.get("context_window") or 0,
            token_speed=f.get("token_speed", "medium"),
            safeguard_level=f.get("safeguard_level", "moderate"),
            cost_per_token=f.get("cost_per_token") or 0,
            registered_by=OPERATOR_ORACLE_TAG,
        )
        service().oracle_registered(p)

    return _act(register)


@web_bp.post("/project/oracle/<oracle_id>/delete")
@require_loaded
def delete_oracle(oracle_id):
    return _act(lambda p: p.remove_oracle(oracle_id))


@web_bp.post("/project/oracle/<oracle_id>/consult")
@require_loaded
def consult_oracle(oracle_id):
    f = request.form
    return _act(lambda p: p.consult_oracle(
        oracle_id, f.get("prompt", ""), f.get("prompt_title", ""), asked_by=OPERATOR_ORACLE_TAG,
    ), anchor="consultations")


@web_bp.post("/project/consultation/<consultation_id>/answer")
@require_loaded
def answer_consultation(consultation_id):
    f = request.form
    return _act(lambda p: p.answer_consultation(
        consultation_id, f.get("answer", ""), f.get("answer_title", ""), f.get("answer_summary", ""),
        answered_by=OPERATOR_ORACLE_TAG,
    ), anchor=f"consultation-{consultation_id}")


@web_bp.post("/project/consultation/<consultation_id>/reject")
@require_loaded
def reject_consultation(consultation_id):
    return _act(lambda p: p.reject_consultation(consultation_id, request.form.get("reason", "")),
                anchor=f"consultation-{consultation_id}")


@web_bp.post("/project/consultation/<consultation_id>/delete")
@require_loaded
def delete_consultation(consultation_id):
    return _act(lambda p: p.remove_consultation(consultation_id), anchor="consultations")


@web_bp.post("/project/consultation/<consultation_id>/accept")
@require_loaded
def accept_consultation_suggestion(consultation_id):
    f = request.form
    return _act(lambda p: p.accept_consultation(
        consultation_id, oracle_id=f.get("oracle_id") or None, prompt=f.get("prompt"),
        prompt_title=f.get("prompt_title"), asked_by=OPERATOR_ORACLE_TAG),
                anchor=f"consultation-{consultation_id}")


@web_bp.post("/project/consultation/<consultation_id>/dismiss")
@require_loaded
def dismiss_consultation_suggestion(consultation_id):
    return _act(lambda p: p.dismiss_consultation(consultation_id, request.form.get("reason", "")),
                anchor=f"consultation-{consultation_id}")
