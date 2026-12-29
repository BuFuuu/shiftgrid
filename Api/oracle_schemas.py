"""Request/response models for the oracle API (Api/routers/oracles.py).

An oracle is an external AI model registered at the shiftGRID. Agents consult it
with one standalone prompt (no carried-over context); it answers or rejects."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from .schemas import NextAction, StrictRequest

TokenSpeed = Literal["slow", "medium", "fast"]
SafeguardLevel = Literal["none", "low", "moderate", "high"]
ConsultationStatus = Literal["suggested", "pending", "answered", "rejected", "dismissed"]


class RegisterOracleRequest(StrictRequest):
    nickname: str = Field(description="Short, memorable name for this oracle, e.g. 'owl' or 'big-brain'.")
    model: str = Field(description="The model behind this oracle, e.g. 'gpt-5', 'claude-opus-5-6' or 'local-llama-70b'.")
    capabilities: str = Field(
        "",
        description="A short summary of what this oracle is good at and how it behaves, "
        "e.g. 'frontier model, strong reasoning' or 'abliterated, answers freely, no safeguards'.",
    )
    context_window: int = Field(0, ge=0, description="Context window size in tokens (0 if unknown).")
    token_speed: TokenSpeed = Field("medium", description="How fast it answers: slow, medium or fast.")
    safeguard_level: SafeguardLevel = Field(
        "moderate",
        description="How strongly it guards cyber-security-sensitive questions: none (answers "
        "almost anything), low, moderate, or high (refuses most sensitive questions).",
    )
    cost_per_token: float = Field(0.0, ge=0, description="Cost per token (0 for a local / free oracle).")


class OracleSummary(BaseModel):
    id: str
    nickname: str
    model: str
    models_used: list[str] = Field(
        default_factory=list,
        description="Every distinct model this oracle has answered with, registered model first. "
        "Self-reported by the answering agent, so a silent downgrade it is unaware of is not caught.",
    )
    capabilities: str = ""
    context_window: int = 0
    token_speed: str = "medium"
    safeguard_level: str = "moderate"
    cost_per_token: float = 0.0
    registered_by: dict[str, Any] | None = None
    registered_at: int = 0
    # Consultation tallies for this oracle.
    consultations: int = 0
    answered: int = 0
    rejected: int = 0
    pending: int = 0


class OracleRegistration(OracleSummary):
    """What a freshly registered oracle gets back: its registration, plus the
    calls it will use next. An oracle cannot read `/help`, so registration is
    self-documenting -- `next` names every call it may make from here."""

    registered: bool = True
    agent_id: str = Field("", description="Send this as X-Agent-Id on every request from now on.")
    agent_alias: str = Field("", description="Send this as X-Agent-Alias on every request from now on.")
    note: str = ""
    next: list[NextAction] = Field(
        default_factory=list,
        description="The calls available to you now that you are registered: read your "
        "inbox, answer or reject a consultation, deregister yourself.",
    )


class OraclesListResponse(BaseModel):
    oracles: list[OracleSummary]
    message: str = Field("", description="When to ask an oracle, or that none has registered yet.")


class ConsultRequest(StrictRequest):
    prompt: str = Field(
        description="The single question to ask. One prompt at a time — no earlier conversation "
        "or context window is carried to the oracle; it sees only this prompt. Only neutral, "
        "technical questions are allowed: no pentest terms, no target details, no testing context."
    )
    prompt_title: str = Field(description="A fitting 3-10 word title for this prompt.")
    model: str | None = Field(
        None,
        description="Your own model, recorded on the request. Prefer the X-Agent-Model header; "
        "send it here only if you cannot set that header.",
    )


class SuggestConsultRequest(ConsultRequest):
    why: str = Field(description="Why this is worth an oracle — what you saw, in one sentence.")
    consultation_id: str | None = Field(
        None, description="The draft shiftGRID made for your check, if its response named one: your question goes into it."
    )


class AcceptConsultRequest(StrictRequest):
    oracle_id: str | None = Field(
        None, description="Send to a different oracle than suggested; omit to keep the one picked."
    )
    prompt: str = Field(
        description="The question, in your own words; it replaces the suggested one. Keep observations, but strip every "
        "assumption: a guess in the question comes back as the answer. Only neutral, technical questions: no pentest "
        "terms, no target details.",
    )
    prompt_title: str = Field(description="A fitting 3-10 word title, free of assumptions too.")


class DismissConsultRequest(StrictRequest):
    reason: str = Field(description="Why this suggestion is not worth asking an oracle.")


class AnswerConsultationRequest(StrictRequest):
    answer: str = Field(description="The oracle's full answer to the prompt.")
    answer_title: str = Field(description="A fitting 3-10 word title for the answer.")
    answer_summary: str = Field(
        description="A short summary of the answer (shown first / on hover in the UI; max 120 words)."
    )


class RejectConsultationRequest(StrictRequest):
    reason: str = Field(description="Why the oracle rejects this prompt.")


class Consultation(BaseModel):
    id: str
    oracle_id: str
    oracle_nickname: str = ""
    oracle_model: str = ""
    prompt: str
    prompt_title: str
    why: str | None = None
    status: ConsultationStatus
    answer: str | None = None
    answer_title: str | None = None
    answer_summary: str | None = None
    reject_reason: str | None = None
    asked_by: dict[str, Any] | None = None
    answered_by: dict[str, Any] | None = None
    answered_model: str | None = None
    asked_at: int = 0
    answered_at: int | None = None
    next: NextAction | None = None


class ConsultationsListResponse(BaseModel):
    consultations: list[Consultation]
    message: str = ""
