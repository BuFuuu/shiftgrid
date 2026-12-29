"""Deepdives: follow one lead in depth as a graph that grows from an origin
toward a goal.

    origin --> intent --> fact --> intent --> fact ... --> goal

An *intent* is a direction to explore (a step into the unknown); a *fact* is
what exploring one intent found (a stepping stone). Facts are never edited: a
new fact may *replace* an older one, which then stays visible as replaced.

shiftGRID derives the work from the graph's state; agents coordinate only
through it:
  - Explore: an open intent. Focus it, do the work, write back one fact.
  - Reason:  a deepdive that changed since it was last reasoned about. Read the
             graph, then add intents, drop intents, update the plan, or complete
             it (naming the facts that prove the goal). One agent at a time.
  - Bootstrap: a new deepdive starts with one intent that tries the goal directly.
             Before anything is explored, Reason adds the first other directions.

    graph.py   pure rules: ids, levels/columns for drawing, summaries
    digest.py  what the rest of shiftGRID sees: the notes digest, facts per endpoint
    mixin.py   DeepdivesMixin, the operations on a Project
"""
from .graph import (
    DEEPDIVE_STATUSES,
    INTENT_STATUSES,
    DEFAULT_MAX_INTENTS,
    MAX_INTENTS_LIMIT,
    ATTACK_CHAIN_PHASE,
    ATTACK_CHAIN_FINAL_STEPS,
    graph_layout,
    deepdive_summary,
    missing_intents,
    needs_reasoning,
)
from .digest import notes_digest, facts_by_endpoint
from .mixin import DeepdivesMixin

__all__ = [
    "DeepdivesMixin",
    "DEEPDIVE_STATUSES",
    "INTENT_STATUSES",
    "DEFAULT_MAX_INTENTS",
    "MAX_INTENTS_LIMIT",
    "ATTACK_CHAIN_PHASE",
    "ATTACK_CHAIN_FINAL_STEPS",
    "graph_layout",
    "deepdive_summary",
    "missing_intents",
    "needs_reasoning",
    "notes_digest",
    "facts_by_endpoint",
]
