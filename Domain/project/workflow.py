from __future__ import annotations

import hashlib
from datetime import datetime, timezone

from ..command_log import is_platform_call
from ._shared import *  # noqa: F401,F403

# Command log (POST /workflow/.../finish): a short human 'why' per command, and a
# hard cap so a pasted payload can't bloat project.json.
COMMAND_LOG_TITLE_MAX_WORDS = 15
COMMAND_LOG_MAX_CHARS = 20000
# Optional script attached to a command (python/bash/... the agent wrote). The
# source is stored as a file; key lines point into it and the server copies the
# real code for each, so the log shows actual calls, not the model's paraphrase.
SCRIPT_MAX_BYTES = 256 * 1024
SCRIPT_MAX_KEY_LINES = 12
SCRIPT_VALUES_MAX_WORDS = 40
_KEY_LINE_MAX_SPAN = 8  # a call wrapped over several lines is copied whole, up to this


class WorkflowMixin:
    @property
    def workflow_steps(self) -> dict[str, dict]:
        return self.data.setdefault("workflow_steps", {})

    @property
    def workflow_phases(self) -> dict[str, dict]:
        return self.data.setdefault("workflow_phases", {})

    def next_workflow_step(self, workflow: Workflow) -> dict | None:
        phase = workflow.phase(self.current_phase)
        if phase is None:
            return None
        for step in phase.get("steps", []):
            step_id = step.get("id") or step.get("check")
            if not step_id:
                continue
            state = self.get_step_state(phase["id"], step_id)
            if state.get("disabled"):
                continue
            if state.get("finished"):
                continue
            return {
                "step_id": step_id,
                "phase_id": phase["id"],
                "check_id": None,
                "title": step.get("title") or step_id.replace("_", " ").title(),
                "scope": step.get("scope", "global"),
                "status": state.get("status", "pending"),
                "observations": state.get("observations", ""),
                "ts": state.get("ts"),
            }
        return None

    def resolve_next_step(self, workflow: Workflow) -> NextStep:
        """The one resolver, and the gate advance_phase consults. While the
        current phase has an active (non-disabled, non-finished) step it points
        at the work: the checklist or the endpoint sweep in those phase kinds,
        otherwise the step itself. Once the phase's steps are clear it mirrors the
        cross-phase advance gates (the global-checks must be finished before the
        endpoint-testing phase; every endpoint must be settled before a free
        phase) and otherwise points at advance — or done."""
        phase = workflow.phase(self.current_phase)
        if phase is None:
            return self._reopened_phase_next_step(workflow) or NextStep("done", self.current_phase, "Workflow complete")
        pid = phase["id"]
        kind = phase.get("kind", "step")

        def work_checklist(n):
            return NextStep("work_checklist", pid, f"Work the checklist - {n} check(s) left",
                            waiting_on="checklist", remaining=n)

        def test_endpoints(n):
            return NextStep("test_endpoints", pid, f"Test endpoints - {n} remaining",
                            waiting_on="endpoints", remaining=n)

        nxt = self.next_workflow_step(workflow)
        if nxt is not None:
            if kind == "checklist":
                pending = self._unfinished_global_checks()
                if pending:
                    return work_checklist(len(pending))
            elif kind == "endpoint":
                counts = self.endpoint_status_counts()
                blocking = counts["todo"] + counts["focused"]
                if blocking:
                    return test_endpoints(blocking)
            return NextStep("do_step", pid, f"{self._phase_run_tag(workflow, pid)}Finish step: {nxt['title']}", target=nxt["step_id"])

        nxt_phase = self._next_active_phase(workflow, pid)
        if nxt_phase is None:
            return self._reopened_phase_next_step(workflow) or NextStep("done", pid, "Workflow complete")
        if nxt_phase["id"] == "endpoint_testing" and self._has_active_checklist_phase(workflow):
            pending = self._unfinished_global_checks()
            if pending:
                return work_checklist(len(pending))
        if nxt_phase.get("free") and pid in ("endpoint_testing", "specific_checks"):
            counts = self.endpoint_status_counts()
            blocking = counts["todo"] + counts["focused"]
            if blocking:
                return test_endpoints(blocking)
        return NextStep("advance_phase", pid, f"Advance to {nxt_phase.get('name', nxt_phase['id'])}")

    def _reopened_phase_next_step(self, workflow: Workflow) -> "NextStep | None":
        """Top-to-bottom, the first phase the operator reopened in modify mode and
        the work left there: its first unfinished step, or — when every step is
        still finished — closing modify mode. Consulted only once the workflow has
        otherwise reached its end, so reopening a done phase pulls 'what's next'
        (and the finished banner) back onto it instead of reporting done. Multiple
        reopened phases resolve top-to-bottom."""
        for phase in workflow.phases:
            pid = phase["id"]
            if not self.is_phase_in_modify_mode(pid):
                continue
            unfinished = self._unfinished_steps_in_phase(workflow, pid)
            if unfinished:
                first = unfinished[0]
                return NextStep("do_step", pid,
                                f"Finish reopened step: {first['title']}", target=first["step_id"])
            # Steps are clear, but a checklist/endpoint phase still can't close
            # while its global-checks / endpoints are unsettled — point at that work
            # instead of offering to close (which the close gate would refuse).
            kind = (phase or {}).get("kind", "step")
            if kind == "checklist" and self._phase_kind_blockers(workflow, pid):
                n = len(self._unfinished_global_checks())
                return NextStep("work_checklist", pid, f"Work the checklist - {n} check(s) left",
                                waiting_on="checklist", remaining=n)
            if kind == "endpoint" and self._phase_kind_blockers(workflow, pid):
                counts = self.endpoint_status_counts()
                n = counts["todo"] + counts["focused"]
                return NextStep("test_endpoints", pid, f"Test endpoints - {n} remaining",
                                waiting_on="endpoints", remaining=n)
            return NextStep("close_modify", pid,
                            f"Close modify mode on {phase.get('name', pid)}", target=pid)
        return None

    def _endpoint_testing_step(
        self,
        kind: str,
        endpoint: dict | None = None,
        check_id: str | None = None,
        check_title: str | None = None,
    ) -> dict:
        return {
            "kind": kind,
            "endpoint_id": endpoint["id"] if endpoint else None,
            "endpoint_name": endpoint.get("name", "") if endpoint else None,
            "check_id": check_id,
            "check_title": check_title,
        }

    def current_endpoint_testing_step(self, endpoint_id: str | None = None) -> dict | None:
        """The action to take for one endpoint's testing cycle right now.
        If endpoint_id is given, walks that endpoint's state machine.
        If endpoint_id is None, suggests starting testing on the first candidate (or None)."""
        if self.current_phase != "endpoint_testing":
            return None
        if endpoint_id is None:
            candidates = self.endpoint_testing_candidates()
            if not candidates:
                return None
            return self._endpoint_testing_step("focus_endpoint")
        return self.focused_endpoint_step(endpoint_id)

    def focused_endpoint_step(self, endpoint_id: str) -> dict | None:
        """The next move within one focused endpoint's own cycle (adjust checks ->
        run each check -> mark tested), derived purely from that endpoint's state.
        Phase-independent: an endpoint stays workable after the endpoint-testing
        phase, so its loop holds regardless of current_phase. Returns None unless
        the endpoint exists and is currently focused."""
        endpoint = self.get_endpoint(endpoint_id)
        if endpoint is None or endpoint.get("status") != "focused":
            return None
        if not endpoint.get("checks_adjusted", False):
            return self._endpoint_testing_step("adjust_checks", endpoint)
        nxt_check = self.next_endpoint_check(endpoint)
        if nxt_check is not None:
            return self._endpoint_testing_step(
                "run_check", endpoint,
                check_id=nxt_check["check_id"],
                check_title=nxt_check["title"],
            )
        return self._endpoint_testing_step("mark_tested", endpoint)

    def next_endpoint_testing_step(self, endpoint_id: str | None = None) -> dict | None:
        """The endpoint-testing step that would come after current_endpoint_testing_step.
        Walks the state machine forward by one without mutating."""
        current = self.current_endpoint_testing_step(endpoint_id)
        if current is None:
            return None
        kind = current["kind"]
        if kind == "focus_endpoint":
            candidates = self.endpoint_testing_candidates()
            if not candidates:
                return None
            return self._endpoint_testing_step("adjust_checks", candidates[0])
        endpoint = self.get_endpoint(endpoint_id) if endpoint_id else None
        if endpoint is None:
            return None
        if kind == "adjust_checks":
            progress = self._endpoint_check_progress(endpoint)
            if not progress:
                return self._endpoint_testing_step("mark_tested", endpoint)
            first = progress[0]
            return self._endpoint_testing_step(
                "run_check", endpoint,
                check_id=first["check_id"],
                check_title=first["title"],
            )
        if kind == "run_check":
            progress = self._endpoint_check_progress(endpoint)
            passed = False
            for link in progress:
                if not passed:
                    if link["check_id"] == current["check_id"]:
                        passed = True
                    continue
                if link.get("status", "pending") == "pending":
                    return self._endpoint_testing_step(
                        "run_check", endpoint,
                        check_id=link["check_id"],
                        check_title=link["title"],
                    )
            return self._endpoint_testing_step("mark_tested", endpoint)
        if kind == "mark_tested":
            return None
        return None

    @staticmethod
    def _workflow_step_id(step: dict) -> str | None:
        return step.get("id") or step.get("check")

    @staticmethod
    def _workflow_step_title(step: dict, step_id: str) -> str:
        return step.get("title") or step_id.replace("_", " ").title()

    def unfinished_steps_in_current_phase(self, workflow: Workflow) -> list[dict]:
        phase = workflow.phase(self.current_phase)
        if phase is None:
            return []
        unfinished = []
        for step in phase.get("steps", []):
            step_id = self._workflow_step_id(step)
            if not step_id:
                continue
            state = self.get_step_state(phase["id"], step_id)
            if state.get("disabled"):
                continue
            if state.get("finished"):
                continue
            unfinished.append({
                "step_id": step_id,
                "title": self._workflow_step_title(step, step_id),
                "status": state.get("status", "pending"),
            })
        return unfinished

    def is_phase_in_modify_mode(self, phase_id: str) -> bool:
        entry = self.workflow_phases.get(phase_id) or {}
        return bool(entry.get("modify_mode"))

    def _phase_index(self, workflow: Workflow, phase_id: str) -> int:
        ids = [p["id"] for p in workflow.phases]
        if phase_id not in ids:
            raise ValueError(f"unknown workflow phase {phase_id}")
        return ids.index(phase_id)

    def set_phase_modify_mode(self, workflow: Workflow, phase_id: str, enabled: bool) -> dict:
        """Open or close modify mode for a done phase. Modify mode lifts the
        past_phase access lock so step status, observations, and finish can be
        re-edited. Allowed on phases strictly before the current phase, and on the
        current phase too once the workflow is terminal (its final phase is
        complete) — there the phase reads as 'done', so it must be re-openable like
        any other. Forbidden on a current phase that is still in progress (it is
        already editable) and on future phases (they must be reached normally)."""
        idx = self._phase_index(workflow, phase_id)
        current_idx = self._phase_index(workflow, self.current_phase)
        if idx > current_idx:
            raise WorkflowOrderError(
                f"cannot toggle modify mode on phase {phase_id}: it is a future "
                f"phase (current is {self.current_phase})"
            )
        if idx == current_idx and not self.is_workflow_terminal(workflow):
            raise WorkflowOrderError(
                f"cannot toggle modify mode on the current phase {phase_id} while "
                f"the workflow is still in progress; it is already editable"
            )
        entry = self.workflow_phases.setdefault(phase_id, {})
        entry["modify_mode"] = bool(enabled)
        entry["ts"] = _now()
        return dict(entry)

    def phase_has_enabled_steps(self, workflow: Workflow, phase_id: str) -> bool:
        """A phase counts as 'active' only while it still has at least one step
        the human operator has not disabled. A phase with no steps at all — or
        one whose every step has been disabled — is treated as disabled: the
        workflow skips straight over it instead of stopping there. 'You can only
        do stuff in a phase that has (enabled) steps.'"""
        phase = workflow.phase(phase_id)
        if phase is None:
            return False
        for step in phase.get("steps", []):
            step_id = self._workflow_step_id(step)
            if step_id and not self.is_step_disabled(phase_id, step_id):
                return True
        return False

    def _next_active_phase(self, workflow: Workflow, phase_id: str, skip_optional: bool = False):
        """Like Workflow.next_phase, but also skips any phase that has no enabled
        steps (see phase_has_enabled_steps). A fully-disabled phase is considered
        disabled as well, so advancing passes over it straight to the next phase
        that actually has something to do — or to the end of the workflow."""
        nxt = workflow.next_phase(phase_id, skip_optional=skip_optional)
        while nxt is not None and not self.phase_has_enabled_steps(workflow, nxt["id"]):
            nxt = workflow.next_phase(nxt["id"], skip_optional=skip_optional)
        return nxt

    def _has_active_checklist_phase(self, workflow: Workflow) -> bool:
        """True when a `kind == "checklist"` phase still has an enabled step.
        The 'finish the global-checks before endpoint testing' gate only applies
        while that phase is live; if the operator disabled its step the phase is
        skipped and the gate must not block the way forward."""
        for p in workflow.phases:
            if p.get("kind") == "checklist" and self.phase_has_enabled_steps(workflow, p["id"]):
                return True
        return False

    def _unfinished_steps_in_phase(self, workflow: Workflow, phase_id: str) -> list[dict]:
        phase = workflow.phase(phase_id)
        if phase is None:
            return []
        unfinished = []
        for step in phase.get("steps", []):
            step_id = self._workflow_step_id(step)
            if not step_id:
                continue
            state = self.get_step_state(phase_id, step_id)
            if state.get("disabled"):
                continue
            if state.get("finished"):
                continue
            unfinished.append({
                "step_id": step_id,
                "title": self._workflow_step_title(step, step_id),
                "status": state.get("status", "pending"),
            })
        return unfinished

    def advance_phase(self, workflow: Workflow, skip_optional: bool = False, phase_id: str | None = None) -> str | None:
        self.run_notice = None
        # A phase_id that names a different phase, or the current phase while it
        # is re-opened, means "close that phase's modify mode" — never advance.
        if phase_id is not None and (phase_id != self.current_phase or self.is_phase_in_modify_mode(phase_id)):
            return self._close_modify_mode_via_advance(workflow, phase_id)
        # Single gate: the same resolver that drives the UI/agent hint decides
        # whether the phase is clear to advance, so the hint and the gate can
        # never disagree.
        ns = self.resolve_next_step(workflow)
        if ns.kind not in ("advance_phase", "done"):
            raise PhaseIncompleteError(
                f"cannot advance: {ns.label}",
                unfinished=self.unfinished_steps_in_current_phase(workflow),
            )
        # Phase runs: when the phase is configured to run again, reset its steps
        # and loop back to the first one instead of advancing (run_notice set).
        if self._loop_phase_if_more_runs(workflow):
            return self.current_phase
        # The phase's final run just completed (it didn't loop). Count it so a
        # multi-run phase's run meter reads target/target instead of lagging one
        # behind — single-run phases don't track a run count.
        self._count_phase_final_run(workflow, self.current_phase)
        nxt = self._next_active_phase(workflow, self.current_phase, skip_optional=skip_optional)
        if nxt is None:
            return None
        self.data["current_phase"] = nxt["id"]
        entry = self.workflow_phases.setdefault(nxt["id"], {})
        entry.setdefault("advanced_at", _now())
        return nxt["id"]

    def phase_runs(self, workflow: Workflow, phase_id: str) -> "int | str":
        """Effective run count for a phase (total times it runs): the operator's
        per-run override in workflow_phases[phase_id]['runs'] if set, else the
        workflow file's phase['runs'] default (always once in a fast workflow). Normalized to a positive int or
        'indefinite'; 1 means run once (no looping)."""
        override = (self.workflow_phases.get(phase_id) or {}).get("runs")
        if override is not None:
            return _normalize_runs(override)
        if not self.full_coverage:
            return 1
        src = workflow.phase(phase_id) or {}
        return _normalize_runs(src.get("runs"))

    def phase_runs_completed(self, phase_id: str) -> int:
        return int((self.workflow_phases.get(phase_id) or {}).get("runs_completed", 0) or 0)

    def _phase_run_tag(self, workflow: Workflow, phase_id: str) -> str:
        """Short '(run N/M) ' marker for a multi-run phase, '' for a single-run
        one. Prefixed to the next-step hint so a phase that reset its steps for
        another run reads as a rerun, not an unexplained pile of pending steps."""
        target = self.phase_runs(workflow, phase_id)
        if target == 1:
            return ""
        m = "∞" if target == "indefinite" else target
        return f"(run {self.phase_runs_completed(phase_id) + 1}/{m}) "

    def set_phase_runs(self, workflow: Workflow, phase_id: str, value) -> dict:
        """Operator per-run override for how many times a phase runs. Stored in
        project.json (workflow_phases map); never touches the workflow file."""
        if workflow.phase(phase_id) is None:
            raise ValueError(f"unknown workflow phase {phase_id}")
        entry = self.workflow_phases.setdefault(phase_id, {})
        entry["runs"] = _normalize_runs(value)
        entry["ts"] = _now()
        return dict(entry)

    def _loop_phase_if_more_runs(self, workflow: Workflow) -> bool:
        """When the current (clear-to-advance) phase still has runs left, reset its
        steps to pending — keeping observations — bump its run counter, set
        run_notice, and return True to signal 'looped, do not advance'. Returns
        False when the phase should advance normally."""
        pid = self.current_phase
        target = self.phase_runs(workflow, pid)
        completed = self.phase_runs_completed(pid)
        if not _runs_should_loop(target, completed):
            return False
        self._reset_phase_steps_for_rerun(workflow, pid)
        entry = self.workflow_phases.setdefault(pid, {})
        entry["runs_completed"] = completed + 1
        entry["ts"] = _now()
        phase = workflow.phase(pid) or {}
        self.run_notice = _runs_message(
            "phase", f"Phase '{phase.get('name', pid)}'", completed + 2, target
        )
        return True

    def _count_phase_final_run(self, workflow: Workflow, phase_id: str) -> None:
        """Record the completion of a phase's last run as it advances (it looped
        for every run before this one, so its counter is one short). Skips
        single-run phases, which don't carry a run meter."""
        if self.phase_runs(workflow, phase_id) == 1:
            return
        entry = self.workflow_phases.setdefault(phase_id, {})
        entry["runs_completed"] = self.phase_runs_completed(phase_id) + 1
        entry["ts"] = _now()

    def _reset_phase_steps_for_rerun(self, workflow: Workflow, phase_id: str) -> None:
        """Send every (non-disabled) step in a phase back to pending for another
        run: clear finished + focus/attribution, keep observations, description,
        examples and evidence so the next run builds on prior knowledge."""
        phase = workflow.phase(phase_id)
        if phase is None:
            return
        for step in phase.get("steps", []):
            step_id = self._workflow_step_id(step)
            if not step_id:
                continue
            state = self.workflow_steps.get(self._step_key(phase_id, step_id))
            if state is None or state.get("disabled"):
                continue
            state["status"] = "pending"
            state["finished"] = False
            state.pop("focused_by", None)
            state.pop("done_by", None)
            state["ts"] = _now()

    def _phase_kind_blockers(self, workflow: Workflow, phase_id: str) -> list[str]:
        """Cross-cutting completion gates for a phase beyond its own steps: a
        checklist-kind phase isn't done while global-scope checks are still
        unfinished; an endpoint-kind phase isn't done while endpoints are still
        todo or focused. These are the same conditions resolve_next_step uses to
        gate a normal advance — shared so closing a re-opened phase can't slip
        past them. Empty list means the phase kind is satisfied."""
        kind = (workflow.phase(phase_id) or {}).get("kind", "step")
        if kind == "checklist":
            pending = self._unfinished_global_checks()
            if pending:
                return [
                    f"{len(pending)} global-scope checklist check(s) still unfinished; "
                    "finish them on the checklist first"
                ]
        elif kind == "endpoint":
            counts = self.endpoint_status_counts()
            blocking = counts["todo"] + counts["focused"]
            if blocking:
                return [
                    f"{counts['todo']} endpoint(s) still todo and {counts['focused']} still focused; "
                    "mark each one tested or out-of-scope first"
                ]
        return []

    def is_phase_complete(self, workflow: Workflow, phase_id: str) -> bool:
        """True when a phase has no unfinished (enabled) steps and its kind-gate
        (global-checks for a checklist phase, endpoint states for an endpoint phase)
        is satisfied — i.e. it is genuinely done on its own, independent of whether
        any other phase is reopened in modify mode."""
        if self._unfinished_steps_in_phase(workflow, phase_id):
            return False
        return not self._phase_kind_blockers(workflow, phase_id)

    def is_workflow_terminal(self, workflow: Workflow) -> bool:
        """True once the workflow has reached its end: the current phase is
        complete and there is no further active phase. Unlike resolve_next_step —
        which points back at a reopened (modify-mode) phase and so stops reporting
        'done' — this stays True while a done phase is reopened, so the UI can keep
        the final phase marked done instead of flipping it back to 'active'."""
        phase = workflow.phase(self.current_phase)
        if phase is None:
            return True
        if not self.is_phase_complete(workflow, self.current_phase):
            return False
        return self._next_active_phase(workflow, self.current_phase) is None

    def workflow_finished_at(self, workflow: Workflow) -> int | None:
        """When the workflow most recently became finished, as a UTC epoch int,
        or None if it is not finished. Derived rather than stored: the finished
        state is itself derived (resolve_next_step == done) and can toggle as
        phases are reopened and reclosed, so the finish time is the timestamp of
        the last completing action — the most recent ts across the workflow's
        step and phase records. This naturally moves when a done phase is reopened
        and reclosed, and disappears when the workflow is no longer finished."""
        if self.resolve_next_step(workflow).kind != "done":
            return None
        stamps = [
            s["ts"]
            for s in list(self.workflow_steps.values()) + list(self.workflow_phases.values())
            if isinstance(s, dict) and s.get("ts")
        ]
        return max(stamps) if stamps else None

    def _workflow_step_counts(self, workflow: Workflow) -> tuple[int, int]:
        """(finished, total) across every live (non-disabled) workflow step in
        all phases. Disabled steps are excluded — they can never be finished."""
        total = 0
        done = 0
        for phase in workflow.phases:
            for step in phase.get("steps", []):
                step_id = self._workflow_step_id(step)
                if not step_id:
                    continue
                state = self.get_step_state(phase["id"], step_id, workflow=workflow)
                if state.get("disabled"):
                    continue
                total += 1
                if state.get("finished"):
                    done += 1
        return done, total

    def workflow_progress(self, workflow: Workflow) -> int:
        """Percentage (0-100) of workflow steps finished across all phases.
        Disabled steps are excluded — they can never be finished — so a workflow
        with every live step done reads 100%. 0 when there are no live steps."""
        done, total = self._workflow_step_counts(workflow)
        return round(done / total * 100) if total else 0

    def overall_progress(self, workflow: Workflow) -> int:
        """Percentage (0-100) across every unit of work the project tracks:
        workflow steps, global-scope checklist checks, and per-endpoint checks.
        This is the figure shown in the browser-tab title, so it reflects the
        whole engagement rather than the workflow alone.

        The per-endpoint contribution is an estimate. The endpoint count isn't
        known up front, so an empty (or barely-populated) endpoints list would
        otherwise let the project read near-100% before any endpoint testing has
        begun. Until the real count overtakes it, the denominator reserves
        ESTIMATED_ENDPOINTS endpoints' worth of per-endpoint checks; once more
        endpoints exist than the estimate the real count is used, so completed
        work can never overshoot the total."""
        wf_done, wf_total = self._workflow_step_counts(workflow)
        global_done, global_total = self.global_check_counts()
        per_endpoint_checks = sum(1 for c in self.active_checklist if c.get("scope") == "per_endpoint")
        estimated_endpoints = max(ESTIMATED_ENDPOINTS, len(self.endpoints))
        ep_total = per_endpoint_checks * estimated_endpoints
        ep_done = self.completed_endpoint_check_count()
        done = wf_done + global_done + ep_done
        total = wf_total + global_total + ep_total
        return round(done / total * 100) if total else 0

    def _close_modify_mode_via_advance(self, workflow: Workflow, phase_id: str) -> str | None:
        """Close modify mode for a past phase after the operator/agent has
        re-finished every (non-disabled) step. Does NOT touch current_phase —
        the workflow continues from wherever it was."""
        self._phase_index(workflow, phase_id)
        if not self.is_phase_in_modify_mode(phase_id):
            raise WorkflowOrderError(
                f"phase {phase_id} is not in modify mode; nothing to close"
            )
        unfinished = self._unfinished_steps_in_phase(workflow, phase_id)
        if unfinished:
            titles = ", ".join(u["title"] for u in unfinished)
            raise PhaseIncompleteError(
                f"cannot close modify mode on {phase_id}: {len(unfinished)} step(s) "
                f"still pending or unfinished ({titles})",
                unfinished=unfinished,
            )
        blockers = self._phase_kind_blockers(workflow, phase_id)
        if blockers:
            raise PhaseIncompleteError(
                f"cannot close modify mode on {phase_id}: {'; '.join(blockers)}"
            )
        entry = self.workflow_phases.setdefault(phase_id, {})
        entry["modify_mode"] = False
        entry["ts"] = _now()
        return self.current_phase

    @staticmethod
    def _step_key(phase_id: str, step_id: str) -> str:
        return f"{phase_id}/{step_id}"

    def is_step_disabled(self, phase_id: str, step_id: str) -> bool:
        key = self._step_key(phase_id, step_id)
        s = self.workflow_steps.get(key) or {}
        # back-compat: an earlier draft of this feature used "muted"
        return bool(s.get("disabled") or s.get("muted") or s.get("left_out"))

    def set_step_disabled(self, phase_id: str, step_id: str, disabled: bool) -> dict:
        key = self._step_key(phase_id, step_id)
        state = self.workflow_steps.setdefault(
            key, {"status": "pending", "observations": "", "ts": None}
        )
        state["disabled"] = bool(disabled)
        state.pop("muted", None)
        state.pop("left_out", None)
        state["ts"] = _now()
        return dict(state)

    def step_finish_blockers(self, phase_id: str, step_id: str) -> list[str]:
        """Step-specific blockers beyond the generic status+observations gate.
        Returns human-readable strings describing why this step can't be finished
        right now; empty list means the step is fine to finish.

        Currently only the two endpoint-testing steps that wrap up the endpoint
        sweep — they require every endpoint to land on tested or out-of-scope
        so the operator can't close the phase with todo / focused endpoints
        lying around."""
        if phase_id == "endpoint_testing" and step_id in ("test_endpoints", "review_notes_reopen_endpoints"):
            counts = self.endpoint_status_counts()
            blocking = counts["todo"] + counts["focused"]
            if blocking:
                return [
                    f"{counts['todo']} endpoint(s) still todo and {counts['focused']} still focused; "
                    "mark each one tested or out-of-scope before finishing this step"
                ]
        return self.deepdive_step_blockers(phase_id, step_id)

    def validate_command_log(
        self, entries: list[dict], phase_id: str | None = None, step_id: str | None = None,
    ) -> list[dict]:
        """Validate + normalise an agent-supplied command log (sent with
        POST /workflow/.../finish). Writes nothing: raises ValueError on the first
        bad entry so nothing is stored half-way. Returns entries sorted by
        timestamp, each `{ts, title, command[, script]}` with `ts` as UTC
        ISO-8601 with milliseconds. A script may reference a file uploaded to
        this step (POST .../scripts) by sha256 instead of carrying its source.
        Calls to shiftGRID itself are left out: the log is what ran against targets."""
        out = []
        for i, e in enumerate(entries or []):
            where = f"command_log[{i}]"
            title = " ".join(str(e.get("title") or "").split())
            command = str(e.get("command") or "").strip()
            raw_ts = str(e.get("ts") or "").strip()
            if not command:
                raise ValueError(f"{where}.command is empty — give the exact command line you executed")
            if is_platform_call(command):
                continue
            if len(command) > COMMAND_LOG_MAX_CHARS:
                raise ValueError(
                    f"{where}.command is {len(command)} chars (max {COMMAND_LOG_MAX_CHARS}) — "
                    "put bulky payloads in a file and log the command that uses it"
                )
            if not title:
                raise ValueError(f"{where}.title is empty — say in a few plain words WHY you ran it")
            words = len(title.split())
            if words > COMMAND_LOG_TITLE_MAX_WORDS:
                raise ValueError(
                    f"{where}.title has {words} words (max {COMMAND_LOG_TITLE_MAX_WORDS}) — "
                    "keep it a short why, e.g. 'Check which TLS versions the server accepts'"
                )
            try:
                dt = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
            except ValueError:
                raise ValueError(
                    f"{where}.ts {raw_ts!r} is not ISO-8601 — record it when you run the command, "
                    "e.g. `date -u +%Y-%m-%dT%H:%M:%S.%3NZ` -> 2026-11-11T14:03:22.481Z"
                ) from None
            if dt.tzinfo is None:
                raise ValueError(
                    f"{where}.ts {raw_ts!r} has no timezone — use UTC with a trailing Z, "
                    "e.g. 2026-11-11T14:03:22.481Z"
                )
            ts = dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
            item = {"ts": ts, "title": title, "command": command}
            if e.get("script"):
                item["script"] = self._validate_script(e["script"], f"{where}.script", phase_id, step_id)
            out.append(item)
        out.sort(key=lambda x: x["ts"])
        return out

    def _validate_script(self, script: dict, where: str, phase_id: str | None, step_id: str | None) -> dict:
        """Validate a command's attached script, given either by `sha256` of a
        file uploaded to this step (cheap: no source in the request) or inline
        as `source`. Key lines must exist in the source; the code for each is
        copied from the source by the server."""
        name = str(script.get("name") or "").strip()
        sha = str(script.get("sha256") or "").strip().lower()
        if sha and script.get("source"):
            raise ValueError(f"{where}: send either sha256 (an uploaded script) or source, not both")
        if sha:
            uploaded, source = self._uploaded_script(phase_id, step_id, sha, where)
            name = name or uploaded["name"]
        else:
            source = str(script.get("source") or "")
        if not name:
            raise ValueError(f"{where}.name is empty — give the script's file name, e.g. sni_probe.py")
        if not source.strip():
            raise ValueError(
                f"{where} has no source — upload the file (POST /api/v1/workflow/phases/{phase_id}/steps/"
                f"{step_id}/scripts, curl -F file=@probe.py) and send its sha256, or paste it as source"
            )
        size = len(source.encode("utf-8"))
        if size > SCRIPT_MAX_BYTES:
            raise ValueError(f"{where}.source is {size} bytes (max {SCRIPT_MAX_BYTES})")
        lines = source.splitlines()
        key_lines = script.get("key_lines") or []
        if not key_lines:
            raise ValueError(
                f"{where}.key_lines is empty — mark the 2-5 lines that matter (network calls, payloads, "
                'writes), e.g. [{"line": 14, "why": "TLS handshake with chosen SNI"}]'
            )
        if len(key_lines) > SCRIPT_MAX_KEY_LINES:
            raise ValueError(
                f"{where}.key_lines has {len(key_lines)} entries (max {SCRIPT_MAX_KEY_LINES}) — keep only the important ones"
            )
        out_lines = []
        for j, kl in enumerate(key_lines):
            kw = f"{where}.key_lines[{j}]"
            n = kl.get("line")
            if not isinstance(n, int) or not 1 <= n <= len(lines):
                raise ValueError(
                    f"{kw}.line {n!r} is not a line of the script (1..{len(lines)}) — get line numbers with `grep -n '<call>' <file>`"
                )
            if not lines[n - 1].strip():
                raise ValueError(f"{kw}.line {n} is blank in the script — point at the line with the call")
            why = " ".join(str(kl.get("why") or "").split())
            if not why:
                raise ValueError(f"{kw}.why is empty — say in a few words what this line does")
            if len(why.split()) > COMMAND_LOG_TITLE_MAX_WORDS:
                raise ValueError(f"{kw}.why has {len(why.split())} words (max {COMMAND_LOG_TITLE_MAX_WORDS})")
            values = " ".join(str(kl.get("values") or "").split())
            if len(values.split()) > SCRIPT_VALUES_MAX_WORDS:
                raise ValueError(
                    f"{kw}.values has {len(values.split())} words (max {SCRIPT_VALUES_MAX_WORDS}) — summarise the runtime values"
                )
            end = WorkflowMixin._statement_end(lines, n)
            item = {"line": n, "end_line": end, "code": "\n".join(lines[n - 1:end]), "why": why}
            if values:
                item["values"] = values
            out_lines.append(item)
        out_lines.sort(key=lambda k: k["line"])
        return {"name": name, "source": source, "line_count": len(lines), "key_lines": out_lines}

    @staticmethod
    def _statement_end(lines: list[str], start: int) -> int:
        """Last line (1-based) of the statement starting at `start`: follows open
        brackets and trailing backslashes so a wrapped call is copied whole."""
        depth, i = 0, start - 1
        limit = min(len(lines), start - 1 + _KEY_LINE_MAX_SPAN)
        while i < limit:
            code = re.sub(r"(\"[^\"]*\"|'[^']*'|#.*$)", "", lines[i])
            depth += sum(code.count(c) for c in "([{") - sum(code.count(c) for c in ")]}")
            if depth <= 0 and not lines[i].rstrip().endswith("\\"):
                break
            i += 1
        return min(i, limit - 1) + 1

    def _write_script(self, phase_id: str, step_id: str, name: str, data: bytes) -> dict:
        """Write script bytes under the step's evidence folder, deduped by
        content hash. Returns `{name, path, sha256, line_count}`."""
        sha = hashlib.sha256(data).hexdigest()
        rel_dir = Path(WORKFLOW_DIR) / self._step_key(phase_id, step_id).replace("/", "__") / "scripts"
        rel_path = rel_dir / f"{sha[:12]}_{_safe_name(name)}"
        (self.folder / rel_dir).mkdir(parents=True, exist_ok=True)
        if not (self.folder / rel_path).exists():
            (self.folder / rel_path).write_bytes(data)
        line_count = len(data.decode("utf-8").splitlines())
        return {"name": name, "path": rel_path.as_posix(), "sha256": sha, "line_count": line_count}

    def _store_script(self, phase_id: str, step_id: str, script: dict) -> dict:
        """Persist a validated script's source and return the log's reference to it."""
        ref = self._write_script(phase_id, step_id, script["name"], script["source"].encode("utf-8"))
        return {**{k: v for k, v in script.items() if k != "source"}, **ref}

    def upload_step_script(self, phase_id: str, step_id: str, name: str, data: bytes) -> dict:
        """Store a script file the agent uploads (POST .../scripts) so a later
        command_log entry can reference it by sha256 instead of repeating its
        source. Same guards as raw captures: step enabled and claimed."""
        if self.is_step_disabled(phase_id, step_id):
            raise StepDisabledError(
                f"step {step_id} is disabled in this project by the human operator — "
                "do not work on it. Move on to the next step in the workflow."
            )
        if self.get_step_state(phase_id, step_id).get("status") not in ("focused", "done", "skipped"):
            raise self._step_focus_required(phase_id, step_id, "upload scripts to it")
        if not data.strip():
            raise ValueError("uploaded script is empty — send the file bytes as the `file` part")
        if len(data) > SCRIPT_MAX_BYTES:
            raise ValueError(f"script is {len(data)} bytes (max {SCRIPT_MAX_BYTES})")
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError("script is not UTF-8 text — upload the source file, not a binary") from None
        ref = self._write_script(phase_id, step_id, name, data)
        state = self.workflow_steps.setdefault(
            self._step_key(phase_id, step_id), {"status": "pending", "observations": "", "ts": None}
        )
        state.setdefault("scripts", {})[ref["sha256"]] = ref
        return ref

    def _uploaded_script(self, phase_id: str | None, step_id: str | None, sha: str, where: str) -> tuple[dict, str]:
        """Resolve a script uploaded to this step by its sha256 (or a unique
        prefix of at least 8 hex chars). Returns (reference, source)."""
        state = (self.workflow_steps.get(self._step_key(phase_id, step_id)) if phase_id else None) or {}
        scripts = state.get("scripts") or {}
        if len(sha) < 8:
            raise ValueError(f"{where}.sha256 {sha!r} is too short — send at least the first 12 chars of the upload's sha256")
        hits = [ref for full, ref in scripts.items() if full.startswith(sha)]
        if len(hits) != 1:
            why = "matches several uploaded scripts — send more of the hash" if hits else "is not a script uploaded to this step"
            raise ValueError(
                f"{where}.sha256 {sha!r} {why}. Upload it first: POST /api/v1/workflow/phases/"
                f"{phase_id}/steps/{step_id}/scripts (curl -F file=@probe.py) and use the sha256 it returns"
            )
        ref = hits[0]
        return ref, (self.folder / ref["path"]).read_text(encoding="utf-8")

    def get_step_script(self, phase_id: str, step_id: str, sha256: str) -> tuple[dict, Path]:
        """Look up a script referenced by this step's command log."""
        state = self.workflow_steps.get(self._step_key(phase_id, step_id)) or {}
        for e in state.get("command_log", []):
            sc = e.get("script")
            if sc and sc.get("sha256") == sha256:
                return sc, (self.folder / sc["path"]).resolve()
        raise ValueError(f"unknown script {sha256} for step {phase_id}/{step_id}")

    def append_step_command_log(
        self, phase_id: str, step_id: str, entries: list[dict], agent: dict | None = None,
    ) -> int:
        """Append already-validated entries (see validate_command_log) to the
        step's command log. The log is history: it survives phase re-runs, and
        each entry records the run it belongs to and who logged it."""
        if not entries:
            return 0
        key = self._step_key(phase_id, step_id)
        state = self.workflow_steps.setdefault(
            key, {"status": "pending", "observations": "", "ts": None}
        )
        run = self.phase_runs_completed(phase_id) + 1
        log = state.setdefault("command_log", [])
        for e in entries:
            e = dict(e)
            if e.get("script"):
                e["script"] = self._store_script(phase_id, step_id, e["script"])
            log.append({**e, "run": run, "agent": agent})
        log.sort(key=lambda x: x.get("ts") or "")
        return len(entries)

    def get_step_state(self, phase_id: str, step_id: str, workflow: Workflow | None = None) -> dict:
        """Project state for one workflow step. If `workflow` is given, the source
        JSON's `description`/`examples` are used as defaults when the project state
        leaves them empty — letting authors set defaults in the source files and
        per-project overrides in `workflow_phases` / `workflow_steps`."""
        key = self._step_key(phase_id, step_id)
        state = self.workflow_steps.get(key)
        out = dict(state) if state else {"status": "pending", "observations": "", "ts": None}
        out.setdefault("description", "")
        out.setdefault("examples", "")
        out["disabled"] = bool(out.get("disabled") or out.get("muted") or out.get("left_out"))
        out.pop("muted", None)
        # back-compat: the step status was once "in_progress"; it is now "focused"
        if out.get("status") == "in_progress":
            out["status"] = "focused"
        if workflow is not None and (not out["description"] or not out["examples"]):
            src = self._source_step(workflow, phase_id, step_id) or {}
            if not out["description"]:
                out["description"] = src.get("description", "")
            if not out["examples"]:
                out["examples"] = src.get("examples", "")
        return out

    @staticmethod
    def _source_step(workflow: Workflow, phase_id: str, step_id: str) -> dict | None:
        phase = workflow.phase(phase_id)
        if not phase:
            return None
        for s in phase.get("steps", []):
            if (s.get("id") or s.get("check")) == step_id:
                return s
        return None

    def get_phase_view(self, workflow: Workflow, phase_id: str) -> dict:
        """Phase metadata with project description override applied on top of
        the source JSON. Returns {id, name, description, optional, free,
        advanced_at, modify_mode, is_done, disabled}. `disabled` is True when
        every step in the phase has been disabled (or it has no steps) — such a
        phase is skipped on advance. `advanced_at` is the unix-time
        stamp of the first time this phase was reached (set on advance_phase,
        and on the initial phase at project creation); 0 if the phase has not
        been entered yet. `is_done` is True for phases strictly before the
        current phase. `modify_mode` is True when the operator has reopened
        a done phase for editing."""
        phase = workflow.phase(phase_id) or {}
        override = self.workflow_phases.get(phase_id, {})
        description = override.get("description") or phase.get("description", "")
        ids = [p["id"] for p in workflow.phases]
        is_done = False
        if phase_id in ids and self.current_phase in ids:
            is_done = ids.index(phase_id) < ids.index(self.current_phase)
        return {
            "id": phase_id,
            "name": phase.get("name", phase_id),
            "description": description,
            "optional": bool(phase.get("optional", False)),
            "free": bool(phase.get("free", False)),
            "advanced_at": int(override.get("advanced_at") or 0),
            "modify_mode": bool(override.get("modify_mode")),
            "is_done": is_done,
            "disabled": not self.phase_has_enabled_steps(workflow, phase_id),
            "runs": self.phase_runs(workflow, phase_id),
            "runs_default": _normalize_runs(phase.get("runs")),
            "runs_completed": self.phase_runs_completed(phase_id),
        }

    def update_phase_context(self, phase_id: str, description: str | None = None) -> dict:
        if description is None:
            return dict(self.workflow_phases.get(phase_id, {}))
        entry = self.workflow_phases.setdefault(phase_id, {})
        entry["description"] = description
        entry["ts"] = _now()
        return dict(entry)

    def add_workflow_step_evidence(
        self,
        phase_id: str,
        step_id: str,
        name: str,
        data: bytes,
        mime_type: str = "application/octet-stream",
        source_type: str = "other",
        description: str = "",
    ) -> dict:
        if self.is_step_disabled(phase_id, step_id):
            raise StepDisabledError(
                f"step {step_id} is disabled in this project by the human operator — "
                "do not work on it. Move on to the next step in the workflow."
            )
        # Focus gate: raw captures are a result write, so the step must have been
        # claimed. Allow 'done'/'skipped' too — the documented flow marks the step
        # complete and then attaches captures — but still block unclaimed 'pending'.
        if self.get_step_state(phase_id, step_id).get("status") not in (
            "focused",
            "done",
            "skipped",
        ):
            raise self._step_focus_required(phase_id, step_id, "attach raw captures to it")
        key = self._step_key(phase_id, step_id)
        state = self.workflow_steps.setdefault(
            key, {"status": "pending", "observations": "", "ts": None}
        )
        rel_dir = Path(WORKFLOW_DIR) / key.replace("/", "__")
        entry = self._write_evidence(rel_dir, name, data, mime_type, source_type, description)
        state.setdefault("evidence", []).append(entry)
        state["ts"] = _now()
        return entry

    def get_workflow_step_evidence(
        self,
        phase_id: str,
        step_id: str,
        evidence_id: str,
    ) -> tuple[dict, Path]:
        key = self._step_key(phase_id, step_id)
        state = self.workflow_steps.get(key) or {}
        for e in state.get("evidence", []):
            if e["id"] == evidence_id:
                return e, (self.folder / e["path"]).resolve()
        raise ValueError(f"unknown evidence {evidence_id} for step {phase_id}/{step_id}")

    def update_step(
        self,
        phase_id: str,
        step_id: str,
        status: str | None = None,
        observations: str | None = None,
        agent: dict | None = None,
    ) -> dict:
        if observations is not None:
            _validate_observations(observations, field=f"step {phase_id}/{step_id} observations")
        key = self._step_key(phase_id, step_id)
        state = self.workflow_steps.setdefault(
            key, {"status": "pending", "observations": "", "ts": None}
        )
        if status is not None:
            if status not in WORKFLOW_STEP_STATUSES:
                raise ValueError(f"bad step status {status}")
            state["status"] = status
            if status == "focused" and agent is not None:
                # You may hold several focused steps at once and work them in any
                # order, but only within one phase at a time. Reject a claim only
                # when you already hold a focused step in a *different* phase —
                # finish or release that phase's steps before moving on.
                held = next(
                    (okey for okey, ostate in self.workflow_steps.items()
                     if okey != key and isinstance(ostate, dict)
                     and ostate.get("status") in ("focused", "in_progress")
                     and (ostate.get("focused_by") or {}).get("id") == agent.get("id")
                     and okey.split("/", 1)[0] != phase_id),
                    None,
                )
                if held is not None:
                    raise WorkflowOrderError(
                        f"you already have step {held} focused in another phase; "
                        f"complete it (status done/skipped) or release it (PUT the step "
                        f"{{\"status\": \"pending\"}}) before focusing a step in phase {phase_id} "
                        f"— you work one phase at a time, but may focus several steps within it."
                    )
                state["focused_by"] = agent
            # Setting a terminal status (done|skipped) IS the commit: there is no
            # separate finish call. It requires observations to be present (either
            # sent in this call or already stored) and any step-specific blockers to
            # be clear; it then stamps the step finished and records who completed it.
            if status in ("done", "skipped"):
                eff_obs = observations if observations is not None else state.get("observations", "")
                if not (eff_obs or "").strip():
                    raise ValueError(
                        f"cannot set step {step_id} to '{status}' without observations: "
                        f"record what you did and what you found first (PUT the step with "
                        f"observations), then set it {status}."
                    )
                blockers = self.step_finish_blockers(phase_id, step_id)
                if blockers:
                    raise ValueError("; ".join(blockers))
                state["finished"] = True
                state.pop("focused_by", None)
                if agent is not None:
                    state["done_by"] = agent
            else:
                # Backing out of a terminal status reopens the step and clears the
                # stale attribution tags.
                if state.get("finished"):
                    state["finished"] = False
                if status == "pending":
                    state.pop("focused_by", None)
                    state.pop("done_by", None)
        if observations is not None:
            state["observations"] = observations
        state["ts"] = _now()
        return dict(state)

    def _step_access(self, workflow: Workflow, phase_id: str, step_id: str) -> dict:
        phase_ids = [p["id"] for p in workflow.phases]
        if phase_id not in phase_ids:
            raise ValueError(f"unknown workflow phase {phase_id}")
        current_idx = phase_ids.index(self.current_phase)
        phase_idx = phase_ids.index(phase_id)
        if phase_idx < current_idx and not self.is_phase_in_modify_mode(phase_id):
            return {"allowed": False, "reason": "past_phase"}
        if phase_idx > current_idx:
            return {"allowed": False, "reason": "future_phase"}

        phase = workflow.phase(phase_id)
        steps = phase.get("steps", []) if phase else []
        step_ids = [self._workflow_step_id(s) for s in steps]
        if step_id not in step_ids:
            raise ValueError(f"step {step_id} not found in phase {phase_id}")

        idx = step_ids.index(step_id)
        blockers = []
        for previous in steps[:idx]:
            prev_id = self._workflow_step_id(previous)
            if not prev_id:
                continue
            prev_state = self.get_step_state(phase_id, prev_id)
            if prev_state.get("disabled"):
                continue
            prev_status = prev_state.get("status", "pending")
            prev_observations = (prev_state.get("observations") or "").strip()
            if prev_status not in ("done", "skipped") or not prev_observations:
                blockers.append({
                    "step_id": prev_id,
                    "title": self._workflow_step_title(previous, prev_id),
                    "status": prev_status,
                    "missing_observations": not prev_observations,
                })
        if blockers:
            reason = "previous_steps_need_observations" if all(b["status"] in ("done", "skipped") for b in blockers) else "previous_steps_pending"
            return {"allowed": False, "reason": reason, "blockers": blockers}

        started_after = []
        for following in steps[idx + 1:]:
            next_id = self._workflow_step_id(following)
            if not next_id:
                continue
            next_state = self.get_step_state(phase_id, next_id)
            if next_state.get("status", "pending") != "pending":
                started_after.append({
                    "step_id": next_id,
                    "title": self._workflow_step_title(following, next_id),
                    "status": next_state.get("status", "pending"),
                })
        return {"allowed": True, "reason": "", "started_after": started_after}

    def workflow_step_access(self, workflow: Workflow, phase_id: str, step_id: str) -> dict:
        return self._step_access(workflow, phase_id, step_id)

    @staticmethod
    def _step_focus_required(phase_id: str, step_id: str, action: str) -> FocusRequiredError:
        return FocusRequiredError(
            f"focus step {step_id} before you {action}: this project requires a step to be "
            "claimed (status='focused') before any result is recorded on it, so concurrent "
            "agents and the operator can see it is in progress.",
            kind="step_not_focused",
            fix={
                "method": "PUT",
                "path": f"/api/v1/workflow/phases/{phase_id}/steps/{step_id}",
                "example_body": {"status": "focused"},
            },
        )

    def update_workflow_step(
        self,
        workflow: Workflow,
        phase_id: str,
        step_id: str,
        status: str | None = None,
        observations: str | None = None,
        agent: dict | None = None,
    ) -> dict:
        if self.is_step_disabled(phase_id, step_id):
            raise StepDisabledError(
                f"step {step_id} is disabled in this project by the human operator — "
                "do not work on it. Move on to the next step in the workflow."
            )
        # Mandatory focus gate: a step must be claimed (status='focused') before
        # any result write. Setting 'focused' (the claim) or 'pending' (release)
        # is always allowed.
        current = self.get_step_state(phase_id, step_id, workflow=workflow)
        currently_focused = current.get("status") == "focused"
        will_focus = status == "focused"
        if status in ("done", "skipped") and not currently_focused:
            raise self._step_focus_required(phase_id, step_id, "mark it done/skipped")
        if observations is not None and not (currently_focused or will_focus):
            raise self._step_focus_required(phase_id, step_id, "record observations")
        access = self._step_access(workflow, phase_id, step_id)
        if status is not None:
            if (
                phase_id == "endpoint_testing"
                and self.all_endpoints_unassigned()
                and (
                    (step_id == "sort_and_group_endpoints" and status in ("done", "skipped"))
                    or (step_id == "review_each_endpoint_group" and status != "pending")
                )
            ):
                raise WorkflowOrderError(
                    "cannot move to endpoint group review: all endpoints are still unassigned; "
                    "assign at least one endpoint to a feature group first"
                )
            if not access["allowed"]:
                reason = access["reason"]
                if reason == "past_phase":
                    raise WorkflowOrderError(
                        f"cannot update step {step_id}: phase {phase_id} is before the current phase {self.current_phase}"
                    )
                if reason == "future_phase":
                    raise WorkflowOrderError(
                        f"cannot update step {step_id}: phase {phase_id} is after the current phase {self.current_phase}"
                    )
                blockers = access.get("blockers", [])
                titles = ", ".join(b["title"] for b in blockers)
                if reason == "previous_steps_need_observations":
                    raise WorkflowOrderError(
                        f"cannot update step {step_id}: previous step(s) need observations before moving on ({titles})"
                    )
                raise WorkflowOrderError(
                    f"cannot update step {step_id}: previous step(s) must be done or skipped first ({titles})"
                )
            if (
                status == "pending"
                and access.get("started_after")
                and not self.is_phase_in_modify_mode(phase_id)
            ):
                titles = ", ".join(s["title"] for s in access["started_after"])
                raise WorkflowOrderError(
                    f"cannot reset step {step_id} to pending: later step(s) already started ({titles})"
                )
        return self.update_step(phase_id, step_id, status=status, observations=observations, agent=agent)

    def update_step_context(
        self,
        phase_id: str,
        step_id: str,
        description: str | None = None,
        examples: str | None = None,
    ) -> dict:
        key = self._step_key(phase_id, step_id)
        state = self.workflow_steps.setdefault(
            key, {"status": "pending", "observations": "", "ts": None}
        )
        if description is not None:
            state["description"] = description
        if examples is not None:
            state["examples"] = examples
        state["ts"] = _now()
        return dict(state)
