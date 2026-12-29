from __future__ import annotations

from ._shared import *  # noqa: F401,F403

# An oracle is another AI model that has registered itself at the shiftGRID so
# agents can consult it: ask one standalone question and get one answer back.
# shiftGRID is only the platform — it stores the registry and the prompt/answer
# log and never contacts an oracle itself. Zero oracles is a valid state; agents
# that try to consult then get a clear "no oracle registered" error.
#
# A consultation carries NO context window: each is a single prompt with no
# earlier exchange attached, so an oracle sees only the one question. An oracle
# may answer or reject. Every prompt and every answer needs a fitting 3-10 word
# title; an answer also needs a short summary (shown on hover in the UI).

ORACLE_TOKEN_SPEEDS = ("slow", "medium", "fast")
# How strongly an oracle guards cyber-security-sensitive questions. 'none' is an
# open oracle that rejects little; 'high' refuses most sensitive questions.
ORACLE_SAFEGUARD_LEVELS = ("none", "low", "moderate", "high")
CONSULTATION_STATUSES = ("suggested", "pending", "answered", "rejected", "dismissed")

TITLE_MIN_WORDS = 3
TITLE_MAX_WORDS = 10
ANSWER_SUMMARY_MAX_WORDS = 120


def _word_count(text: str | None) -> int:
    return len((text or "").split())


def _validate_title(text: str | None, field: str) -> None:
    n = _word_count(text)
    if n < TITLE_MIN_WORDS or n > TITLE_MAX_WORDS:
        raise ValueError(
            f"{field} must be {TITLE_MIN_WORDS}-{TITLE_MAX_WORDS} words (got {n}): "
            "a short, fitting title for it."
        )


class OraclesMixin:
    @property
    def oracles(self) -> list[dict]:
        return self.data.setdefault("oracles", [])

    @property
    def consultations(self) -> list[dict]:
        return self.data.setdefault("consultations", [])

    def get_oracle(self, oracle_id: str) -> dict | None:
        return next((o for o in self.oracles if o["id"] == oracle_id), None)

    def get_consultation(self, consultation_id: str) -> dict | None:
        return next((c for c in self.consultations if c["id"] == consultation_id), None)

    def oracle_consultations(self, oracle_id: str) -> list[dict]:
        return [c for c in self.consultations if c["oracle_id"] == oracle_id]

    def oracle_models_used(self, oracle_id: str) -> list[str]:
        """Every distinct model this oracle has actually answered with, plus the
        model it registered as — order: registered first, then newly seen. The
        answering model is self-reported by the agent on each answer, so a silent
        downgrade it is unaware of cannot be caught here."""
        oracle = self.get_oracle(oracle_id)
        used: list[str] = []
        if oracle and (oracle.get("model") or "").strip():
            used.append(oracle["model"].strip())
        for c in self.oracle_consultations(oracle_id):
            m = (c.get("answered_model") or "").strip()
            # A UI answer by the operator is a manual stand-in, not a model.
            if m and m != "operator (web UI)" and m not in used:
                used.append(m)
        return used

    # ---- registry ----

    def register_oracle(
        self,
        nickname: str,
        model: str,
        *,
        capabilities: str = "",
        context_window: int = 0,
        token_speed: str = "medium",
        safeguard_level: str = "moderate",
        cost_per_token: float = 0.0,
        registered_by: dict | None = None,
    ) -> dict:
        nickname = (nickname or "").strip()
        model = (model or "").strip()
        if not nickname:
            raise ValueError("oracle nickname is required")
        if not model:
            raise ValueError("oracle model is required (the model behind this oracle)")
        token_speed = (token_speed or "medium").strip().lower()
        if token_speed not in ORACLE_TOKEN_SPEEDS:
            raise ValueError(f"token_speed must be one of: {', '.join(ORACLE_TOKEN_SPEEDS)}")
        safeguard_level = (safeguard_level or "moderate").strip().lower()
        if safeguard_level not in ORACLE_SAFEGUARD_LEVELS:
            raise ValueError(f"safeguard_level must be one of: {', '.join(ORACLE_SAFEGUARD_LEVELS)}")
        try:
            cost = float(cost_per_token)
        except (TypeError, ValueError):
            raise ValueError("cost_per_token must be a number (0 for a local/free oracle)")
        if cost < 0:
            raise ValueError("cost_per_token cannot be negative")
        try:
            ctx = int(context_window)
        except (TypeError, ValueError):
            raise ValueError("context_window must be a whole number of tokens (0 if unknown)")
        if ctx < 0:
            raise ValueError("context_window cannot be negative")
        oracle = {
            "id": uuid.uuid4().hex[:8],
            "nickname": nickname,
            "model": model,
            "capabilities": (capabilities or "").strip(),
            "context_window": ctx,
            "token_speed": token_speed,
            "safeguard_level": safeguard_level,
            "cost_per_token": cost,
            "registered_by": registered_by or {},
            "registered_at": _now(),
        }
        self.oracles.append(oracle)
        return oracle

    def remove_oracle(self, oracle_id: str) -> bool:
        before = len(self.oracles)
        self.data["oracles"] = [o for o in self.oracles if o["id"] != oracle_id]
        # Drafts without a question go to another oracle, or away with the last one.
        drafts = [c for c in self.oracle_consultations(oracle_id) if c["status"] == "suggested" and not c["prompt"]]
        if self.oracles:
            o = self.oracles[0]
            for c in drafts:
                c.update(oracle_id=o["id"], oracle_nickname=o["nickname"], oracle_model=o["model"])
        else:
            gone = {c["id"] for c in drafts}
            self.data["consultations"] = [c for c in self.consultations if c["id"] not in gone]
        return len(self.oracles) < before

    # ---- consultations ----

    def remove_consultation(self, consultation_id: str) -> bool:
        before = len(self.consultations)
        self.data["consultations"] = [c for c in self.consultations if c["id"] != consultation_id]
        return len(self.consultations) < before

    def suggest_consultation(
        self, oracle_id: str, prompt: str, prompt_title: str, why: str,
        *, asked_by: dict | None = None, draft_id: str | None = None,
    ) -> dict:
        """A worker proposes asking an oracle; the planner accepts (sends it) or
        dismisses it. Mirrors a suggested deepdive. The question must be neutral
        and technical -- the oracle knows nothing of the test. `draft_id` writes
        the question into a draft of shiftGRID's instead of adding another one."""
        oracle = self.get_oracle(oracle_id)
        if oracle is None:
            raise ValueError(f"unknown oracle {oracle_id}")
        prompt = (prompt or "").strip()
        if not prompt:
            raise ValueError("a prompt (the question to ask) is required")
        why = (why or "").strip()
        if not why:
            raise ValueError("a reason (why this is worth asking an oracle) is required")
        _validate_title(prompt_title, "prompt_title")
        draft = None
        if draft_id:
            draft = self.get_consultation(draft_id)
            if draft is None:
                raise ValueError(f"unknown consultation {draft_id}")
            if draft["status"] != "suggested" or draft["prompt"]:
                raise ValueError(f"consultation {draft_id} is no draft waiting for its question")
        consultation = self._suggested_consultation(oracle, prompt, prompt_title.strip(), why, asked_by)
        if draft is not None:
            draft.update(consultation, id=draft["id"])
            return draft
        self.consultations.append(consultation)
        return consultation

    def draft_consultation(self, topic: str, why: str, *, asked_by: dict | None = None) -> dict:
        """A suggested consultation without its question (leads.py). Whoever sends
        it writes the question and its title; until then `topic` is shown."""
        c = self._suggested_consultation(self.oracles[0], "", topic, why, asked_by)
        self.consultations.append(c)
        return c

    @staticmethod
    def _suggested_consultation(oracle: dict, prompt: str, prompt_title: str, why: str, asked_by: dict | None) -> dict:
        return {
            "id": uuid.uuid4().hex[:8],
            "oracle_id": oracle["id"],
            "oracle_nickname": oracle["nickname"],
            "oracle_model": oracle["model"],
            "prompt": prompt,
            "prompt_title": prompt_title,
            "why": why,
            "status": "suggested",
            "answer": None,
            "answer_title": None,
            "answer_summary": None,
            "reject_reason": None,
            "asked_by": asked_by or {},
            "answered_by": {},
            "answered_model": None,
            "asked_at": _now(),
            "answered_at": None,
        }

    def accept_consultation(self, consultation_id: str, *, oracle_id: str | None = None, prompt: str | None = None,
                            prompt_title: str | None = None, asked_by: dict | None = None) -> dict:
        """Send a suggested consultation to the oracle (planner): it becomes
        pending. Pass oracle_id to retarget it to a different oracle. A draft of
        shiftGRID's needs its question here: prompt and prompt_title. An agent
        always sends them (the API requires it), rephrased without assumptions;
        the operator may send a suggested question as it is. A replaced question
        stays in `suggested_as`, for the operator only."""
        c = self.get_consultation(consultation_id)
        if c is None:
            raise ValueError(f"unknown consultation {consultation_id}")
        if c["status"] != "suggested":
            raise ValueError(f"consultation {consultation_id} is {c['status']}; only a suggested one can be accepted")
        prompt, prompt_title = (prompt or "").strip(), (prompt_title or "").strip()
        if not c["prompt"] and not prompt:
            raise ValueError("this suggestion has no question yet: send it with `prompt` and `prompt_title`")
        if prompt or prompt_title:
            _validate_title(prompt_title, "prompt_title")
        oracle = self.get_oracle(oracle_id or c["oracle_id"])
        if oracle is None:
            raise ValueError(
                f"unknown oracle {oracle_id}" if oracle_id else
                f"oracle {c['oracle_id']} is no longer registered; pass oracle_id to send this to another")
        # Everything checked: apply.
        if not c["prompt"] and asked_by:
            c["asked_by"] = asked_by
        if c["prompt"] and prompt and prompt != c["prompt"]:
            c["suggested_as"] = {"prompt_title": c["prompt_title"], "prompt": c["prompt"]}
        if prompt:
            c["prompt"] = prompt
        if prompt_title:
            c["prompt_title"] = prompt_title
        c["oracle_id"], c["oracle_nickname"], c["oracle_model"] = oracle["id"], oracle["nickname"], oracle["model"]
        c["status"] = "pending"
        c["asked_at"] = _now()
        return c

    def dismiss_consultation(self, consultation_id: str, reason: str) -> dict:
        """Decline a suggested consultation (planner), with a reason."""
        c = self.get_consultation(consultation_id)
        if c is None:
            raise ValueError(f"unknown consultation {consultation_id}")
        if c["status"] != "suggested":
            raise ValueError(f"consultation {consultation_id} is {c['status']}; only a suggested one can be dismissed")
        reason = (reason or "").strip()
        if not reason:
            raise ValueError("a reason is required to dismiss a suggestion")
        c["status"] = "dismissed"
        c["reject_reason"] = reason
        c["answered_at"] = _now()
        return c

    def consult_oracle(
        self,
        oracle_id: str,
        prompt: str,
        prompt_title: str,
        *,
        asked_by: dict | None = None,
    ) -> dict:
        oracle = self.get_oracle(oracle_id)
        if oracle is None:
            raise ValueError(f"unknown oracle {oracle_id}")
        prompt = (prompt or "").strip()
        if not prompt:
            raise ValueError("a prompt (the question to ask) is required")
        _validate_title(prompt_title, "prompt_title")
        consultation = {
            "id": uuid.uuid4().hex[:8],
            "oracle_id": oracle_id,
            "oracle_nickname": oracle["nickname"],
            "oracle_model": oracle["model"],
            "prompt": prompt,
            "prompt_title": prompt_title.strip(),
            "status": "pending",
            "answer": None,
            "answer_title": None,
            "answer_summary": None,
            "reject_reason": None,
            "asked_by": asked_by or {},
            "answered_by": {},
            "answered_model": None,
            "asked_at": _now(),
            "answered_at": None,
        }
        self.consultations.append(consultation)
        return consultation

    def answer_consultation(
        self, consultation_id: str, answer: str, answer_title: str, answer_summary: str,
        *, answered_by: dict | None = None,
    ) -> dict:
        c = self.get_consultation(consultation_id)
        if c is None:
            raise ValueError(f"unknown consultation {consultation_id}")
        if c["status"] != "pending":
            raise ValueError(f"consultation {consultation_id} is already {c['status']}")
        answer = (answer or "").strip()
        if not answer:
            raise ValueError("an answer is required")
        _validate_title(answer_title, "answer_title")
        summary = (answer_summary or "").strip()
        if not summary:
            raise ValueError("an answer_summary is required")
        if _word_count(summary) > ANSWER_SUMMARY_MAX_WORDS:
            raise ValueError(
                f"answer_summary is {_word_count(summary)} words; keep it under "
                f"{ANSWER_SUMMARY_MAX_WORDS} — it is a summary, not the full answer."
            )
        answered_by = answered_by or {}
        c.update(
            status="answered",
            answer=answer,
            answer_title=answer_title.strip(),
            answer_summary=summary,
            reject_reason=None,
            answered_by=answered_by,
            answered_model=(answered_by.get("model") or "").strip() or None,
            answered_at=_now(),
        )
        return c

    def reject_consultation(self, consultation_id: str, reason: str) -> dict:
        c = self.get_consultation(consultation_id)
        if c is None:
            raise ValueError(f"unknown consultation {consultation_id}")
        if c["status"] != "pending":
            raise ValueError(f"consultation {consultation_id} is already {c['status']}")
        reason = (reason or "").strip()
        if not reason:
            raise ValueError("a reason is required to reject a consultation")
        c.update(status="rejected", reject_reason=reason, answered_at=_now())
        return c
