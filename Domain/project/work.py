from __future__ import annotations

import hashlib

from ._shared import *  # noqa: F401,F403
from .deepdive import needs_reasoning


# Asking for work (GET /work, GET /work/all). Read-only: lists the open items an
# agent could pick up next and how to claim each one. There is no claim call —
# an agent takes an item by focusing it, exactly as it would without this list.
# Focus stays an advisory signal, so items someone else holds are still listed
# (with `focused_by`) rather than hidden.
#
# Active deepdives are not tied to a phase: their Reason tasks and open intents
# are listed in both views.

_WORK_KIND_ORDER = {"step": 0, "global_check": 1, "endpoint": 2, "deepdive_reason": 3, "intent": 4}

# Which items the one resolver (resolve_next_step) is pointing at right now.
_RESOLVER_KIND = {"work_checklist": "global_check", "test_endpoints": "endpoint"}

_STEP_BLOCK_NOTES = {
    "future_phase": "Phase not started in the workflow yet.",
    "past_phase": "Phase is already done; the operator must reopen it before this step can be worked.",
}


class WorkMixin:
    def _work_phase_status(self, workflow: Workflow, phase_id: str | None) -> str | None:
        """Where a phase sits relative to the workflow's position:
        current | not_started | done | reopened (a done phase in modify mode)."""
        if phase_id is None:
            return None
        ids = [p["id"] for p in workflow.phases]
        if phase_id not in ids or self.current_phase not in ids:
            return None
        pi, ci = ids.index(phase_id), ids.index(self.current_phase)
        if pi > ci:
            return "not_started"
        if pi < ci:
            return "reopened" if self.is_phase_in_modify_mode(phase_id) else "done"
        return "current"

    @staticmethod
    def _first_phase_of_kind(workflow: Workflow, kind: str) -> dict | None:
        return next((p for p in workflow.phases if p.get("kind", "step") == kind), None)

    def _work_item(self, workflow, *, kind, item_id, title, phase, status, focused_by,
                   can_focus, note, focus, agent_id) -> dict:
        phase_id = phase["id"] if phase else None
        return {
            "kind": kind,
            "id": item_id,
            "title": title,
            "phase_id": phase_id,
            "phase_name": phase.get("name", phase_id) if phase else None,
            "phase_status": self._work_phase_status(workflow, phase_id),
            "status": status,
            "focused_by": focused_by or None,
            "mine": bool(focused_by and agent_id and focused_by.get("id") == agent_id),
            "can_focus": can_focus,
            "can_finish_now": True,
            "recommended": False,
            "note": note,
            "focus": focus,
            "deepdive_id": None,
            "for_role": "worker",
        }

    @staticmethod
    def _focused_note(focused_by: dict | None) -> str:
        if not focused_by:
            return ""
        who = focused_by.get("alias") or focused_by.get("id") or "someone"
        return f"Focused by {who}."

    def _open_step_items(self, workflow: Workflow, phase: dict, agent_id: str | None) -> list[dict]:
        pid = phase["id"]
        out = []
        for step in phase.get("steps", []):
            sid = self._workflow_step_id(step)
            if not sid:
                continue
            state = self.get_step_state(pid, sid)
            if state.get("disabled") or state.get("finished"):
                continue
            status = state.get("status", "pending")
            focused_by = state.get("focused_by") if status == "focused" else None
            access = self._step_access(workflow, pid, sid)
            can_focus = bool(access.get("allowed"))
            reason = access.get("reason", "")
            if reason in _STEP_BLOCK_NOTES:
                note = _STEP_BLOCK_NOTES[reason]
            elif reason:
                blockers = access.get("blockers", [])
                first = blockers[0]["title"] if blockers else "an earlier step"
                more = f" (+{len(blockers) - 1} more)" if len(blockers) > 1 else ""
                if reason == "previous_steps_need_observations":
                    note = f"Earlier step needs observations first: {first}{more}."
                else:
                    note = f"Finish the earlier step first: {first}{more}."
            else:
                note = ""
            if (
                can_focus
                and pid == "endpoint_testing"
                and sid == "review_each_endpoint_group"
                and self.all_endpoints_unassigned()
            ):
                can_focus = False
                note = "Assign at least one endpoint to a feature group first."
            finish_blockers = self.step_finish_blockers(pid, sid) if can_focus else []
            if can_focus and focused_by:
                note = self._focused_note(focused_by)
            elif finish_blockers:
                note = f"Can be focused, but only finished once: {finish_blockers[0]}."
            item = self._work_item(
                workflow, kind="step", item_id=sid,
                title=self._workflow_step_title(step, sid), phase=phase, status=status,
                focused_by=focused_by, can_focus=can_focus, note=note,
                focus={
                    "method": "PUT",
                    "path": f"/api/v1/workflow/phases/{pid}/steps/{sid}",
                    "example_body": {"status": "focused"},
                },
                agent_id=agent_id,
            )
            item["can_finish_now"] = not finish_blockers
            item["for_role"] = "any"   # steps are open to planners and workers
            out.append(item)
        return out

    @staticmethod
    def _out_of_phase_note(phase_status: str | None) -> str:
        if phase_status == "not_started":
            return "Phase not started in the workflow yet; you may still focus it."
        if phase_status == "done":
            return "Phase is already done in the workflow; you may still focus it."
        return ""

    def _open_global_check_items(self, workflow: Workflow, agent_id: str | None) -> list[dict]:
        phase = self._first_phase_of_kind(workflow, "checklist")
        phase_status = self._work_phase_status(workflow, phase["id"]) if phase else None
        out = []
        for item in self._unfinished_global_checks():
            r = (item.get("results") or {}).get("_global") or {}
            status = r.get("status", "pending")
            focused_by = r.get("focused_by") if status == "focused" else None
            note = self._focused_note(focused_by) or self._out_of_phase_note(phase_status)
            out.append(self._work_item(
                workflow, kind="global_check", item_id=item["id"], title=item.get("title", item["id"]),
                phase=phase, status=status, focused_by=focused_by, can_focus=True, note=note,
                focus={
                    "method": "PUT",
                    "path": f"/api/v1/check/{item['id']}/status",
                    "example_body": {"status": "focused"},
                },
                agent_id=agent_id,
            ))
        return out

    def _open_endpoint_items(self, workflow: Workflow, agent_id: str | None) -> list[dict]:
        phase = self._first_phase_of_kind(workflow, "endpoint")
        phase_status = self._work_phase_status(workflow, phase["id"]) if phase else None
        out = []
        for ep in self.endpoints:
            status = ep.get("status", "todo")
            if status not in ("todo", "focused"):
                continue
            focused_by = ep.get("focused_by") if status == "focused" else None
            can_focus = bool(ep.get("feature_group"))
            if not can_focus:
                note = (f"Needs a feature group first "
                        f"(PUT /api/v1/endpoint/{ep['id']}/feature-group).")
            else:
                note = self._focused_note(focused_by) or self._out_of_phase_note(phase_status)
            out.append(self._work_item(
                workflow, kind="endpoint", item_id=ep["id"], title=ep.get("name", ep["id"]),
                phase=phase, status=status, focused_by=focused_by, can_focus=can_focus, note=note,
                focus={
                    "method": "POST",
                    "path": f"/api/v1/endpoint/{ep['id']}/focus",
                    "example_body": None,
                },
                agent_id=agent_id,
            ))
        return out

    def live_activity(self) -> dict[str, list[dict]]:
        """Where an agent or oracle is working right now, grouped by the nav
        section it shows under. Each worker is {alias, model, what}. Driven by
        real claims: a 'focused' status (the claim that precedes work) and
        pending consultations. It clears when the claim is released or the work
        finishes. There are no activity timestamps, so an agent that focused
        something and then went silent without releasing it still shows until the
        claim is cleared."""
        def worker(fb, what):
            fb = fb or {}
            return {
                "alias": fb.get("alias") or fb.get("id") or "agent",
                "model": (fb.get("model") or "").strip(),
                "what": what,
            }

        out: dict[str, list[dict]] = {}

        wf_steps = [
            worker(st.get("focused_by"), "a workflow step")
            for st in (self.workflow_steps or {}).values()
            if (st or {}).get("status") == "focused" and st.get("focused_by")
        ]
        if wf_steps:
            out["workflow"] = wf_steps

        checks = [
            worker(((item.get("results") or {}).get("_global") or {}).get("focused_by"),
                   item.get("title") or "a check")
            for item in self.focused_global_checks()
        ]
        if checks:
            out["checklist"] = checks

        eps = [
            worker(ep.get("focused_by"), ep.get("name") or "an endpoint")
            for ep in self.focused_endpoints()
        ]
        if eps:
            out["endpoints"] = eps

        dds: list[dict] = []
        for dd in self.active_deepdives():
            if dd.get("reason_focused_by"):
                dds.append(worker(dd["reason_focused_by"], f"reasoning · {dd.get('title', '')}"))
            for intent in dd.get("intents", []):
                if intent.get("status") == "focused" and intent.get("focused_by"):
                    dds.append(worker(intent["focused_by"], intent.get("title") or dd.get("title", "")))
        if dds:
            out["deepdives"] = dds

        pend = [
            {
                "alias": (c.get("asked_by") or {}).get("alias") or "agent",
                "model": ((c.get("asked_by") or {}).get("model") or "").strip(),
                "what": f"awaiting {c.get('oracle_nickname', 'an oracle')}",
            }
            for c in self.consultations
            if c.get("status") == "pending"
        ]
        if pend:
            out["oracles"] = pend

        return out

    def _open_deepdive_items(self, workflow: Workflow, agent_id: str | None) -> list[dict]:
        """Reason tasks (exclusive: one agent per deepdive) and open intents."""
        out = []
        for dd in self.active_deepdives():
            holder = dd.get("reason_focused_by")
            mine = bool(holder and agent_id and holder.get("id") == agent_id)
            if needs_reasoning(dd) or mine:
                taken = bool(holder) and not mine
                item = self._work_item(
                    workflow, kind="deepdive_reason", item_id=dd["id"], title=f"Reason about: {dd['title']}",
                    phase=None, status="focused" if holder else "needs reasoning", focused_by=holder,
                    can_focus=not taken,
                    note=(f"Being reasoned about by {holder.get('alias') or holder.get('id')} "
                          "(one agent at a time).") if taken else "New facts since the last reasoning.",
                    focus={"method": "POST", "path": f"/api/v1/deepdive/{dd['id']}/reason/focus", "example_body": None},
                    agent_id=agent_id,
                )
                item["deepdive_id"] = dd["id"]
                item["for_role"] = "planner"
                out.append(item)
            for intent in dd.get("intents", []):
                if intent.get("status") not in ("open", "focused"):
                    continue
                focused_by = intent.get("focused_by") if intent.get("status") == "focused" else None
                item = self._work_item(
                    workflow, kind="intent", item_id=intent["id"], title=intent["title"], phase=None,
                    status=intent.get("status"), focused_by=focused_by, can_focus=True,
                    note=self._focused_note(focused_by) or f"Deepdive: {dd['title']}.",
                    focus={"method": "POST",
                           "path": f"/api/v1/deepdive/{dd['id']}/intent/{intent['id']}/focus",
                           "example_body": None},
                    agent_id=agent_id,
                )
                item["deepdive_id"] = dd["id"]
                out.append(item)
        return out

    def open_work(self, workflow: Workflow, all_phases: bool = False, agent_id: str | None = None,
                  role: str | None = None) -> list[dict]:
        """Open work an agent could focus next.

        Default (GET /work) follows the workflow: open steps of the current
        phase (and of any phase the operator reopened), open global checks while
        the current phase is the checklist phase, and open endpoints while it is
        the endpoint phase. Active deepdives (Reason tasks and open intents) are
        not tied to a phase and are in both views.

        all_phases=True (GET /work/all) lists open work from every phase. Items
        outside the current phase carry a `note`; steps of a phase that has not
        started cannot be focused (`can_focus=False`), while global checks and
        endpoints can be focused at any time.

        Order: what you already hold, then what the resolver points at, then
        other ready work in workflow order (checks and endpoints in a per-agent
        order, so parallel agents spread out), then items that can be taken
        but not finished yet
        (e.g. the step that wraps up the endpoint sweep), then items that
        would be refused.

        role ('planner' or 'worker', from X-Agent-Role) fits the list to the
        caller. Every item says who does it (`for_role`: planner, worker, or
        any for workflow steps). A worker gets worker items and steps. A
        planner gets its own items and steps first, then the worker items as
        the work to start workers for; on those, can_focus says whether a
        worker could take the item now. Without a role nothing changes."""
        current = workflow.phase(self.current_phase)
        current_kind = (current or {}).get("kind", "step")
        items: list[dict] = []
        for phase in workflow.phases:
            pid = phase["id"]
            if not self.phase_has_enabled_steps(workflow, pid):
                continue  # a fully disabled phase is skipped by the workflow
            if all_phases or pid == self.current_phase or self.is_phase_in_modify_mode(pid):
                items.extend(self._open_step_items(workflow, phase, agent_id))
        if all_phases or current_kind == "checklist":
            items.extend(self._open_global_check_items(workflow, agent_id))
        if all_phases or current_kind == "endpoint":
            items.extend(self._open_endpoint_items(workflow, agent_id))
        items.extend(self._open_deepdive_items(workflow, agent_id))

        # Recommendation comes from the one resolver, so /work never disagrees
        # with /workflow/now or the UI's next-action button.
        ns = self.resolve_next_step(workflow)
        for it in items:
            if ns.kind == "do_step":
                it["recommended"] = it["kind"] == "step" and it["id"] == ns.target and it["phase_id"] == ns.phase_id
            else:
                it["recommended"] = it["kind"] == _RESOLVER_KIND.get(ns.kind)

        if role == "worker":
            items = [it for it in items if it["for_role"] in ("worker", "any")]
        elif role == "planner":
            for it in items:
                if it["for_role"] != "worker":
                    continue
                held = it["focused_by"] and (it["focused_by"].get("alias") or it["focused_by"].get("id"))
                if held:
                    it["note"] = f"Worker work, focused by {held}."
                elif it["can_focus"]:
                    it["note"] = "Worker work: start a worker for it."
                else:
                    it["note"] = f"Worker work. {it['note']}".strip()

        ids = [p["id"] for p in workflow.phases]

        def spread(it):
            # Checks and endpoints can be worked in parallel. Give each agent its
            # own (stable) order among them, so agents asking at the same moment
            # don't all take the same first item. Steps keep workflow order.
            if it["kind"] == "step" or not agent_id:
                return ""
            return hashlib.sha1(f"{agent_id}:{it['kind']}:{it['deepdive_id']}:{it['id']}".encode()).hexdigest()

        def sort_key(it):
            pidx = ids.index(it["phase_id"]) if it["phase_id"] in ids else len(ids)
            if it["mine"] and it["can_finish_now"]:
                tier = -1           # finish what you already hold first
            elif not it["can_focus"]:
                tier = 3            # would be refused right now
            elif not it["can_finish_now"]:
                tier = 2            # can be taken, but not completed yet
            elif it["recommended"]:
                tier = 0            # what the workflow wants next
            else:
                tier = 1
            other_role = 1 if role and it["for_role"] not in (role, "any") else 0
            return (other_role, tier, pidx, _WORK_KIND_ORDER.get(it["kind"], 9), spread(it))

        # Ready work first, then by workflow order. Stable: source order kept.
        items.sort(key=sort_key)
        return items
