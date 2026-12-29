from __future__ import annotations

from ._shared import *  # noqa: F401,F403

# The five project options that decide how much a test costs in tokens and time.
# Every option reads the same way: on = more thorough and more expensive, off =
# faster and cheaper. All off is the cheapest test (0 points), all on is full
# testing (31). Leads has a stop in between (LEADS_POINTS). Agents outweighs
# notes, deepdives and leads together, and coverage
# outweighs agents. Points are never shown to the operator, only the level they add
# up to and the bars of the meter on the Scope page.
EFFORT_POINTS = {
    "notes": 2,       # finishing a step, global check or endpoint needs a notes diff
    "deepdives": 3,   # full intent budget instead of QUICK_MAX_INTENTS
    "leads": 4,       # shiftGRID suggests deepdives and oracles after a result (leads.py)
    "agents": 10,     # several agents instead of one
    "coverage": 12,   # whole checklist and workflow instead of leaving out low risk
}
EFFORT_MAX = sum(EFFORT_POINTS.values())
LEADS_POINTS = {"off": 0, "warnings": 2, "all": EFFORT_POINTS["leads"]}

# (highest number of points, name), cheapest first: next to nothing on, only the small
# options, one of the big two, a full checklist with more, everything.
EFFORT_LEVELS = ((2, "Skim"), (9, "Swifty"), (18, "Steady"), (30, "Thorough"), (EFFORT_MAX, "Full grid"))

# Intents per deepdive while the deepdives option is off.
QUICK_MAX_INTENTS = 5

# One-agent projects: the working agent keeps its seat until it has made no
# writing call for this long. Then another agent may take over, so a crashed
# agent never blocks the project for good.
SOLO_SEAT_SECONDS = 5 * 60


def effort_level(points: int) -> int:
    """Index into EFFORT_LEVELS for a sum of points."""
    return next(i for i, (top, _) in enumerate(EFFORT_LEVELS) if points <= top)


class EffortMixin:
    # Set by claim_solo_seat, never persisted: who works a one-agent project.
    _solo_seat: dict | None = None

    # Projects saved before these options existed worked the thorough way, so
    # that is the default.
    @property
    def full_deepdives(self) -> bool:
        return bool(self.data.get("full_deepdives", True))

    @property
    def multi_agent(self) -> bool:
        return bool(self.data.get("multi_agent", True))

    @property
    def agent_mode_set(self) -> bool:
        """False for projects from before the agents option, until the operator
        flips it. Those take agents with and without a role, as they always did,
        so an update never locks out an agent in the middle of a test."""
        return "multi_agent" in self.data

    @property
    def full_coverage(self) -> bool:
        return bool(self.data.get("full_coverage", True))

    def set_full_deepdives(self, value: bool) -> None:
        self.data["full_deepdives"] = bool(value)

    def set_multi_agent(self, value: bool) -> None:
        self.data["multi_agent"] = bool(value)
        self._solo_seat = None

    # ---- one agent ----

    def claim_solo_seat(self, agent: dict) -> dict | None:
        """Let `agent` work a one-agent project. Returns None when it may, or the
        agent that is already working."""
        now = _now()
        seat = self._solo_seat
        if seat and seat["agent"]["id"] != agent["id"] and now - seat["at"] < SOLO_SEAT_SECONDS:
            return seat["agent"]
        self._solo_seat = {"agent": agent, "at": now}
        return None

    # ---- fast checklist and workflow ----

    def set_full_coverage(self, value: bool, workflow: Workflow, skip_checks: set[str], skip_steps: set[tuple[str, str]]) -> None:
        """Switch between the whole checklist and workflow and the fast version.

        Fast leaves out `skip_checks` (check ids) and `skip_steps` ((phase id,
        step id)), but only where no work has started: anything focused, done or
        written on stays. Going back to full brings everything back, except steps
        of phases the workflow has already passed."""
        value = bool(value)
        if value == self.full_coverage:
            return
        self.data["full_coverage"] = value
        if value:
            for item in self.checklist:
                item.pop("left_out", None)
            ids = [p["id"] for p in workflow.phases]
            passed = set(ids[:ids.index(self.current_phase)]) if self.current_phase in ids else set()
            for key, state in self.workflow_steps.items():
                if key.split("/", 1)[0] not in passed:
                    state.pop("left_out", None)
            for endpoint in self.endpoints:
                if endpoint["status"] in ("todo", "focused") and not endpoint["checks_adjusted"]:
                    self._restore_endpoint_checks(endpoint)
            return

        for item in self.checklist:
            if item["id"] in skip_checks and self._can_leave_out(item):
                item["left_out"] = True
        for phase_id, step_id in skip_steps:
            key = self._step_key(phase_id, step_id)
            if self._untouched(self.workflow_steps.get(key)):
                state = self.workflow_steps.setdefault(key, {"status": "pending", "observations": "", "ts": None})
                state["left_out"] = True
        for endpoint in self.endpoints:
            if endpoint["status"] == "todo" and not endpoint["checks_adjusted"]:
                self._trim_endpoint_checks(endpoint)

    def skipped_checks(self, skip_checks: set[str]) -> int:
        """How many checks the fast version leaves out, or would leave out if the
        operator switched to it now."""
        if not self.full_coverage:
            return len(self.checklist) - len(self.active_checklist)
        return sum(c["id"] in skip_checks and self._can_leave_out(c) for c in self.checklist)

    def _can_leave_out(self, item: dict) -> bool:
        return item.get("scope") == "per_endpoint" or self._untouched((item.get("results") or {}).get("_global"))

    @staticmethod
    def _untouched(state: dict | None) -> bool:
        state = state or {}
        return (
            state.get("status", "pending") == "pending"
            and not state.get("finished")
            and not state.get("evidence")
            and not (state.get("observations") or "").strip()
        )

    @property
    def active_checklist(self) -> list[dict]:
        """The checklist without the checks the fast version leaves out."""
        return [c for c in self.checklist if not c.get("left_out")]

    def _trim_endpoint_checks(self, endpoint: dict) -> None:
        """Take the left-out checks off an endpoint and remember which ones."""
        results = {c["id"]: (c.get("results") or {}).get(endpoint["id"]) for c in self.checklist if c.get("left_out")}
        gone = [cid for cid in endpoint["checks"] if cid in results and self._untouched(results[cid])]
        if gone:
            endpoint["checks"] = [cid for cid in endpoint["checks"] if cid not in gone]
            endpoint["left_out_checks"] = gone

    def _restore_endpoint_checks(self, endpoint: dict) -> None:
        """Give an endpoint back what _trim_endpoint_checks took, in checklist order."""
        back = endpoint.pop("left_out_checks", None)
        if back:
            wanted = {*endpoint["checks"], *back}
            endpoint["checks"] = [cid for cid in self._per_endpoint_check_ids() if cid in wanted]
            endpoint["checks_adjusted"] = False  # the returned checks still need a decision
