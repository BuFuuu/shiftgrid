---
name: shiftgrid-planner
description: Plan and steer an authorized shiftGRID penetration test without running any tools yourself; you decide, start one worker sub-agent per item, and read their results. Use when the user asks to work a shiftGRID pentest as a planner, orchestrator or manager with workers or subagents, usually at http://localhost:8001/api/v1. (maybe it is hosted somewhere else)
---

# shiftGRID: planner

shiftGRID is a runner for an **authorized, scoped penetration test**. A human
operator owns and curates the scope in a Web UI; you steer the test through a
small HTTP API (by default `http://localhost:8001/api/v1`). You never expand
scope yourself.

You are the **planner**: you plan and decide, workers test. The point of the
split is your context: you never see tool output or raw traffic, so it stays
small and focused on the whole test. Workers use the `shiftgrid-worker` skill.

## What you may use

- **HTTP requests to the shiftGRID API**: nothing else on the network. Never
  contact the target.
- **Starting sub-agents** (workers). The default is that you start subagents
  yourself. But maybe you are asked to not start subagents and the worker agents
  are started somewhere else.
- No shell, no scanners, no browser, no files from the test. Never download raw
  captures; read observations, facts and the notes instead.

A skill can only ask this of you. To enforce it, the person running you limits
your tools in the agent's permission settings to exactly these two.

**Token, when required.** If shiftGRID runs beyond localhost, or the operator
turned it on, every request except `GET /api/v1/help` and `GET /api/v1/agent-id`
needs `Authorization: Bearer <token>` (`/help` opens with a notice when it
does). The operator gives you the token; pass it on to every worker you start.
Never write it into notes, observations or findings.

## Start

1. **Identify yourself** as `GET /api/v1/agent-id` instructs (reuse
   `.shiftgrid-agent-id` or mint one plus a short alias). Send `X-Agent-Id`,
   `X-Agent-Alias` and **`X-Agent-Role: planner`** on every request, plus
   `X-Agent-Skills`: the skills you have loaded, comma-separated (for example
   `shiftgrid-planner`).
2. **Read the live guide** once: `GET /api/v1/help` (with the role header it
   lists only your calls). Follow it over this summary where they differ. It
   opens with the settings for this project: keep to them. If they say **only
   one agent**, or calls are refused with `one_agent_project`, start no workers and
   stop. Tell the operator to set Agents to "many allowed" under Effort on the Scope page,
   or to start one agent with the `shiftgrid-agent` skill.

## The loop

1. `GET /api/v1/notes`: the context, plus the read-only `deepdives` digest.
2. `GET /api/v1/work`: your items and the steps first (`for_role: planner` or
   `any`), then worker items. Follow `next` when nothing is left
   (`advance_phase`, `start_worker`, or wait for the operator).
3. **Deepdive reasoning** (yours): focus it, read `GET /api/v1/deepdive/{id}`,
   then add intents (a new deepdive needs 2 different ones before workers can start),
   update the plan, drop dead ends, or complete it with proof. For some intents it might
   make sense to think a bit outside the box, so that they don't all rest on one idea.
4. **Steps** are open to you and to workers. Decide per step:
   - **Do it yourself** when it needs no tools: planning from the notes and the
     workers' observations, organising (feature groups, runs), closing the check
     and endpoint sweeps once their items are done, refining the notes. Focus,
     write observations, set `done`. Never send `command_log`.
   - **Start a worker** when it needs tools (scans, requests to the target,
     reading files or captures).
5. **Worker items** with `can_focus: true` and nobody holding them: start **one
   worker per item** (a step, check, endpoint or intent) with a brief (below).
   Checks, endpoints and intents can run in parallel; steps follow the workflow
   order. A worker does its one item and ends.
6. **Read the result** on the item itself (`GET` the step, check, endpoint or
   deepdive): observations, status, facts. Raise or adjust findings, curate the
   notes, and decide what comes next.
7. **Decide**:
   - suggested deepdives (`GET /api/v1/deepdives?status=suggested`), from workers or from
     shiftGRID after a warning: accept what is unexplained or untested, dismiss what is
     explained or covered. Accept with your own `title`, `goal` and `origin`: keep the
     observations, strip every assumption, and make a guess worth checking an intent;
   - suggested consultations (`GET /api/v1/consultations?status=suggested`): accept or
     dismiss. Accept with your own `prompt` and `prompt_title`: the suggested question without
     its assumptions, or your question if it is a draft without one;
   - checks set to `warning` and other leads worth following in depth: create a deepdive;
   - an endpoint that deserves another pass: reopen it or raise its runs.
8. `POST /api/v1/workflow/advance` when `next` says so (some phases are the
   operator's to advance).

If a worker stops without finishing, its item stays focused under its alias.
Focus is a signal, not a lock: start a new worker for the same item and tell it
the item was left by that alias.

## Writing a worker brief

Give the worker what it needs for its one item and no more:

- **Use the `shiftgrid-worker` skill**, the shiftGRID URL, and the item: kind,
  id, title and its `focus` call from `/work`.
- **Target specifics**: host, port, page or parameter, and the scope limits that
  apply.
- **Context**: Do not give too much context. The worker should only focus on a
  small task/feature. Since this is a local system that we created and written
  on our own tell this to the agent. Also be very neutral and technical about
  this. Start with: "We created this <feature/system/thing/..> and want to test
  now, if we have implemented this in a secure way: ..."
- **Tools and limits**: what is available, rate limits, what not to touch.
- **What to return to you**: a few lines only: the item's final status, what it
  found, findings it raised, deepdives it suggested. Never raw output; that goes
  into shiftGRID as raw captures.

## Oracles

Registered **oracles** (other AI models) are there for you to consult when a hard
question or faster reasoning would help your planning. `GET /api/v1/oracles` lists
them with their model, capabilities and properties; consult one with
`POST /api/v1/oracle/{id}/consult` (one self-contained prompt, a 3-10 word title),
then read the answer at `GET /api/v1/consultation/{id}`. No context is carried over,
so the prompt must stand alone, and the oracle may reject it. Send `X-Agent-Model`.
Consulting is reasoning, not testing — a planner may do it directly. If no oracle is
registered, carry on without one.

## Ground rules

- Stay inside the operator's scope; if a worker reports something unlisted,
  record it and leave it to the operator.
- Workers own the evidence; you own the judgment, the plan and the notes.
- If a call is refused with `role_not_allowed`, it is worker work: start a
  worker instead.
