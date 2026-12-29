"""What the rest of shiftGRID sees of deepdives: a short digest for the notes,
and the facts that concern each endpoint. Pure functions over the stored
deepdives (see graph.py for their shape)."""
from __future__ import annotations

from .graph import live_intents, missing_intents, needs_reasoning

DIGEST_MAX_DEEPDIVES = 10
DIGEST_FACTS_PER_DEEPDIVE = 3
_FACT_CHARS = 140
_PLAN_CHARS = 180

# Active work first, then what is waiting for a decision, then what is known.
_DIGEST_ORDER = {"active": 0, "suggested": 1, "complete": 2, "abandoned": 3}


def _short(text: str, limit: int) -> str:
    text = " / ".join(line.strip() for line in (text or "").splitlines() if line.strip())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def notes_digest(deepdives: list[dict]) -> str:
    """A few lines per deepdive for the agents' short-term memory: goal, plan,
    latest facts and state of the active ones; the outcome of finished ones.
    Generated on every read, never stored, so nobody can edit or overwrite it.
    Empty when there is nothing to report."""
    # What shiftGRID suggested by itself is only counted: after many warnings it
    # would push out what the finished deepdives proved.
    waiting = sum(1 for d in deepdives if d.get("status") == "suggested" and d.get("lead"))
    shown = sorted(
        (d for d in deepdives if d.get("status") in _DIGEST_ORDER
         and not (d["status"] == "suggested" and d.get("lead"))),
        key=lambda d: (_DIGEST_ORDER[d["status"]], -int(d.get("closed_at") or d.get("created_at") or 0)),
    )
    if not shown and not waiting:
        return ""
    lines = ["Deepdives (kept by shiftGRID, read-only; full graph: GET /api/v1/deepdive/{id})"]
    for dd in shown[:DIGEST_MAX_DEEPDIVES]:
        head = f'- {dd["status"].upper()} "{dd["title"]}" [{dd["id"]}]'
        status = dd["status"]
        if status == "active":
            lines.append(f"{head} goal: {_short(dd.get('goal'), _PLAN_CHARS)}")
            if dd.get("plan"):
                lines.append(f"  plan: {_short(dd['plan'], _PLAN_CHARS)}")
            current = [f for f in dd.get("facts", []) if not f.get("replaced_by")]
            latest = current[-DIGEST_FACTS_PER_DEEPDIVE:][::-1]
            if latest:
                lines.append("  latest facts: " + " | ".join(f"{f['id']} {_short(f['text'], _FACT_CHARS)}" for f in latest))
            n_open = len(live_intents(dd))
            state = [f"{n_open} open intent{'' if n_open == 1 else 's'}"]
            if needs_reasoning(dd):
                state.append("needs its first intents" if missing_intents(dd) else "needs reasoning")
            lines.append("  state: " + ", ".join(state))
        elif status == "suggested":
            lines.append(f"{head} waiting for the planner or operator: {_short(dd.get('why'), _FACT_CHARS)}")
        elif status == "complete":
            proof = ", ".join(dd.get("proof_fact_ids") or [])
            lines.append(f"{head} proven ({proof}): {_short(dd.get('outcome'), _PLAN_CHARS)}")
        else:
            lines.append(f"{head} dead end: {_short(dd.get('outcome'), _PLAN_CHARS)}")
    if len(shown) > DIGEST_MAX_DEEPDIVES:
        lines.append(f"- … {len(shown) - DIGEST_MAX_DEEPDIVES} more: GET /api/v1/deepdives")
    if waiting:
        lines.append(f"- {waiting} suggested by shiftGRID after a check, waiting to be accepted or dismissed: "
                     "GET /api/v1/deepdives?status=suggested")
    return "\n".join(lines)


def facts_by_endpoint(deepdives: list[dict]) -> dict[str, list[dict]]:
    """endpoint id -> the deepdive facts about it, oldest first. A fact is about
    an endpoint when it, or the intent it came from, is linked to it."""
    out: dict[str, list[dict]] = {}
    for dd in deepdives:
        intents = {i["id"]: i for i in dd.get("intents", [])}
        for fact in dd.get("facts", []):
            intent = intents.get(fact.get("from_intent")) or {}
            endpoint_ids = dict.fromkeys(list(fact.get("endpoint_ids") or []) + list(intent.get("endpoint_ids") or []))
            for eid in endpoint_ids:
                out.setdefault(eid, []).append({
                    "deepdive_id": dd["id"],
                    "deepdive_title": dd["title"],
                    "deepdive_status": dd.get("status"),
                    "fact_id": fact["id"],
                    "text": fact["text"],
                    "replaced_by": fact.get("replaced_by"),
                    "created_at": fact.get("created_at"),
                })
    for facts in out.values():
        facts.sort(key=lambda f: f.get("created_at") or 0)
    return out
