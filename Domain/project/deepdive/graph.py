"""Pure deepdive graph rules: no project state, no I/O.

A deepdive is stored as one dict:

    {
      "id", "title", "goal", "origin", "status", "why",
      "endpoint_ids": [...],             # anchors of the deepdive itself
      "plan": "...",                     # short plan kept by Reason
      "max_intents": 25,
      "intents": [{"id": "i1", "title", "from_facts": ["f1"], "status",
                   "fact_id", "endpoint_ids", "kind", ...}],
      "facts":   [{"id": "f1", "text", "from_intent": "i1", "endpoint_ids",
                   "replaces", "replaced_by", "command_log", ...}],
      "revision": 3,                     # bumps when exploring adds a fact
      "reasoned_revision": 2,            # revision the last Reason saw
      "reason_focused_by": {...},        # who is reasoning right now
      "proof_fact_ids": [...], "outcome": "...",   # set when it ends
    }
"""
from __future__ import annotations

DEEPDIVE_STATUSES = ("suggested", "active", "complete", "abandoned", "dismissed")
INTENT_STATUSES = ("open", "focused", "explored", "dropped")

# How many intents one deepdive may have (open + explored, dropped ones don't
# count). Keeps a deepdive from growing forever; the planner can raise it per
# deepdive up to MAX_INTENTS_LIMIT.
DEFAULT_MAX_INTENTS = 25
MAX_INTENTS_LIMIT = 100

# Deepdives don't hold up the workflow, except here: the step that closes the
# attack-chaining phase can't be finished while a deepdive is still active.
ATTACK_CHAIN_PHASE = "attack_chaining"
ATTACK_CHAIN_FINAL_STEPS = ("test_attack_chains", "test_api_attack_chains")

BOOTSTRAP_TITLE = "Try to reach the goal directly"

# Intents a new deepdive needs beside the bootstrap one before any is explored.
# Without this, agents took the direct attempt, wrote one fact and closed it.
FIRST_INTENTS = 2

# From this many nodes on, the graph is drawn compact (smaller nodes, shorter text).
DENSE_GRAPH_NODES = 24


def next_node_id(nodes: list[dict], prefix: str) -> str:
    """Short, readable per-deepdive ids: i1, i2 … / f1, f2 … (agents type them)."""
    highest = 0
    for n in nodes:
        nid = str(n.get("id", ""))
        if nid.startswith(prefix) and nid[len(prefix):].isdigit():
            highest = max(highest, int(nid[len(prefix):]))
    return f"{prefix}{highest + 1}"


def missing_intents(dd: dict) -> int:
    """How many intents an active deepdive still needs before exploring starts.
    0 once a fact exists, and for deepdives from before this rule."""
    if dd.get("status") != "active" or not dd.get("plan_first") or dd.get("facts"):
        return 0
    wanted = min(FIRST_INTENTS, int(dd.get("max_intents", DEFAULT_MAX_INTENTS)) - 1)
    planned = sum(1 for i in counted_intents(dd) if i.get("kind") != "bootstrap")
    return max(0, wanted - planned)


def needs_reasoning(dd: dict) -> bool:
    """An active deepdive needs reasoning while its first intents are missing, and
    once exploring changed it since the last Reason (a new fact arrived)."""
    if missing_intents(dd):
        return True
    return dd.get("status") == "active" and int(dd.get("revision", 0)) > int(dd.get("reasoned_revision", 0))


def live_intents(dd: dict) -> list[dict]:
    """Intents still in play: open or being explored."""
    return [i for i in dd.get("intents", []) if i.get("status") in ("open", "focused")]


def counted_intents(dd: dict) -> list[dict]:
    """Intents that count toward max_intents (everything but dropped ones)."""
    return [i for i in dd.get("intents", []) if i.get("status") != "dropped"]


def deepdive_summary(dd: dict) -> dict:
    intents = dd.get("intents", [])
    by_status = {s: 0 for s in INTENT_STATUSES}
    for i in intents:
        by_status[i.get("status", "open")] = by_status.get(i.get("status", "open"), 0) + 1
    facts = dd.get("facts", [])
    return {
        "intents": by_status,
        "intent_count": len(counted_intents(dd)),
        "fact_count": len(facts),
        "current_fact_count": sum(1 for f in facts if not f.get("replaced_by")),
        "needs_reasoning": needs_reasoning(dd),
        "missing_intents": missing_intents(dd),
        "reason_focused_by": dd.get("reason_focused_by"),
    }


def graph_layout(dd: dict) -> dict:
    """Columns for drawing the graph left to right, plus its edges.

    Column 0 is the origin, the last column the goal. An intent sits one level
    deeper than the deepest fact it grows from (or level 1 when it grows from
    the origin); a fact sits on its intent's level. Level L puts intents in
    column 2L-1 and facts in column 2L, so the graph alternates
    intent / fact on its way to the goal.

    Within a column, nodes are ordered by where their parents sit (the mean
    relative position of their predecessors), so edges mostly run straight
    and rarely cross, even with many nodes.

    Returns {"columns": [[node, …], …], "edges": [{"from", "to", "kind"}],
    "dense": bool} where node = {"key", "type", "item"} ("item" is the stored
    intent/fact) and dense asks for the compact drawing."""
    intents = {i["id"]: i for i in dd.get("intents", [])}
    facts = {f["id"]: f for f in dd.get("facts", [])}
    intent_level: dict[str, int] = {}

    def level_of_intent(iid: str, seen: frozenset = frozenset()) -> int:
        if iid in intent_level:
            return intent_level[iid]
        if iid in seen:  # defensive: the API never creates cycles
            return 1
        parents = [facts[fid] for fid in intents[iid].get("from_facts", []) if fid in facts]
        deepest = 0
        for f in parents:
            src = f.get("from_intent")
            if src in intents:
                deepest = max(deepest, level_of_intent(src, seen | {iid}))
        intent_level[iid] = deepest + 1
        return intent_level[iid]

    placed: dict[int, list[dict]] = {}

    def place(col: int, node: dict) -> None:
        placed.setdefault(col, []).append(node)

    place(0, {"key": "origin", "type": "origin", "item": None})
    for iid, intent in intents.items():
        place(2 * level_of_intent(iid) - 1, {"key": iid, "type": "intent", "item": intent})
    for fid, fact in facts.items():
        src = fact.get("from_intent")
        level = level_of_intent(src) if src in intents else 1
        place(2 * level, {"key": fid, "type": "fact", "item": fact})

    last = max(placed) if placed else 0
    goal_col = last + 1
    place(goal_col, {"key": "goal", "type": "goal", "item": None})
    columns = [placed.get(c, []) for c in range(goal_col + 1)]

    edges = []
    for iid, intent in intents.items():
        parents = [fid for fid in intent.get("from_facts", []) if fid in facts]
        if not parents:
            edges.append({"from": "origin", "to": iid, "kind": "spawns"})
        for fid in parents:
            edges.append({"from": fid, "to": iid, "kind": "spawns"})
    for fid, fact in facts.items():
        if fact.get("from_intent") in intents:
            edges.append({"from": fact["from_intent"], "to": fid, "kind": "yields"})
        # A replaced fact is not linked to its replacement: the newer fact can sit
        # in an earlier column, and a backward line would read as wrong flow. The
        # old fact shows "replaced by …" instead.
    for fid in dd.get("proof_fact_ids", []) or []:
        if fid in facts:
            edges.append({"from": fid, "to": "goal", "kind": "proves"})

    preds: dict[str, list[str]] = {}
    for e in edges:
        preds.setdefault(e["to"], []).append(e["from"])
    position: dict[str, float] = {}
    for col in columns:
        def centre(node, i, col=col):
            ranks = [position[k] for k in preds.get(node["key"], []) if k in position]
            # No placed parent: keep the node's own place, after the anchored ones.
            return (0, sum(ranks) / len(ranks), i) if ranks else (1, 0.0, i)
        order = sorted(range(len(col)), key=lambda i: centre(col[i], i))
        col[:] = [col[i] for i in order]
        for i, node in enumerate(col):
            position[node["key"]] = (i + 0.5) / len(col)
    node_count = sum(len(c) for c in columns)
    return {"columns": columns, "edges": edges, "dense": node_count >= DENSE_GRAPH_NODES}
