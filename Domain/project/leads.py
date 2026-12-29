from __future__ import annotations

from ._shared import *  # noqa: F401,F403
from ._shared import CHECK_RESULT_STATUSES, OBSERVATIONS_MAX_WORDS, _OBSERVATION_WORD_RE

# Leads: what shiftGRID itself suggests after a check's result. A warning or a
# failed check gets a suggested deepdive and, if an oracle is registered, a
# suggested consultation. They are ordinary suggestions (same pages, same accept
# and dismiss calls) that carry a `lead`: the check they came from.
#
# - One lead per check (and endpoint). Setting the result again never adds a
#   second one, and one that was dismissed stays dismissed.
# - A suggestion nobody has acted on follows its check: it takes over new
#   observations and goes away once the check is passed or not applicable.
# - shiftGRID can't write a neutral question, so its consultation is a draft
#   without a prompt. Whoever sends it writes the question.
LEAD_AGENT = {"id": "shiftgrid", "alias": "shiftGRID"}

LEAD_KINDS = ("deepdive", "consultation")
_TITLE_WORDS = 24       # under the deepdive's limit
_GOAL = {
    "warning": "Explain what is off here, then prove a weakness or rule it out.",
    "failed": "Answer the question of this check by testing it another way.",
    "vulnerable": "Show how far this weakness leads.",
}
_WHY = {
    "warning": "The check was set to warning: something is off or still open.",
    "failed": "The check could not run, so its question is still open.",
    "vulnerable": "The check found a weakness, and it is open how far it leads.",
}


def _cut(text: str, max_words: int) -> str:
    """`text`, shortened to `max_words` words as the observation limit counts them."""
    words = list(_OBSERVATION_WORD_RE.finditer(text))
    return text if len(words) <= max_words else text[: words[max_words - 1].end()].rstrip() + "…"


class LeadsMixin:
    AUTO_LEADS_MODES = ("off", "warnings", "all")

    @property
    def auto_leads(self) -> str:
        """When shiftGRID suggests leads by itself. 'off': never. 'warnings'
        (default): after a warning or failed result on a check that is not
        low-risk. 'all': low-risk checks and confirmed weaknesses too."""
        v = self.data.get("auto_leads", "warnings")
        return v if v in self.AUTO_LEADS_MODES else "warnings"

    def set_auto_leads(self, value: str) -> None:
        value = (value or "").strip()
        if value not in self.AUTO_LEADS_MODES:
            raise ValueError(f"auto_leads must be one of: {', '.join(self.AUTO_LEADS_MODES)}")
        self.data["auto_leads"] = value

    def _wants_lead(self, status: str, low_risk: bool) -> bool:
        if self.auto_leads == "all":
            return status in ("warning", "failed", "vulnerable")
        return self.auto_leads == "warnings" and status in ("warning", "failed") and not low_risk

    @staticmethod
    def _lead_in(items: list[dict], check_id: str, endpoint_id: str | None) -> dict | None:
        return next((i for i in items if (i.get("lead") or {}).get("check_id") == check_id
                     and i["lead"].get("endpoint_id") == endpoint_id), None)

    def _drop_lead(self, check_id: str, endpoint_id: str | None) -> None:
        """Take back what nobody has acted on yet."""
        def untouched(i):
            lead = i.get("lead") or {}
            return (lead.get("check_id") == check_id and lead.get("endpoint_id") == endpoint_id
                    and i["status"] == "suggested")
        self.data["deepdives"] = [d for d in self.deepdives if not untouched(d)]
        # A consultation whose question is written is somebody's work: keep it.
        self.data["consultations"] = [c for c in self.consultations if c.get("prompt") or not untouched(c)]

    def forget_leads(self, check_id: str | None = None, endpoint_id: str | None = None) -> None:
        """The check or endpoint starts from scratch or is gone: take back its open
        leads and unlink the decided ones, so that its next result is a new lead."""
        for item in [*self.deepdives, *self.consultations]:
            lead = item.get("lead")
            if lead and check_id in (None, lead["check_id"]) and lead.get("endpoint_id") == endpoint_id:
                self._drop_lead(lead["check_id"], endpoint_id)
                item.pop("lead")

    def sync_lead(self, check_id: str, endpoint_id: str | None, low_risk: bool,
                  status: str | None = None, create: tuple[str, ...] = LEAD_KINDS) -> dict:
        """Bring the lead of one check in line with its result. `status` is the
        result just given, when a multi-run check has already gone back to pending.
        `create` says what may be added; existing suggestions are always updated.
        Returns the suggestions still waiting: {"deepdive": ..., "consultation": ...}."""
        item = self._get_check(check_id)
        endpoint = self.get_endpoint(endpoint_id) if endpoint_id else None
        result = (item.get("results") or {}).get(endpoint_id or "_global") or {}
        deepdive = self._lead_in(self.deepdives, check_id, endpoint_id)
        consultation = self._lead_in(self.consultations, check_id, endpoint_id)
        status = status or result.get("status")
        if status not in CHECK_RESULT_STATUSES:
            # Taken again or waiting for its next run: the last result still counts.
            status = ((deepdive or consultation or {}).get("lead") or {}).get("status")
        if status is None or (endpoint_id and endpoint is None):
            return {}
        if not self._wants_lead(status, low_risk):
            self._drop_lead(check_id, endpoint_id)
            return {}

        lead = {"check_id": check_id, "endpoint_id": endpoint_id, "status": status}
        title = item.get("title") or check_id
        if endpoint and len(_OBSERVATION_WORD_RE.findall(f"{title} {endpoint['name']}")) < _TITLE_WORDS:
            title = f"{title} on {endpoint['name']}"
        title = _cut(title, _TITLE_WORDS)
        origin = f'Check "{item.get("title") or check_id}" ({check_id}) is {status}.'
        seen = (result.get("observations") or "").strip()
        if seen:
            origin += f"\n{seen}"
        texts = {"goal": _GOAL[status], "origin": _cut(origin, OBSERVATIONS_MAX_WORDS), "why": _WHY[status]}

        # Whoever decided for or against a deepdive on this result is not asked again.
        # A decision on another result (a weakness, now a warning) says nothing here.
        decision = result.get("deepdive_decision")
        decided = bool(decision) and decision.get("status", status) == status
        if decided and deepdive and deepdive["status"] == "suggested":
            self.data["deepdives"] = [d for d in self.deepdives if d is not deepdive]
            deepdive = None
        if deepdive is None and not decided and "deepdive" in create:
            deepdive = self.create_deepdive(
                title, texts["goal"], origin=texts["origin"], why=texts["why"], suggested=True,
                endpoint_ids=[endpoint_id] if endpoint_id else None, agent=dict(LEAD_AGENT))
            deepdive["lead"] = lead
        elif deepdive and deepdive["status"] == "suggested":
            deepdive.update(texts, lead=lead)

        why = f"{_WHY[status]} Check: {title}."
        if consultation is None and self.oracles and "consultation" in create:
            consultation = self.draft_consultation(_cut(item.get("title") or check_id, 10), why, asked_by=dict(LEAD_AGENT))
            consultation["lead"] = lead
        elif consultation and consultation["status"] == "suggested" and not consultation["prompt"]:
            consultation.update(why=why, lead=lead)
        return {name: i for name, i in (("deepdive", deepdive), ("consultation", consultation))
                if i and i["status"] == "suggested"}

    def sync_all_leads(self, low_risk: set[str], create: tuple[str, ...] = LEAD_KINDS) -> None:
        """Bring every lead in line, after the operator changed the setting or an
        oracle registered: checks that already have a result get their lead, those
        that no longer fit lose it."""
        for item in list(self.checklist):
            for key in list(item.get("results") or {}):
                self.sync_lead(item["id"], None if key == "_global" else key, item["id"] in low_risk, create=create)
