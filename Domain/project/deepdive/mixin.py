from __future__ import annotations

from datetime import datetime, timezone

from pathlib import Path

from ..endpoints import CHECK_LOG_SKEW_SECONDS
from .._shared import _now, uuid, _validate_observations, _count_observation_words, DEEPDIVE_DIR
from ..effort import QUICK_MAX_INTENTS
from .digest import facts_by_endpoint, notes_digest
from .graph import (
    ATTACK_CHAIN_FINAL_STEPS,
    ATTACK_CHAIN_PHASE,
    BOOTSTRAP_TITLE,
    DEFAULT_MAX_INTENTS,
    MAX_INTENTS_LIMIT,
    counted_intents,
    live_intents,
    missing_intents,
    next_node_id,
)

TITLE_MAX_WORDS = 25


def _require_text(value, field: str, *, max_words: int | None = None) -> str:
    text = (value or "").strip()
    if not text:
        raise ValueError(f"{field} is required")
    if max_words is not None and _count_observation_words(text) > max_words:
        raise ValueError(f"{field} has {_count_observation_words(text)} words (max {max_words}) — keep it short")
    return text


def _norm(title: str) -> str:
    return " ".join(title.lower().split())


class DeepdivesMixin:
    """Deepdive graphs on a Project. Every method validates fully before it
    changes anything, so a refused call leaves the deepdive untouched."""

    @property
    def deepdives(self) -> list[dict]:
        return self.data.setdefault("deepdives", [])

    def get_deepdive(self, deepdive_id: str) -> dict | None:
        return next((d for d in self.deepdives if d["id"] == deepdive_id), None)

    def _deepdive(self, deepdive_id: str) -> dict:
        dd = self.get_deepdive(deepdive_id)
        if dd is None:
            raise ValueError(f"unknown deepdive {deepdive_id}")
        return dd

    def remove_deepdive(self, deepdive_id: str) -> bool:
        """Delete a deepdive for good, with its graph, facts and their command
        logs. Operator only (Web UI); agents close a deepdive with complete or
        abandon, which keeps the record."""
        before = len(self.deepdives)
        self.data["deepdives"] = [d for d in self.deepdives if d["id"] != deepdive_id]
        return len(self.data["deepdives"]) != before

    def _active_deepdive(self, deepdive_id: str) -> dict:
        dd = self._deepdive(deepdive_id)
        if dd.get("status") != "active":
            raise ValueError(f"deepdive {deepdive_id} is {dd.get('status')}, not active")
        return dd

    @staticmethod
    def _dd_intent(dd: dict, intent_id: str) -> dict:
        intent = next((i for i in dd.get("intents", []) if i["id"] == intent_id), None)
        if intent is None:
            raise ValueError(f"unknown intent {intent_id} in deepdive {dd['id']}")
        return intent

    @staticmethod
    def _dd_fact(dd: dict, fact_id: str) -> dict:
        fact = next((f for f in dd.get("facts", []) if f["id"] == fact_id), None)
        if fact is None:
            raise ValueError(f"unknown fact {fact_id} in deepdive {dd['id']}")
        return fact

    def _current_fact(self, dd: dict, fact_id: str) -> dict:
        fact = self._dd_fact(dd, fact_id)
        if fact.get("replaced_by"):
            raise ValueError(f"fact {fact_id} was replaced by {fact['replaced_by']}; use {fact['replaced_by']} instead")
        return fact

    def _endpoint_anchors(self, endpoint_ids) -> list[str]:
        out = []
        for eid in endpoint_ids or []:
            if self.get_endpoint(eid) is None:
                raise ValueError(f"unknown endpoint {eid}")
            if eid not in out:
                out.append(eid)
        return out

    def intent_budget(self, dd: dict) -> int:
        """How many intents a deepdive may use right now: its own budget, capped
        while the project keeps deepdives short. The stored budget is kept, so it
        applies again once the operator switches back."""
        own = dd.get("max_intents", DEFAULT_MAX_INTENTS)
        return own if self.full_deepdives else min(own, QUICK_MAX_INTENTS)

    def _max_intents(self, value) -> int:
        if value is None:
            return DEFAULT_MAX_INTENTS
        try:
            n = int(value)
        except (TypeError, ValueError):
            raise ValueError("max_intents must be a number")
        if not 1 <= n <= MAX_INTENTS_LIMIT:
            raise ValueError(f"max_intents must be between 1 and {MAX_INTENTS_LIMIT}")
        if not self.full_deepdives and n > QUICK_MAX_INTENTS:
            raise ValueError(
                f"this project keeps deepdives short: max_intents can be at most {QUICK_MAX_INTENTS}. "
                "Only the operator can lift that, on the Scope page."
            )
        return n

    # ---------------------------------------------------------------- lifecycle

    def create_deepdive(
        self,
        title: str,
        goal: str,
        origin: str = "",
        endpoint_ids=None,
        max_intents=None,
        agent: dict | None = None,
        suggested: bool = False,
        why: str = "",
    ) -> dict:
        """Create a deepdive. `suggested=True` only proposes it (a worker's
        suggestion, which needs `why`); the planner or operator accepts or
        dismisses it. Otherwise it starts right away with its bootstrap intent."""
        title = _require_text(title, "title", max_words=TITLE_MAX_WORDS)
        goal = _require_text(goal, "goal")
        _validate_observations(goal, field="goal")
        origin = (origin or "").strip()
        _validate_observations(origin, field="origin")
        why = (why or "").strip()
        if suggested:
            why = _require_text(why, "why")
        _validate_observations(why, field="why")
        anchors = self._endpoint_anchors(endpoint_ids)
        dd = {
            "id": uuid.uuid4().hex[:8],
            "title": title,
            "goal": goal,
            "origin": origin,
            "why": why,
            "status": "suggested",
            "endpoint_ids": anchors,
            "max_intents": self._max_intents(max_intents),
            "plan": "",
            "intents": [],
            "facts": [],
            "revision": 0,
            "reasoned_revision": 0,
            "created_at": _now(),
            "created_by": agent,
        }
        if not suggested:
            self._start_deepdive(dd, agent)
        self.deepdives.append(dd)
        return dd

    def _start_deepdive(self, dd: dict, agent: dict | None) -> None:
        dd["status"] = "active"
        dd["plan_first"] = True
        dd["started_at"] = _now()
        dd["started_by"] = agent
        dd["intents"].append({
            "id": next_node_id(dd["intents"], "i"),
            "kind": "bootstrap",
            "title": BOOTSTRAP_TITLE,
            "from_facts": [],
            "endpoint_ids": list(dd.get("endpoint_ids", [])),
            "status": "open",
            "created_at": _now(),
            "created_by": agent,
        })

    def accept_deepdive(self, deepdive_id: str, agent: dict | None = None, rephrased: dict | None = None) -> dict:
        """Start a suggested deepdive. `rephrased` is its new title, goal and
        origin, without the suggester's assumptions: every intent is built on
        these, so a guess in them would never be tested. An agent has to send it
        (the API requires it); the operator may accept a suggestion as it is.
        The original text stays in `suggested_as`, for the operator only."""
        dd = self._deepdive(deepdive_id)
        if dd.get("status") != "suggested":
            raise ValueError(f"deepdive {deepdive_id} is {dd.get('status')}; only a suggested deepdive can be accepted")
        if rephrased is not None:
            title = _require_text(rephrased.get("title"), "title", max_words=TITLE_MAX_WORDS)
            goal = _require_text(rephrased.get("goal"), "goal")
            _validate_observations(goal, field="goal")
            origin = _require_text(rephrased.get("origin"), "origin")
            _validate_observations(origin, field="origin")
            dd["suggested_as"] = {k: dd.get(k, "") for k in ("title", "goal", "origin", "why")}
            # `why` argues for the lead, so it is where most guesses are.
            dd.update(title=title, goal=goal, origin=origin, why="")
        self._start_deepdive(dd, agent)
        return dd

    def dismiss_deepdive(self, deepdive_id: str, reason: str, agent: dict | None = None) -> dict:
        dd = self._deepdive(deepdive_id)
        if dd.get("status") != "suggested":
            raise ValueError(f"deepdive {deepdive_id} is {dd.get('status')}; only a suggested deepdive can be dismissed")
        reason = _require_text(reason, "reason")
        _validate_observations(reason, field="reason")
        self._close_deepdive(dd, "dismissed", reason, agent)
        return dd

    def abandon_deepdive(self, deepdive_id: str, reason: str, agent: dict | None = None) -> dict:
        dd = self._active_deepdive(deepdive_id)
        reason = _require_text(reason, "reason")
        _validate_observations(reason, field="reason")
        self._close_deepdive(dd, "abandoned", reason, agent)
        return dd

    def _close_deepdive(self, dd: dict, status: str, outcome: str, agent: dict | None) -> None:
        now = _now()
        for intent in live_intents(dd):
            intent["status"] = "dropped"
            intent["dropped_at"] = now
            intent["dropped_by"] = agent
            intent.pop("focused_by", None)
        dd["status"] = status
        dd["outcome"] = outcome
        dd["closed_at"] = now
        dd["closed_by"] = agent
        dd.pop("reason_focused_by", None)

    def active_deepdives(self) -> list[dict]:
        return [d for d in self.deepdives if d.get("status") == "active"]

    # ------------------------------------------------------------------ reason

    def focus_reasoning(self, deepdive_id: str, agent: dict, take_over: bool = False) -> dict:
        """Claim the Reason task. Unlike other focus, this one is exclusive: two
        agents reasoning about one graph would create duplicate intents."""
        dd = self._active_deepdive(deepdive_id)
        holder = dd.get("reason_focused_by")
        if holder and holder.get("id") != agent.get("id") and not take_over:
            raise ValueError(
                f"deepdive {deepdive_id} is being reasoned about by {holder.get('alias') or holder.get('id')}; "
                "only one agent reasons about a deepdive at a time. Wait, or take over with take_over=true."
            )
        dd["reason_focused_by"] = agent
        dd["reason_focused_at"] = _now()
        return dd

    def release_reasoning(self, deepdive_id: str, agent: dict | None = None) -> dict:
        dd = self._deepdive(deepdive_id)
        dd.pop("reason_focused_by", None)
        dd.pop("reason_focused_at", None)
        return dd

    def submit_reasoning(
        self,
        deepdive_id: str,
        agent: dict,
        plan: str | None = None,
        new_intents=None,
        drop_intent_ids=None,
        complete: dict | None = None,
        operator: bool = False,
    ) -> dict:
        """Commit one Reason: add intents, drop open ones, update the plan, or
        complete the deepdive. An empty call is a valid "nothing to change"
        while intents are still being explored. Claims the Reason task when
        nobody holds it; refused while someone else does.

        operator=True is the operator editing the graph directly (the UI): the
        same changes and checks, but it is not a Reason — it doesn't need the
        Reason task, doesn't release it, and doesn't mark new facts as reasoned
        about, so the planner still reasons about them."""
        dd = self._active_deepdive(deepdive_id)
        holder = dd.get("reason_focused_by")
        if not operator and holder and holder.get("id") != (agent or {}).get("id"):
            raise ValueError(
                f"deepdive {deepdive_id} is being reasoned about by {holder.get('alias') or holder.get('id')}; "
                "only the agent holding the Reason task can submit it."
            )
        new_intents = list(new_intents or [])
        drop_ids = list(dict.fromkeys(drop_intent_ids or []))

        if plan is not None:
            plan = plan.strip()
            _validate_observations(plan, field="plan")

        to_drop = []
        for iid in drop_ids:
            intent = self._dd_intent(dd, iid)
            if intent.get("status") == "focused":
                who = (intent.get("focused_by") or {}).get("alias") or "another agent"
                raise ValueError(f"intent {iid} is being explored by {who}; it can't be dropped now")
            if intent.get("status") != "open":
                raise ValueError(f"intent {iid} is {intent.get('status')}; only open intents can be dropped")
            to_drop.append(intent)

        proof, outcome = [], ""
        if complete is not None:
            if new_intents:
                raise ValueError("complete and new intents can't be sent together: a complete deepdive takes no new intents")
            proof = list(dict.fromkeys(complete.get("proof_fact_ids") or []))
            if not proof:
                raise ValueError("complete needs proof_fact_ids: the facts that prove the goal")
            for fid in proof:
                self._current_fact(dd, fid)
            outcome = _require_text(complete.get("outcome"), "complete.outcome")
            _validate_observations(outcome, field="complete.outcome")

        live_titles = {_norm(i["title"]) for i in live_intents(dd) if i not in to_drop}
        prepared = []
        for n, spec in enumerate(new_intents):
            where = f"intents[{n}]"
            title = _require_text(spec.get("title"), f"{where}.title", max_words=TITLE_MAX_WORDS)
            if _norm(title) in live_titles:
                raise ValueError(f"{where}: an open intent with the title '{title}' already exists")
            live_titles.add(_norm(title))
            parents = list(dict.fromkeys(spec.get("from_facts") or []))
            for fid in parents:
                self._current_fact(dd, fid)
            prepared.append({
                "title": title,
                "from_facts": parents,
                "endpoint_ids": self._endpoint_anchors(spec.get("endpoint_ids")),
            })

        remaining = len(counted_intents(dd)) - len(to_drop) + len(prepared)
        # Only new intents can break the budget: a deepdive that is already over it
        # (the operator made deepdives short later) can still be completed.
        budget = self.intent_budget(dd)
        if prepared and remaining > budget:
            raise ValueError(
                f"deepdive {deepdive_id} would have {remaining} intents (max {budget}); "
                "complete it, abandon it, or drop open intents first"
            )
        missing = missing_intents({**dd, "intents": [
            *(i for i in dd["intents"] if i not in to_drop), *({"kind": "explore"} for _ in prepared)]})
        if not operator and missing:
            raise ValueError(
                f"this deepdive needs {missing} more intent(s) before exploring starts: add different ways to reach "
                "the goal, or different explanations of what was seen. No way left to try? Abandon it."
            )
        live_after = len(live_intents(dd)) - len(to_drop) + len(prepared)
        if operator and to_drop and complete is None and live_after == 0:
            raise ValueError(
                "dropping this would leave the deepdive with no open intent: add another intent first, "
                "complete it, or abandon it"
            )
        if not operator and complete is None and live_after == 0:
            raise ValueError(
                "this would leave the deepdive with no open intent: add an intent, complete it "
                "(complete.proof_fact_ids + complete.outcome), or abandon it"
            )

        # All checks passed: apply.
        now = _now()
        for intent in to_drop:
            intent["status"] = "dropped"
            intent["dropped_at"] = now
            intent["dropped_by"] = agent
        for spec in prepared:
            dd["intents"].append({
                "id": next_node_id(dd["intents"], "i"),
                "kind": "explore",
                **spec,
                "status": "open",
                "created_at": now,
                "created_by": agent,
            })
        if plan is not None:
            dd["plan"] = plan
        if not operator:
            dd["reasoned_revision"] = dd.get("revision", 0)
            dd["last_reasoned_at"] = now
            dd["last_reasoned_by"] = agent
            dd.pop("reason_focused_by", None)
            dd.pop("reason_focused_at", None)
        if complete is not None:
            dd["proof_fact_ids"] = proof
            self._close_deepdive(dd, "complete", outcome, agent)
        return dd

    def set_max_intents(self, deepdive_id: str, max_intents, agent: dict | None = None) -> dict:
        """Change a deepdive's intent budget (never below what it already uses)."""
        dd = self._deepdive(deepdive_id)
        if dd.get("status") not in ("suggested", "active"):
            raise ValueError(f"deepdive {deepdive_id} is {dd.get('status')}; its intent budget can't change")
        n = self._max_intents(max_intents)
        used = len(counted_intents(dd))
        if n < used:
            raise ValueError(f"deepdive {deepdive_id} already uses {used} intents; the budget can't go below that")
        dd["max_intents"] = n
        return dd

    # ----------------------------------------------------------------- explore

    def _held_intent(self, agent: dict | None, except_key: tuple | None = None) -> tuple | None:
        if not agent:
            return None
        for dd in self.active_deepdives():
            for intent in dd.get("intents", []):
                key = (dd["id"], intent["id"])
                if key == except_key:
                    continue
                if intent.get("status") == "focused" and (intent.get("focused_by") or {}).get("id") == agent.get("id"):
                    return key
        return None

    def focus_intent(self, deepdive_id: str, intent_id: str, agent: dict | None = None, operator: bool = False) -> dict:
        dd = self._active_deepdive(deepdive_id)
        intent = self._dd_intent(dd, intent_id)
        missing = missing_intents(dd)
        if missing and not operator:
            raise ValueError(
                f"plan first: add {missing} more intent(s) with POST /api/v1/deepdive/{deepdive_id}/reason, "
                "each a different way to reach the goal. Then explore them one by one."
            )
        if intent.get("status") not in ("open", "focused"):
            raise ValueError(f"intent {intent_id} is {intent.get('status')}; only an open intent can be focused")
        held = self._held_intent(agent, except_key=(deepdive_id, intent_id))
        if held is not None:
            raise ValueError(
                f"you already have intent {held[1]} of deepdive {held[0]} focused; record its fact "
                f"(POST /api/v1/deepdive/{held[0]}/intent/{held[1]}/fact) or unfocus it "
                f"(POST /api/v1/deepdive/{held[0]}/intent/{held[1]}/unfocus) before focusing another — "
                "one focused intent per agent."
            )
        intent["status"] = "focused"
        intent["focused_at"] = _now()
        if agent is not None:
            intent["focused_by"] = agent
        return intent

    def unfocus_intent(self, deepdive_id: str, intent_id: str, agent: dict | None = None) -> dict:
        dd = self._active_deepdive(deepdive_id)
        intent = self._dd_intent(dd, intent_id)
        if intent.get("status") != "focused":
            raise ValueError(f"intent {intent_id} is {intent.get('status')}, not focused")
        intent["status"] = "open"
        intent.pop("focused_by", None)
        intent.pop("focused_at", None)
        return intent

    def active_intent(self, deepdive_id: str, intent_id: str) -> dict:
        """The intent, if its deepdive is active (raises ValueError otherwise)."""
        return self._dd_intent(self._active_deepdive(deepdive_id), intent_id)

    def validate_fact_command_log(self, deepdive_id: str, intent_id: str, entries: list[dict]) -> list[dict]:
        """Validate the command log sent with a fact: the same entry rules as a
        step's log, scripts inline as `source`, and the same time window as a
        per-endpoint check — every command ran after the intent was focused and
        not in the future, so commands run for one intent can't be reused as
        proof for another. Writes nothing."""
        intent = self.active_intent(deepdive_id, intent_id)
        for i, e in enumerate(entries or []):
            if (e.get("script") or {}).get("sha256"):
                raise ValueError(
                    f"command_log[{i}].script: deepdive facts take the script inline as `source`, "
                    "not by sha256 (script uploads belong to workflow steps)"
                )
        log = self.validate_command_log(entries)
        start = intent.get("focused_at") if intent.get("status") == "focused" else None
        now = _now()

        def _iso(epoch: int) -> str:
            return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")

        for e in log:
            ts = datetime.fromisoformat(e["ts"].replace("Z", "+00:00")).timestamp()
            if start and ts < start - CHECK_LOG_SKEW_SECONDS:
                raise ValueError(
                    f"command_log entry '{e['title']}' ran at {e['ts']}, before intent {intent_id} was "
                    f"focused ({_iso(start)}). Commands run for something else don't count as proof "
                    "for this intent — log the commands you ran for it."
                )
            if ts > now + CHECK_LOG_SKEW_SECONDS:
                raise ValueError(
                    f"command_log entry '{e['title']}' has ts {e['ts']}, which is in the future "
                    f"(server time {_iso(now)}). Record the real UTC time when you run each command."
                )
        return log

    def record_fact(
        self,
        deepdive_id: str,
        intent_id: str,
        text: str,
        agent: dict | None = None,
        endpoint_ids=None,
        replaces: str | None = None,
        command_log: list[dict] | None = None,
        operator: bool = False,
    ) -> dict:
        """Write back what exploring one intent found: exactly one fact per
        intent. Claims the intent first when it is still open."""
        dd = self._active_deepdive(deepdive_id)
        intent = self._dd_intent(dd, intent_id)
        status = intent.get("status")
        if status == "explored":
            raise ValueError(f"intent {intent_id} was already explored (fact {intent.get('fact_id')})")
        if status == "dropped":
            raise ValueError(f"intent {intent_id} was dropped; its result is no longer wanted")
        text = _require_text(text, "text")
        _validate_observations(text, field="fact text")
        anchors = self._endpoint_anchors(endpoint_ids)
        old = self._current_fact(dd, replaces) if replaces else None
        if status == "open":
            self.focus_intent(deepdive_id, intent_id, agent, operator=operator)

        now = _now()
        fact = {
            "id": next_node_id(dd["facts"], "f"),
            "text": text,
            "from_intent": intent_id,
            "endpoint_ids": anchors,
            "created_at": now,
            "created_by": agent,
        }
        if command_log:
            fact["command_log"] = command_log
        if old is not None:
            fact["replaces"] = old["id"]
            old["replaced_by"] = fact["id"]
        dd["facts"].append(fact)
        intent["status"] = "explored"
        intent["fact_id"] = fact["id"]
        intent["explored_at"] = now
        intent["explored_by"] = agent
        intent.pop("focused_by", None)
        intent.pop("focused_at", None)
        dd["revision"] = int(dd.get("revision", 0)) + 1
        return fact

    def add_deepdive_fact_evidence(
        self,
        deepdive_id: str,
        fact_id: str,
        name: str,
        data: bytes,
        mime_type: str = "application/octet-stream",
        source_type: str = "other",
        description: str = "",
    ) -> dict:
        """Attach a file to one fact: a captured 3rd-party byte (source_type
        tool_output/screenshot/...) or something the agent authored
        (source_type 'artifact'). Both land in the fact's `evidence` list; the
        API's attestation decides which. The deepdive need not be active, so
        proof files can be added when it is being completed too."""
        dd = self._deepdive(deepdive_id)
        fact = self._dd_fact(dd, fact_id)
        rel_dir = Path(DEEPDIVE_DIR) / deepdive_id / fact_id
        entry = self._write_evidence(rel_dir, name, data, mime_type, source_type, description)
        fact.setdefault("evidence", []).append(entry)
        return entry

    def get_deepdive_fact_evidence(self, deepdive_id: str, fact_id: str, evidence_id: str):
        dd = self._deepdive(deepdive_id)
        fact = self._dd_fact(dd, fact_id)
        for e in fact.get("evidence", []):
            if e["id"] == evidence_id:
                return e, (self.folder / e["path"]).resolve()
        raise ValueError(f"unknown evidence {evidence_id} for fact {fact_id} in deepdive {deepdive_id}")

    # ------------------------------------------------------ rest of shiftGRID

    def deepdive_notes_digest(self) -> str:
        """Short digest of the deepdives for the agents' notes (generated, read-only)."""
        return notes_digest(self.deepdives)

    def deepdive_facts_by_endpoint(self) -> dict[str, list[dict]]:
        return facts_by_endpoint(self.deepdives)

    def deepdive_facts_for_endpoint(self, endpoint_id: str) -> list[dict]:
        return facts_by_endpoint(self.deepdives).get(endpoint_id, [])

    # ---------------------------------------------------------------- workflow

    def deepdive_step_blockers(self, phase_id: str, step_id: str) -> list[str]:
        """The one place deepdives touch the workflow: the step that closes the
        attack-chaining phase waits until no deepdive is active."""
        if phase_id != ATTACK_CHAIN_PHASE or step_id not in ATTACK_CHAIN_FINAL_STEPS:
            return []
        active = self.active_deepdives()
        if not active:
            return []
        return [
            f"{len(active)} deepdive(s) still active; complete or abandon each one "
            "before finishing this step"
        ]
