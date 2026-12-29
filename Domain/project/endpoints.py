from __future__ import annotations

from datetime import datetime, timezone

from ._shared import *  # noqa: F401,F403

# Clock tolerance when checking a per-endpoint check's command log against its
# time window: the agent's machine and this server may disagree a little.
CHECK_LOG_SKEW_SECONDS = 120


class EndpointsMixin:
    @property
    def endpoints(self) -> list[dict]:
        items = self.data.setdefault("endpoints", [])
        for a in items:
            self._ensure_endpoint_defaults(a)
        return items

    def _per_endpoint_check_ids(self) -> list[str]:
        return [c["id"] for c in self.checklist if c.get("scope") == "per_endpoint"]

    def _ensure_endpoint_defaults(self, endpoint: dict) -> None:
        if endpoint.get("status") not in ENDPOINT_STATUSES:
            endpoint["status"] = "todo"
        if "checks" not in endpoint or not isinstance(endpoint["checks"], list):
            endpoint["checks"] = self._per_endpoint_check_ids()
        if "feature_group" not in endpoint or not isinstance(endpoint["feature_group"], str):
            endpoint["feature_group"] = ""
        if "checks_adjusted" not in endpoint or not isinstance(endpoint["checks_adjusted"], bool):
            endpoint["checks_adjusted"] = False
        if isinstance(endpoint.get("runs"), bool) or not isinstance(endpoint.get("runs"), (int, str)):
            endpoint["runs"] = 1
        if not isinstance(endpoint.get("runs_completed"), int) or isinstance(endpoint.get("runs_completed"), bool):
            endpoint["runs_completed"] = 0

    @property
    def feature_groups(self) -> list[dict]:
        return self.data.setdefault("feature_groups", [])

    def add_endpoint(
        self,
        name: str,
        atype: str = "host",
        source: str = "manual",
        observations: str = "",
    ) -> dict:
        _validate_endpoint_name(name)
        _validate_observations(observations, field=f"endpoint {name!r} observations")
        ep = {
            "id": uuid.uuid4().hex[:8],
            "name": name,
            "type": atype,
            "observations": observations,
            "source": source,
            "added_at": _now(),
            "status": "todo",
            "checks": self._per_endpoint_check_ids(),
            "feature_group": "",
            "checks_adjusted": False,
            # The endpoints 'Try harder' switch adds +1 run to every endpoint;
            # keep new endpoints consistent by starting them at 2 while it is on.
            "runs": 2 if self.try_harder_endpoints else 1,
            "runs_completed": 0,
        }
        self._trim_endpoint_checks(ep)
        self.endpoints.append(ep)
        self._ensure_endpoint_results(ep["id"])
        return ep

    def update_endpoint(self, endpoint_id: str, agent: dict | None = None, **fields) -> dict:
        endpoint = next((a for a in self.endpoints if a["id"] == endpoint_id), None)
        if endpoint is None:
            raise ValueError(f"unknown endpoint {endpoint_id}")
        if fields.get("observations") is not None:
            _validate_observations(
                fields["observations"],
                field=f"endpoint {endpoint.get('name') or endpoint_id!r} observations",
            )
        # The endpoint address (name) is the endpoint's identity and is fixed once
        # created.
        if fields.get("name") is not None and fields["name"] != endpoint.get("name"):
            raise ValueError("endpoint address cannot be changed after creation")
        for k in ("type", "observations"):
            if k in fields and fields[k] is not None:
                endpoint[k] = fields[k]
        if fields.get("status") is not None:
            self.set_endpoint_status(endpoint_id, fields["status"], agent=agent)
        return endpoint

    def _set_endpoint_status(self, endpoint: dict, status: str) -> None:
        if status not in ENDPOINT_STATUSES:
            raise ValueError(f"bad endpoint status {status}")
        prev = endpoint.get("status")
        endpoint["status"] = status
        if status == "todo" and self.full_coverage:
            self._restore_endpoint_checks(endpoint)
        # Stamp when an endpoint becomes tested so the workflow panel can
        # surface the most recently finished three.
        if status == "tested" and prev != "tested":
            endpoint["tested_at"] = _now()

    def focused_endpoints(self) -> list[dict]:
        return [a for a in self.endpoints if a.get("status") == "focused"]

    def recently_tested_endpoints(self, limit: int = 3) -> list[dict]:
        """Endpoints with status=tested, sorted by tested_at desc (missing
        timestamps sort last). Drives the workflow panel's recent list."""
        tested = [a for a in self.endpoints if a.get("status") == "tested"]
        tested.sort(key=lambda a: a.get("tested_at") or 0, reverse=True)
        return tested[:limit]

    def endpoint_testing_candidates(self) -> list[dict]:
        return [a for a in self.endpoints if a.get("status", "todo") == "todo"]

    def focus_endpoint(self, endpoint_id: str, agent: dict | None = None) -> dict:
        endpoint = self.get_endpoint(endpoint_id)
        if endpoint is None:
            raise ValueError(f"unknown endpoint {endpoint_id}")
        if endpoint.get("status", "todo") in ("tested", "out-of-scope"):
            raise ValueError(f"endpoint {endpoint_id} is already {endpoint.get('status')}")
        if not endpoint.get("feature_group"):
            raise ValueError(f"endpoint {endpoint_id} is unassigned; assign it to a feature group before focusing")
        # One focused endpoint per agent: claim a new one only after finishing or
        # unfocusing the current one (no multi-endpoint editing).
        if agent is not None:
            held = next(
                (a for a in self.focused_endpoints()
                 if a["id"] != endpoint_id and (a.get("focused_by") or {}).get("id") == agent.get("id")),
                None,
            )
            if held is not None:
                raise ValueError(
                    f"you already have endpoint {held['id']} ({held.get('name', '')}) focused; "
                    f"finish it (POST /api/v1/endpoint/{held['id']}/finish) or unfocus it "
                    f"(POST /api/v1/endpoint/{held['id']}/unfocus) before focusing another — "
                    f"one focused endpoint per agent."
                )
        endpoint["status"] = "focused"
        endpoint["focused_at"] = _now()
        endpoint.setdefault("checks_adjusted", False)
        if agent is not None:
            endpoint["focused_by"] = agent
        return endpoint

    def unfocus_endpoint(self, endpoint_id: str) -> dict:
        endpoint = self.get_endpoint(endpoint_id)
        if endpoint is None:
            raise ValueError(f"unknown endpoint {endpoint_id}")
        if endpoint.get("status") != "focused":
            raise ValueError(f"endpoint {endpoint_id} is not focused")
        self._set_endpoint_status(endpoint, "todo")
        endpoint.pop("focused_by", None)
        return endpoint

    def confirm_endpoint_checks_adjusted(self, endpoint_id: str) -> dict:
        endpoint = self.get_endpoint(endpoint_id)
        if endpoint is None:
            raise ValueError(f"unknown endpoint {endpoint_id}")
        if endpoint.get("status") != "focused":
            raise ValueError(f"endpoint {endpoint_id} must be focused before confirming its checks")
        endpoint["checks_adjusted"] = True
        # The first check's command-log window opens once the checks are decided.
        endpoint["check_window_start"] = _now()
        return endpoint

    def adjust_endpoint_checks(self, endpoint_id: str, decisions: list[dict], agent: dict | None = None) -> dict:
        """Decide, for EVERY check assigned to a focused endpoint, whether it will
        be tested here (run=True) or does not apply (run=False + reason), then
        confirm the adjustment. All-or-nothing: every decision is validated
        before anything is written. A 'does not apply' decision marks the check
        'not applicable' with the reason as its observation; a 'run' decision
        reverts an earlier 'not applicable' back to pending."""
        endpoint = self.get_endpoint(endpoint_id)
        if endpoint is None:
            raise ValueError(f"unknown endpoint {endpoint_id}")
        if endpoint.get("status") != "focused":
            raise ValueError(f"endpoint {endpoint_id} must be focused before adjusting its checks")
        assigned = list(endpoint.get("checks", []))
        titles = {c["id"]: c.get("title", c["id"]) for c in self.checklist}
        by_id: dict[str, dict] = {}
        for i, d in enumerate(decisions or []):
            cid = str(d.get("check_id") or "").strip()
            where = f"decisions[{i}]"
            if not cid:
                raise ValueError(f"{where}.check_id is empty")
            if cid in by_id:
                raise ValueError(f"{where}: check {cid} has more than one decision — give exactly one per check")
            if cid not in assigned:
                raise ValueError(
                    f"{where}: check {cid} is not assigned to endpoint {endpoint_id} "
                    f"(assigned: {', '.join(assigned) or 'none'})"
                )
            reason = " ".join(str(d.get("reason") or "").split())
            if not d.get("run") and not reason:
                raise ValueError(
                    f"{where}: check {cid} ({titles.get(cid, cid)}) is run=false without a reason — "
                    "say why it does not apply to THIS endpoint"
                )
            by_id[cid] = {"run": bool(d.get("run")), "reason": reason}
        missing = [cid for cid in assigned if cid not in by_id]
        if missing:
            listed = ", ".join(f"{cid} ({titles.get(cid, cid)})" for cid in missing[:10])
            more = f" + {len(missing) - 10} more" if len(missing) > 10 else ""
            raise ValueError(
                f"no decision for {len(missing)} assigned check(s): {listed}{more}. "
                "Decide every assigned check: run=true, or run=false with a reason."
            )
        # Build every write first so a too-long observation fails before anything changes.
        writes = []
        for cid in assigned:
            d = by_id[cid]
            item = self._get_check(cid)
            r = self._get_or_init_result(item, endpoint_id)
            if not d["run"]:
                existing = (r.get("observations") or "").strip()
                note = f"Not applicable: {d['reason']}"
                obs = note if not existing else (existing if note in existing else f"{existing}\n\n{note}")
                _validate_observations(obs, field=f"check {cid} observations")
                writes.append((cid, "not applicable", obs))
            elif r.get("status") == "not applicable":
                writes.append((cid, "pending", None))
        for cid, status, obs in writes:
            self.update_check(cid, status=status, observations=obs, endpoint_id=endpoint_id, agent=agent)
        return self.confirm_endpoint_checks_adjusted(endpoint_id)

    def validate_endpoint_check_log(self, endpoint_id: str, entries: list[dict]) -> list[dict]:
        """Validate the command log sent with a per-endpoint check result. Same
        entry rules as a workflow step's log, plus a time window: every command
        must have run after the previous check on this endpoint was recorded
        (or after the endpoint's checks were adjusted), so commands run for one
        check can't be reused as proof for another. Writes nothing."""
        endpoint = self.get_endpoint(endpoint_id)
        if endpoint is None:
            raise ValueError(f"unknown endpoint {endpoint_id}")
        for i, e in enumerate(entries or []):
            if (e.get("script") or {}).get("sha256"):
                raise ValueError(
                    f"command_log[{i}].script: per-endpoint checks take the script inline as `source`, "
                    "not by sha256 (script uploads belong to workflow steps)"
                )
        log = self.validate_command_log(entries)
        start = endpoint.get("check_window_start") or endpoint.get("focused_at")
        now = _now()

        def _iso(epoch: int) -> str:
            return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")

        for i, e in enumerate(log):
            ts = datetime.fromisoformat(e["ts"].replace("Z", "+00:00")).timestamp()
            if start and ts < start - CHECK_LOG_SKEW_SECONDS:
                raise ValueError(
                    f"command_log entry '{e['title']}' ran at {e['ts']}, before this check's window opened "
                    f"({_iso(start)}: when the previous check on this endpoint was recorded, or its checks "
                    "were adjusted). Commands run for another check don't count as proof for this one — "
                    "run what this check needs now and log those commands."
                )
            if ts > now + CHECK_LOG_SKEW_SECONDS:
                raise ValueError(
                    f"command_log entry '{e['title']}' has ts {e['ts']}, which is in the future "
                    f"(server time {_iso(now)}). Record the real UTC time when you run each command."
                )
        return log

    def record_endpoint_check_log(
        self, check_id: str, endpoint_id: str, entries: list[dict], agent: dict | None = None,
    ) -> None:
        """Append validated entries to a per-endpoint check result's command log
        and open the next check's window. The log is history: it survives
        re-runs, and each entry records the run it belongs to and who logged it."""
        endpoint = self.get_endpoint(endpoint_id)
        if endpoint is None:
            raise ValueError(f"unknown endpoint {endpoint_id}")
        item = self._get_check(check_id)
        r = self._get_or_init_result(item, endpoint_id)
        run = int(endpoint.get("runs_completed", 0) or 0) + 1
        log = r.setdefault("command_log", [])
        for e in entries:
            log.append({**e, "run": run, "agent": agent})
        log.sort(key=lambda x: x.get("ts") or "")
        endpoint["check_window_start"] = _now()

    def _endpoint_check_progress(self, endpoint: dict) -> list[dict]:
        links = self.checklist_links_for_endpoint(endpoint["id"])
        by_id = {link["check_id"]: link for link in links}
        return [by_id[cid] for cid in endpoint.get("checks", []) if cid in by_id]

    def next_endpoint_check(self, endpoint: dict) -> dict | None:
        if not endpoint.get("checks_adjusted", False):
            return None
        for link in self._endpoint_check_progress(endpoint):
            if link.get("status", "pending") == "pending":
                return link
        return None

    def _endpoint_testing_view(self, endpoint: dict) -> dict:
        checks = self._endpoint_check_progress(endpoint)
        done = sum(1 for c in checks if c.get("status", "pending") != "pending")
        return {
            "endpoint": endpoint,
            "checks_adjusted": endpoint.get("checks_adjusted", False),
            "next_check": self.next_endpoint_check(endpoint),
            "checks": checks,
            "done_count": done,
            "pending_count": len(checks) - done,
        }

    def focused_endpoints_workflow(self) -> dict:
        return {
            "focused": [self._endpoint_testing_view(a) for a in self.focused_endpoints()],
            "candidates": self.endpoint_testing_candidates(),
        }

    def completed_endpoint_check_count(self) -> int:
        """How many per-endpoint check results, summed across every endpoint,
        have moved off 'pending'. Any settled status counts as done — the same
        rule the endpoint testing view uses for its per-endpoint progress."""
        done = 0
        for endpoint in self.endpoints:
            for link in self._endpoint_check_progress(endpoint):
                if link.get("status", "pending") != "pending":
                    done += 1
        return done

    def _unfinished_endpoint_checks(self, endpoint: dict) -> list[dict]:
        return [c for c in self._endpoint_check_progress(endpoint) if c.get("status", "pending") == "pending"]

    def set_endpoint_status(self, endpoint_id: str, status: str, agent: dict | None = None) -> dict:
        endpoint = next((a for a in self.endpoints if a["id"] == endpoint_id), None)
        if endpoint is None:
            raise ValueError(f"unknown endpoint {endpoint_id}")
        if status not in ENDPOINT_STATUSES:
            raise ValueError(f"bad endpoint status {status}")
        prev = endpoint.get("status", "todo")
        if status == prev:
            return endpoint
        if status not in ENDPOINT_TRANSITIONS.get(prev, set()):
            if status == "out-of-scope":
                hint = (
                    "Reopen it first (tested → todo) if you really need to retest it."
                    if prev == "tested"
                    else "Unfocus it back to todo first if you meant to exclude it."
                )
                raise ValueError(
                    f"⚠ ILLEGAL TRANSITION — {prev} → out-of-scope is not allowed. "
                    "'out-of-scope' means the endpoint was deliberately excluded and never "
                    f"tested, so it can only be set from 'todo'. This endpoint is '{prev}'. {hint}"
                )
            raise ValueError(f"illegal endpoint transition: {prev} → {status}")
        if status == "focused":
            return self.focus_endpoint(endpoint_id, agent=agent)
        if status == "tested":
            if not (endpoint.get("observations") or "").strip():
                raise ValueError(
                    f"endpoint {endpoint_id} needs an observation before it can be marked tested: "
                    f"record what you tested and what you saw "
                    f"(PUT /api/v1/endpoint/{endpoint_id} with {{\"observations\": ...}}), then set status."
                )
            if not endpoint.get("checks_adjusted", False):
                raise ValueError(f"endpoint {endpoint_id} checks must be adjusted before it can be marked tested")
            unfinished = self._unfinished_endpoint_checks(endpoint)
            if unfinished:
                titles = ", ".join(c["title"] for c in unfinished[:5])
                more = f" + {len(unfinished) - 5} more" if len(unfinished) > 5 else ""
                raise ValueError(f"endpoint {endpoint_id} still has pending checks ({titles}{more})")
        if status == "tested":
            # Runs gate: when the endpoint is configured to be tested again, reset
            # it to todo for another run — per-endpoint checks back to pending,
            # checks re-adjusted, observations kept — instead of tested. Runs after
            # the tested guards above, so an unfinishable endpoint errors first.
            rtarget = _normalize_runs(endpoint.get("runs"))
            rcompleted = int(endpoint.get("runs_completed", 0) or 0)
            if _runs_should_loop(rtarget, rcompleted):
                endpoint["runs_completed"] = rcompleted + 1
                endpoint.pop("focused_by", None)
                endpoint.pop("done_by", None)
                self._reset_endpoint_checks_for_rerun(endpoint)
                endpoint["checks_adjusted"] = False
                self._set_endpoint_status(endpoint, "todo")
                raise RunAgainError(
                    _runs_message(
                        "endpoint",
                        f"Endpoint '{endpoint.get('name', endpoint_id)}'",
                        rcompleted + 2, rtarget,
                    ),
                    runs_completed=rcompleted + 1, target=rtarget,
                )
            # Final testing run settling (no loop): count this run too, so a
            # multi-run endpoint's run meter reads target/target, not one short.
            if rtarget != 1:
                endpoint["runs_completed"] = rcompleted + 1
            endpoint.pop("focused_by", None)
            if agent is not None:
                endpoint["done_by"] = agent
        if status == "todo" and prev == "tested":
            # Reopen: drop the tested stamp so the endpoint leaves the
            # "recently tested" list and reads as genuinely un-tested again,
            # and clear the stale attribution tags.
            endpoint.pop("tested_at", None)
            endpoint.pop("done_by", None)
            endpoint.pop("focused_by", None)
        if status == "out-of-scope":
            endpoint.pop("focused_by", None)
        self._set_endpoint_status(endpoint, status)
        return endpoint

    def _reset_endpoint_checks_for_rerun(self, endpoint: dict) -> None:
        """Send this endpoint's assigned per-endpoint check results back to
        pending for another testing run, keeping their observations/evidence."""
        assigned = set(endpoint.get("checks", []))
        for item in self.checklist:
            if item.get("scope") != "per_endpoint" or item["id"] not in assigned:
                continue
            r = (item.get("results") or {}).get(endpoint["id"])
            if r:
                r["status"] = "pending"
                r["ts"] = _now()

    def reset_endpoint(self, endpoint_id: str) -> dict:
        """Purge one endpoint back to a fresh 'todo' so it can be tested again
        from scratch — from any status, at any point in the workflow. Clears its
        observations, tested stamp, focus/attribution and check-adjustment, resets
        the run meter, and empties every per-endpoint check result assigned to it
        (status, observations, evidence). Unlike _reset_endpoint_checks_for_rerun
        (the runs-gate loop, which keeps observations) this is a full wipe."""
        endpoint = self.get_endpoint(endpoint_id)
        if endpoint is None:
            raise ValueError(f"unknown endpoint {endpoint_id}")
        assigned = set(endpoint.get("checks", []))
        for item in self.checklist:
            if item.get("scope") != "per_endpoint" or item["id"] not in assigned:
                continue
            results = item.get("results")
            if results and endpoint_id in results:
                results[endpoint_id] = self._empty_result()
        self.forget_leads(endpoint_id=endpoint_id)
        endpoint["observations"] = ""
        endpoint["checks_adjusted"] = False
        endpoint["runs_completed"] = 0
        endpoint.pop("focused_by", None)
        endpoint.pop("done_by", None)
        endpoint.pop("tested_at", None)
        self._set_endpoint_status(endpoint, "todo")
        return endpoint

    def endpoint_runs(self, endpoint_id: str) -> "int | str":
        """How many times this endpoint should be tested before it settles —
        a positive int or 'indefinite' (1 = once). Set per-endpoint by the operator."""
        endpoint = self.get_endpoint(endpoint_id)
        if endpoint is None:
            raise ValueError(f"unknown endpoint {endpoint_id}")
        return _normalize_runs(endpoint.get("runs"))

    def set_endpoint_runs(self, endpoint_id: str, value) -> dict:
        """Operator: set how many times this endpoint runs before it can be marked
        tested for good."""
        endpoint = self.get_endpoint(endpoint_id)
        if endpoint is None:
            raise ValueError(f"unknown endpoint {endpoint_id}")
        endpoint["runs"] = _normalize_runs(value)
        return endpoint

    def set_try_harder_endpoints(self, enabled: bool) -> None:
        """The endpoints page's 'Try harder' switch. Turning it on adds one run
        (+1) to every endpoint; turning it off removes one (floored at 1).
        'indefinite' counts are left untouched. New endpoints added while it is on
        start at runs=2 (see add_endpoint). Scoped to endpoints only."""
        enabled = bool(enabled)
        if enabled == self.try_harder_endpoints:
            return
        delta = 1 if enabled else -1
        for endpoint in self.endpoints:
            endpoint["runs"] = _bump_runs(endpoint.get("runs"), delta)
        self.data["try_harder_endpoints"] = enabled

    def update_endpoint_checks(self, endpoint_id: str, check_ids: list[str]) -> dict:
        endpoint = next((a for a in self.endpoints if a["id"] == endpoint_id), None)
        if endpoint is None:
            raise ValueError(f"unknown endpoint {endpoint_id}")
        valid = set(self._per_endpoint_check_ids())
        seen: set[str] = set()
        kept: list[str] = []
        for cid in check_ids:
            if cid in valid and cid not in seen:
                kept.append(cid)
                seen.add(cid)
        for cid in set(endpoint["checks"]) - seen:
            self.forget_leads(check_id=cid, endpoint_id=endpoint_id)
        endpoint["checks"] = kept
        endpoint["checks_adjusted"] = False
        return endpoint

    def assign_endpoint_check(self, endpoint_id: str, check_id: str) -> dict:
        endpoint = next((a for a in self.endpoints if a["id"] == endpoint_id), None)
        if endpoint is None:
            raise ValueError(f"unknown endpoint {endpoint_id}")
        if check_id not in self._per_endpoint_check_ids():
            raise ValueError(f"{check_id} is not a per-endpoint check")
        if check_id not in endpoint["checks"]:
            endpoint["checks"].append(check_id)
            endpoint["checks_adjusted"] = False
        return endpoint

    def get_endpoint(self, endpoint_id: str) -> dict | None:
        return next((a for a in self.endpoints if a["id"] == endpoint_id), None)

    def remove_endpoint(self, endpoint_id: str) -> bool:
        before = len(self.endpoints)
        self.forget_leads(endpoint_id=endpoint_id)
        self.data["endpoints"] = [a for a in self.endpoints if a["id"] != endpoint_id]
        for item in self.checklist:
            if item["scope"] == "per_endpoint":
                item.get("results", {}).pop(endpoint_id, None)
        return len(self.endpoints) < before

    def add_feature_group(self, name: str) -> dict:
        name = (name or "").strip()
        if not name:
            raise ValueError("feature group name is required")
        group = {"id": uuid.uuid4().hex[:8], "name": name}
        self.feature_groups.append(group)
        return group

    def remove_feature_group(self, group_id: str) -> bool:
        before = len(self.feature_groups)
        self.data["feature_groups"] = [g for g in self.feature_groups if g["id"] != group_id]
        if len(self.feature_groups) == before:
            return False
        for endpoint in self.endpoints:
            if endpoint.get("feature_group") == group_id:
                endpoint["feature_group"] = ""
        return True

    def set_endpoint_feature_group(self, endpoint_id: str, group_id: str | None) -> dict:
        endpoint = next((a for a in self.endpoints if a["id"] == endpoint_id), None)
        if endpoint is None:
            raise ValueError(f"unknown endpoint {endpoint_id}")
        gid = (group_id or "").strip()
        if gid and not any(g["id"] == gid for g in self.feature_groups):
            raise ValueError(f"unknown feature group {gid}")
        endpoint["feature_group"] = gid
        return endpoint

    def _ensure_endpoint_results(self, endpoint_id: str):
        for item in self.checklist:
            if item["scope"] == "per_endpoint":
                item.setdefault("results", {})
                item["results"].setdefault(endpoint_id, self._empty_result())

    def checklist_links_for_endpoint(self, endpoint_id: str) -> list[dict]:
        endpoint = next((a for a in self.endpoints if a["id"] == endpoint_id), None)
        assigned = set(endpoint.get("checks", [])) if endpoint else set()
        links = []
        for item in self.checklist:
            if item["scope"] != "per_endpoint":
                continue
            if item["id"] not in assigned:
                continue
            r = item.get("results", {}).get(endpoint_id) or self._empty_result()
            links.append({
                "check_id": item["id"],
                "title": item["title"],
                "phase": item.get("phase", "checklist"),
                "category": item.get("category", "uncategorized"),
                "category_name": item.get("category_name", "Uncategorized"),
                "status": r.get("status", "pending"),
                "observations": r.get("observations", ""),
            })
        return links

    def endpoint_status_counts(self) -> dict:
        counts = {"todo": 0, "focused": 0, "tested": 0, "out-of-scope": 0, "total": 0}
        for endpoint in self.endpoints:
            status = endpoint.get("status", "todo")
            if status not in counts:
                status = "todo"
            counts[status] += 1
            counts["total"] += 1
        return counts

    def endpoint_testing_ready(self) -> dict:
        counts = self.endpoint_status_counts()
        blocking = counts["todo"] + counts["focused"]
        return {
            "ready": blocking == 0,
            "blocking": blocking,
            "counts": counts,
            "message": (
                "all endpoints are tested or out-of-scope"
                if blocking == 0
                else f"{counts['todo']} endpoint(s) still todo, {counts['focused']} still focused"
            ),
        }

    def all_endpoints_unassigned(self) -> bool:
        if not self.endpoints:
            return False
        valid_groups = {g["id"] for g in self.feature_groups}
        return all(not a.get("feature_group") or a.get("feature_group") not in valid_groups for a in self.endpoints)
