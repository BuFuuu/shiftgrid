"""Request/response models for the deepdive API (Api/routers/deepdives.py)."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from .schemas import CommandLogEntry, NextAction, NotesEditFields, StrictRequest

DeepdiveStatus = Literal["suggested", "active", "complete", "abandoned", "dismissed"]
IntentStatus = Literal["open", "focused", "explored", "dropped"]


class CreateDeepdiveRequest(StrictRequest):
    title: str = Field(description="Short name of the lead, e.g. 'SQL injection to admin login'.")
    goal: str = Field(description="What reaching the end means, concretely enough to prove with facts.")
    origin: str = Field("", description="Where we start: what is already known (finding, check result, fact).")
    endpoint_ids: list[str] = Field(default_factory=list, description="Endpoints this deepdive is about.")
    max_intents: int | None = Field(None, description="Intent budget (default 25, max 100; at most 5 if the project keeps deepdives short).")


class SuggestDeepdiveRequest(StrictRequest):
    title: str
    goal: str
    why: str = Field(description="Why this lead is worth a deepdive — what you saw.")
    origin: str = ""
    endpoint_ids: list[str] = Field(default_factory=list)


class CloseDeepdiveRequest(StrictRequest):
    reason: str = Field(description="Why it is dismissed / abandoned.")


class SetMaxIntentsRequest(StrictRequest):
    max_intents: int = Field(description="New intent budget (1–100, not below what the deepdive already uses).")


class FocusReasonRequest(StrictRequest):
    take_over: bool = Field(False, description="Take the Reason task from the agent holding it.")


class NewIntent(StrictRequest):
    title: str = Field(description="The direction to explore, as one short instruction (max 25 words).")
    from_facts: list[str] = Field(
        default_factory=list,
        description="Fact ids this intent grows from (e.g. ['f2']); empty = from the origin.",
    )
    endpoint_ids: list[str] = Field(default_factory=list)


class CompleteDeepdive(StrictRequest):
    proof_fact_ids: list[str] = Field(description="The facts that prove the goal.")
    outcome: str = Field(description="What was proven, in a few sentences.")


class ReasonRequest(StrictRequest):
    plan: str | None = Field(None, description="Replace the deepdive's short plan (max 200 words); omit to keep it.")
    intents: list[NewIntent] = Field(default_factory=list, description="New intents to explore.")
    drop_intents: list[str] = Field(default_factory=list, description="Open intents that are no longer worth it.")
    complete: CompleteDeepdive | None = Field(None, description="Set when the goal is proven.")


class RecordFactRequest(NotesEditFields):
    text: str = Field(description="What exploring this intent found: one confirmed observation (max 200 words).")
    endpoint_ids: list[str] = Field(default_factory=list, description="Endpoints the fact is about.")
    replaces: str | None = Field(None, description="Fact id this fact replaces, when that one is no longer true.")
    command_log: list[CommandLogEntry] = Field(
        default_factory=list,
        description="Commands you ran for this intent (same shape as for steps). Scripts go in as `source`.",
    )


class DeepdiveIntent(BaseModel):
    id: str
    kind: str
    title: str
    from_facts: list[str] = Field(default_factory=list)
    endpoint_ids: list[str] = Field(default_factory=list)
    status: IntentStatus
    fact_id: str | None = None
    focused_by: dict[str, Any] | None = None
    explored_by: dict[str, Any] | None = None
    created_by: dict[str, Any] | None = None


class DeepdiveFact(BaseModel):
    id: str
    text: str
    from_intent: str | None = None
    endpoint_ids: list[str] = Field(default_factory=list)
    replaces: str | None = None
    replaced_by: str | None = None
    created_by: dict[str, Any] | None = None
    created_at: int | None = None
    command_count: int = Field(0, description="Commands logged with this fact (the log itself is shown in the UI).")


class DeepdiveSummary(BaseModel):
    id: str
    title: str
    goal: str
    status: DeepdiveStatus
    needs_reasoning: bool
    reason_focused_by: dict[str, Any] | None = None
    intents: dict[str, int] = Field(description="Intent count per status.")
    fact_count: int
    max_intents: int


class DeepdiveDetail(DeepdiveSummary):
    origin: str = ""
    why: str = ""
    plan: str = ""
    endpoint_ids: list[str] = Field(default_factory=list)
    outcome: str | None = None
    proof_fact_ids: list[str] = Field(default_factory=list)
    intent_list: list[DeepdiveIntent] = Field(description="Every intent, oldest first.")
    fact_list: list[DeepdiveFact] = Field(description="Every fact, oldest first.")
    next: NextAction
