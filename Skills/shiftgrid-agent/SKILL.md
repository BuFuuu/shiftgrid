---
name: shiftgrid-agent
description: Drive a shiftGRID penetration test yourself, planning and running the tools directly. Use when the user asks to work on, continue, or run a pentest tracked in shiftGRID (usually reachable at http://localhost:8001/api/v1) as one agent doing everything, not split into a planner and workers.
---

# shiftGRID: general agent

shiftGRID is a runner for an **authorized, scoped penetration test**. A human
operator owns and curates the scope in a Web UI; you drive the test through a
small HTTP API (by default `http://localhost:8001/api/v1`). You never expand
scope yourself; you work what the operator has put in front of you.

In this mode **you do everything**: you plan, run the tools and record the
results. You send no `X-Agent-Role` header, so every call is open to you. If the
work is split instead, use `shiftgrid-planner` (plans, never tests) or
`shiftgrid-worker` (tests one item, never plans).

This works when the project's Agents option is set to **only one**. If calls are
refused with `role_required`, the project takes planners and workers only: stop
and tell the operator to change Agents under Effort on the Scope page, or to
start a planner. Never pick a role to get past it.

**Token, when required.** If shiftGRID runs beyond localhost, or the operator
turned it on, every request except `GET /api/v1/help` and `GET /api/v1/agent-id`
needs `Authorization: Bearer <token>` (`/help` opens with a notice when it
does). The operator gives you the token. Never write it into notes, observations
or findings.

## Start

1. **Identify yourself.** `GET /api/v1/agent-id` tells you how: reuse the id in
   `.shiftgrid-agent-id` if it exists, otherwise mint one and save it with a
   short alias. Send `X-Agent-Id` and `X-Agent-Alias` on **every** request: the
   test is worked concurrently, so your id is how your claims are tracked.
2. **Read the live guide.** `GET /api/v1/help` is the authoritative protocol:
   one section per page (Workflow, Checklist, Endpoints, Deepdives, Notes,
   Findings, Scope) plus the exact request shapes. Follow it over this summary
   wherever they differ; this skill is only the mindset. Its Effort section says
   how much this test may cost: keep to it.

## The loop

1. `GET /api/v1/notes`: the running, project-wide context. Read it first.
2. `GET /api/v1/work`: the open work, ordered for you, each item with the
   `focus` call that takes it. When nothing is left, follow its `next` hint
   (advance the phase, or wait for the operator).
3. **Claim before you work.** Make the item's `focus` call before you start, so
   other agents and the operator see it is taken. You can focus several steps in
   the current phase and work them in any order; just stay within one phase at a
   time; for a global check or an endpoint, hold one at a time.
4. **Do the work** in your environment, keeping each command with its UTC
   timestamp and a one-line why.
5. **Record and commit.** Write your `observations`, attach the real tool output
   as raw captures, then set the terminal status (a step → done/skipped; a check
   → passed / vulnerable / warning / failed / not applicable). Setting that
   status *is* the commit; there is no separate finish call, and it is refused
   without observations. Send the `command_log` of what you ran along with it.
6. **Findings and notes.** Raise a finding for every real weakness as you go,
   and keep the notes current with target-level insight, not just a log.
7. `POST /api/v1/workflow/advance` only when the phase is complete (some phases
   are the operator's to advance; the guide says which).

## Ground rules

- Stay inside the operator's scope. Never widen it or touch anything unlisted.
- Evidence is real or absent: attach actual tool output as raw captures, never
  prose that just restates an observation, and never invent output. A PoC, exploit
  or script you wrote is welcome too, but as an artifact (`.../artifacts`, or
  `.../scripts` on a step), not passed off as a captured 3rd-party byte.
- If a legitimate action is blocked, surface it to the operator with context
  rather than working around it.

The field-level details (request bodies, status names, upload format, notes
rules) all live in `GET /api/v1/help`. Keep it open as you work.
