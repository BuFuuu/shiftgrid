from __future__ import annotations

from datetime import datetime

from ._shared import *  # noqa: F401,F403
from .endpoints import CHECK_LOG_SKEW_SECONDS


class ChecksMixin:
    @property
    def checklist(self) -> list[dict]:
        return self.data.setdefault("checklist", [])

    def _get_check(self, check_id: str) -> dict:
        item = next((c for c in self.checklist if c["id"] == check_id), None)
        if item is None:
            raise ValueError(f"unknown check {check_id}")
        return item

    def get_check(self, check_id: str) -> dict:
        return dict(self._get_check(check_id))

    def _get_or_init_result(self, item: dict, endpoint_id: str | None) -> dict:
        if item["scope"] == "per_endpoint":
            results = item.setdefault("results", {})
            r = results.setdefault(endpoint_id or "_global", self._empty_result())
        else:
            results = item.setdefault("results", {})
            r = results.setdefault("_global", self._empty_result())
        r.setdefault("status", "pending")
        r.setdefault("observations", "")
        r.setdefault("evidence", [])
        r.setdefault("ts", None)
        return r

    def update_check(
        self,
        check_id: str,
        status: str | None = None,
        observations: str | None = None,
        endpoint_id: str | None = None,
        agent: dict | None = None,
    ) -> dict:
        item = self._get_check(check_id)
        scope = item.get("scope")
        if observations is not None:
            _validate_observations(observations, field=f"check {check_id} observations")
        self._require_endpoint_id_match(item, endpoint_id)
        if scope == "per_endpoint":
            # A per-endpoint check is claimed via its endpoint's focus, never on
            # its own — 'focused' is not a status it can take directly.
            if status == "focused":
                raise ValueError(
                    f"check {check_id} is per-endpoint; it cannot be set to 'focused' directly — "
                    f"focus its endpoint instead (per-endpoint checks are claimed via endpoint focus)"
                )
            if endpoint_id and status is not None:
                endpoint = self.get_endpoint(endpoint_id)
                if endpoint is not None and endpoint.get("status") == "focused":
                    if check_id not in endpoint.get("checks", []):
                        raise ValueError(f"check {check_id} is not assigned to focused endpoint {endpoint_id}")
                    # Adjusting checks IS marking the inapplicable ones 'not applicable'
                    # (or reverting that with 'pending'), so those are allowed before
                    # POST .../checks-adjusted; real results have to wait for it.
                    if not endpoint.get("checks_adjusted", False) and status not in ("not applicable", "pending"):
                        raise ValueError(
                            f"checks for endpoint {endpoint_id} must be adjusted before running endpoint checks: "
                            f"decide every assigned check (run, or not applicable with a reason) with "
                            f"POST /api/v1/endpoint/{endpoint_id}/checks-adjusted "
                            f"{{\"decisions\": [{{\"check_id\": ..., \"run\": true}}, {{\"check_id\": ..., \"run\": false, \"reason\": ...}}]}}"
                        )
        r = self._get_or_init_result(item, endpoint_id)
        if scope == "global" and status == "focused":
            # Working a check the fast checklist left out brings it back.
            item.pop("left_out", None)

        # Mandatory focus gate for global-scope checks: claim the check
        # (status='focused') before recording any result on it. Setting 'focused'
        # (the claim) or 'pending' (release) is always allowed.
        if scope == "global":
            currently_focused = r.get("status") == "focused"
            becoming_focused = status == "focused"
            if status in CHECK_RESULT_STATUSES and not currently_focused:
                raise self._check_focus_required(check_id, f"set its status to '{status}'")
            if observations is not None and not (currently_focused or becoming_focused):
                raise self._check_focus_required(check_id, "record observations")
            # One focused global check per agent: claim a new one only after
            # finishing or releasing the current one.
            if becoming_focused and not currently_focused and agent is not None:
                held = next(
                    (c for c in self.focused_global_checks()
                     if c["id"] != check_id
                     and (((c.get("results") or {}).get("_global") or {}).get("focused_by") or {}).get("id") == agent.get("id")),
                    None,
                )
                if held is not None:
                    raise ValueError(
                        f"you already have check {held['id']} focused; record its result "
                        f"(PUT /api/v1/check/{held['id']}/status with a result status + observations) "
                        f"or release it (PUT /api/v1/check/{held['id']}/status {{\"status\": \"pending\"}}) "
                        f"before focusing another — one focused check per agent."
                    )

        if status is not None:
            if status not in CHECK_STATUSES:
                raise ValueError(f"bad status {status}")
            # Effective observations after this call — either the value passed in
            # the same request, or what's already stored.
            new_obs = observations if observations is not None else r.get("observations", "")
            # A result status (passed/vulnerable/warning/failed/not applicable) IS
            # the commit for a global check — there is no separate finish — so it
            # always requires observations, the same invariant the old finish held.
            if status in CHECK_RESULT_STATUSES and not (new_obs or "").strip():
                if status == "not applicable":
                    raise ValueError(
                        f"cannot mark check {check_id} 'not applicable' without observations: "
                        f"set observations (PUT /api/v1/check/{check_id}/observations) explaining "
                        f"why this check does not apply, then set status."
                    )
                raise ValueError(
                    f"cannot set check {check_id} status to '{status}' without observations: "
                    f"record what you tested and what you saw (PUT /api/v1/check/{check_id}/observations), "
                    f"then set the result status."
                )
            if scope == "global":
                if status == "focused":
                    r["status"] = status
                    if agent is not None:
                        r["focused_by"] = agent
                    # Re-focusing a settled check reopens it.
                    r["finished"] = False
                elif status == "pending":
                    r["status"] = status
                    # Release: drop the claim and any stale attribution, and reopen.
                    r.pop("focused_by", None)
                    r.pop("done_by", None)
                    r["finished"] = False
                else:
                    # A result status settles the global check. 'not applicable'
                    # settles immediately; every other result honours the check's
                    # run count — looping it back to pending (observations kept)
                    # until the final run, then settling.
                    if observations is not None:
                        r["observations"] = observations
                    if status != "not applicable":
                        target = _normalize_runs(item.get("runs"))
                        completed = int(r.get("runs_completed", 0) or 0)
                        if _runs_should_loop(target, completed):
                            r["status"] = "pending"
                            r["finished"] = False
                            r["runs_completed"] = completed + 1
                            r.pop("focused_by", None)
                            r.pop("done_by", None)
                            r["ts"] = _now()
                            raise RunAgainError(
                                _runs_message("check", f"Check '{item.get('title', check_id)}'", completed + 2, target),
                                runs_completed=completed + 1, target=target,
                            )
                        # Final run settling (no loop): count it so the run meter
                        # reads target/target rather than lagging one behind.
                        if target != 1:
                            r["runs_completed"] = completed + 1
                    r["status"] = status
                    r["finished"] = True
                    r.pop("focused_by", None)
                    if agent is not None:
                        r["done_by"] = agent
            else:
                r["status"] = status
        if observations is not None:
            r["observations"] = observations
        r["ts"] = _now()
        return r

    @staticmethod
    def _check_focus_required(check_id: str, action: str) -> FocusRequiredError:
        return FocusRequiredError(
            f"focus global check {check_id} before you {action}: this project requires a "
            "check to be claimed (status='focused') before any result is recorded on it, "
            "so concurrent agents and the operator can see it is in progress.",
            kind="check_not_focused",
            fix={
                "method": "PUT",
                "path": f"/api/v1/check/{check_id}/status",
                "example_body": {"status": "focused"},
            },
        )

    @staticmethod
    def _require_endpoint_id_match(item: dict, endpoint_id: str | None) -> None:
        scope = item.get("scope")
        if scope == "per_endpoint" and not endpoint_id:
            raise ValueError(
                f"check {item['id']} is per-endpoint; endpoint_id is required (edit it on the endpoint, not the checklist)"
            )
        if scope == "global" and endpoint_id:
            raise ValueError(
                f"check {item['id']} is global-scope; endpoint_id must not be provided"
            )

    def set_check_status(self, check_id: str, status: str, endpoint_id: str | None = None, agent: dict | None = None) -> dict:
        return self.update_check(check_id, status=status, endpoint_id=endpoint_id, agent=agent)

    def set_check_observations(self, check_id: str, observations: str, endpoint_id: str | None = None, agent: dict | None = None) -> dict:
        return self.update_check(check_id, observations=observations, endpoint_id=endpoint_id, agent=agent)

    def current_check_observations(self, check_id: str, endpoint_id: str | None = None) -> str:
        """The observations currently stored for a check's result — the global
        result for a global-scope check, or the endpoint-specific result for a
        per-endpoint check. Read-only; used to gate blind overwrites."""
        item = self._get_check(check_id)
        key = endpoint_id if item.get("scope") == "per_endpoint" else "_global"
        return ((item.get("results") or {}).get(key) or {}).get("observations", "")

    def validate_global_check_log(self, check_id: str, entries: list[dict]) -> list[dict]:
        """Validate the command log sent with a global check's result. Same entry
        rules as a workflow step's log, scripts inline as `source`. One scan often
        answers several global checks, and recon output may be reused, so commands
        may predate the focus and be logged on more than one check. They only have
        to be newer than the newest one already logged on THIS check, so another run
        can't send the previous run's commands again. Writes nothing."""
        item = self._get_check(check_id)
        for i, e in enumerate(entries or []):
            if (e.get("script") or {}).get("sha256"):
                raise ValueError(
                    f"command_log[{i}].script: checks take the script inline as `source`, "
                    "not by sha256 (script uploads belong to workflow steps)"
                )
        log = self.validate_command_log(entries)
        logged = ((item.get("results") or {}).get("_global") or {}).get("command_log") or []
        newest = max((x["ts"] for x in logged), default="")    # same UTC format, so text order is time order
        now = _now()
        for e in log:
            ts = datetime.fromisoformat(e["ts"].replace("Z", "+00:00")).timestamp()
            if e["ts"] <= newest:
                raise ValueError(
                    f"command_log entry '{e['title']}' ran at {e['ts']}, but this check already has commands up to "
                    f"{newest} from an earlier result. Test it again now and log only the new commands."
                )
            if ts > now + CHECK_LOG_SKEW_SECONDS:
                raise ValueError(
                    f"command_log entry '{e['title']}' has ts {e['ts']}, which is in the future. "
                    "Record the real UTC time when you run each command."
                )
        return log

    def record_global_check_log(
        self, check_id: str, entries: list[dict], run: int, agent: dict | None = None,
    ) -> None:
        """Append validated entries to a global check's command log. The log is
        history: it survives re-runs, and each entry records its run and agent."""
        r = self._get_or_init_result(self._get_check(check_id), None)
        log = r.setdefault("command_log", [])
        log.extend({**e, "run": run, "agent": agent} for e in entries)
        log.sort(key=lambda x: x.get("ts") or "")

    def add_check_evidence(
        self,
        check_id: str,
        name: str,
        data: bytes,
        mime_type: str = "application/octet-stream",
        endpoint_id: str | None = None,
        source_type: str = "other",
        description: str = "",
    ) -> dict:
        item = self._get_check(check_id)
        self._require_endpoint_id_match(item, endpoint_id)
        r = self._get_or_init_result(item, endpoint_id)
        # Focus gate: raw captures are a result write, so a global check must have
        # been claimed. Allow it once a result is recorded (or the check is
        # finished) too — captures are commonly attached right after settling the
        # result — but still block an unclaimed 'pending' check. (Per-endpoint
        # capture is gated by endpoint focus instead.)
        if item["scope"] == "global" and r.get("status", "pending") == "pending":
            raise self._check_focus_required(check_id, "attach raw captures to it")
        if item["scope"] == "per_endpoint":
            rel_dir = Path(ENDPOINTS_DIR) / (endpoint_id or "_unassigned") / check_id
        else:
            rel_dir = Path(CHECKLIST_DIR) / check_id
        entry = self._write_evidence(rel_dir, name, data, mime_type, source_type, description)
        r["evidence"].append(entry)
        r["ts"] = _now()
        return entry

    def get_check_evidence(
        self,
        check_id: str,
        evidence_id: str,
        endpoint_id: str | None = None,
    ) -> tuple[dict, Path]:
        item = self._get_check(check_id)
        r = self._get_or_init_result(item, endpoint_id)
        for e in r.get("evidence", []):
            if e["id"] == evidence_id:
                return e, (self.folder / e["path"]).resolve()
        raise ValueError(f"unknown evidence {evidence_id} for check {check_id}")

    def check_view(self, check_id: str) -> dict:
        item = self._get_check(check_id)
        return dict(item)

    def next_step(self, endpoint_id: str | None = None) -> dict | None:
        phase_id = self.current_phase
        for item in self.checklist:
            if item.get("phase") != phase_id:
                continue
            if item["scope"] == "global":
                r = item.get("results", {}).get("_global") or self._empty_result()
                if r.get("status", "pending") == "pending":
                    return {"check_id": item["id"], "title": item["title"], "phase": phase_id, "scope": "global"}
            else:
                results = item.setdefault("results", {})
                target_endpoints = [a for a in self.endpoints if endpoint_id is None or a["id"] == endpoint_id]
                for a in target_endpoints:
                    r = results.setdefault(a["id"], self._empty_result())
                    if r.get("status", "pending") == "pending":
                        return {
                            "check_id": item["id"],
                            "title": item["title"],
                            "phase": phase_id,
                            "scope": "per_endpoint",
                            "endpoint_id": a["id"],
                            "endpoint_name": a["name"],
                        }
        return None

    def global_check_counts(self) -> tuple[int, int]:
        """(settled, total) across global-scope checks. A check counts as settled
        once it is finished or marked 'not applicable' — the same rule the
        checklist page's progress meter and the advance gate use."""
        total = 0
        done = 0
        for item in self.active_checklist:
            if item.get("scope") != "global":
                continue
            total += 1
            r = (item.get("results") or {}).get("_global") or {}
            if r.get("finished") or r.get("status") == "not applicable":
                done += 1
        return done, total

    def _pending_global_checks(self) -> list[dict]:
        out = []
        for item in self.active_checklist:
            if item.get("scope") != "global":
                continue
            r = (item.get("results") or {}).get("_global") or {}
            if r.get("status", "pending") == "pending":
                out.append(item)
        return out

    def _unfinished_global_checks(self) -> list[dict]:
        """Global-scope checks that have not been marked finished. Drives the
        advance gate out of the Work-on-Checklist phase. A 'not applicable'
        check counts as settled even if it predates auto-finish, so it never
        lingers in the 'what's next' count or blocks the gate."""
        out = []
        for item in self.active_checklist:
            if item.get("scope") != "global":
                continue
            r = (item.get("results") or {}).get("_global") or {}
            if r.get("finished") or r.get("status") == "not applicable":
                continue
            out.append(item)
        return out

    def focused_global_checks(self) -> list[dict]:
        """Global-scope checks currently focused (status == 'focused') by an
        agent/operator — the claim that precedes work."""
        out = []
        for item in self.checklist:
            if item.get("scope") != "global":
                continue
            r = (item.get("results") or {}).get("_global") or {}
            if r.get("status") == "focused":
                out.append(item)
        return out

    def reset_check(self, check_id: str) -> dict:
        """Purge a global-scope check back to a fresh 'pending' so it can be
        worked again from scratch — at any point in the workflow. Clears its
        result status, observations, evidence, finished/attribution stamps and
        run meter. Per-endpoint checks are reset via their endpoint instead."""
        item = self._get_check(check_id)
        if item.get("scope") != "global":
            raise ValueError(
                f"check {check_id} is not a global-scope check; reset a per-endpoint "
                f"check by resetting its endpoint instead"
            )
        results = item.setdefault("results", {})
        results["_global"] = self._empty_result()
        self.forget_leads(check_id=check_id)
        return dict(results["_global"])

    def recently_worked_global_checks(self, limit: int = 3) -> list[dict]:
        """Finished global-checks ordered by most recently touched (ts desc),
        excluding those currently focused. Drives the workflow-page recent panel."""
        rows = []
        for item in self.checklist:
            if item.get("scope") != "global":
                continue
            r = (item.get("results") or {}).get("_global") or {}
            if not r.get("finished"):
                continue
            if r.get("status") == "focused":
                continue
            rows.append((r.get("ts") or 0, item))
        rows.sort(key=lambda x: x[0], reverse=True)
        return [item for _, item in rows[:limit]]

    def check_runs(self, check_id: str) -> "int | str":
        """How many times this global check should be worked before it settles —
        a positive int or 'indefinite' (1 = once). Edited per-project on the check."""
        return _normalize_runs(self._get_check(check_id).get("runs"))

    def check_runs_completed(self, check_id: str) -> int:
        r = (self._get_check(check_id).get("results") or {}).get("_global") or {}
        return int(r.get("runs_completed", 0) or 0)

    def set_check_runs(self, check_id: str, value) -> dict:
        """Operator: set how many times this check runs before it can finish."""
        item = self._get_check(check_id)
        item["runs"] = _normalize_runs(value)
        return dict(item)

    def set_try_harder_checks(self, enabled: bool) -> None:
        """The checklist page's 'Try harder' switch. Turning it on adds one run
        (+1) to every global check; turning it off removes one (floored at 1).
        'indefinite' counts are left untouched. Scoped to checks only."""
        enabled = bool(enabled)
        if enabled == self.try_harder_checks:
            return
        delta = 1 if enabled else -1
        for item in self.checklist:
            if item.get("scope") == "global":
                item["runs"] = _bump_runs(item.get("runs"), delta)
        self.data["try_harder_checks"] = enabled

    def set_deepdive_decision(self, check_id: str, endpoint_id: str | None, start: bool, reason: str,
                              agent: dict | None = None, status: str | None = None) -> None:
        """Keep, on a check's result, whether it gets a deepdive, and why. `status`
        is the result it was made for."""
        r = self._get_or_init_result(self._get_check(check_id), endpoint_id)
        r["deepdive_decision"] = {"start": start, "reason": reason.strip(), "by": (agent or {}).get("id"),
                                  "status": status or r.get("status")}

    def deepdive_decision(self, check_id: str, endpoint_id: str | None = None) -> dict | None:
        results = self._get_check(check_id).get("results") or {}
        return (results.get(endpoint_id or "_global") or {}).get("deepdive_decision")

    def decides_on_deepdives(self, agent_id: str) -> bool:
        """Whether this agent has already made such a decision at one of its checks."""
        return any((r.get("deepdive_decision") or {}).get("by") == agent_id
                   for c in self.checklist for r in (c.get("results") or {}).values())

    def update_check_context(
        self,
        check_id: str,
        description: str | None = None,
        examples: str | None = None,
    ) -> dict:
        item = self._get_check(check_id)
        if description is not None:
            item["description"] = description
        if examples is not None:
            item["examples"] = examples
        return dict(item)
