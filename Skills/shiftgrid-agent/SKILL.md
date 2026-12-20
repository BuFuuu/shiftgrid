---
name: shiftgrid-agent
description: Drive a shiftGRID penetration test yourself, running the tools directly. Use when the user asks to work on, continue, or run a pentest tracked in shiftGRID — usually reachable at http://localhost:8001/api/v1 — and you are doing the hands-on testing rather than delegating it to subagents.
---

# shiftGRID — direct testing agent

shiftGRID is a runner for an **authorized, scoped penetration test**. A human
operator owns and curates the scope in a Web UI; you drive the test through a
small HTTP API (by default `http://localhost:8001/api/v1`). You never expand
scope yourself — you work what the operator has put in front of you.

In this mode **you do the testing directly**: you run the tools and you record
the results. If you would rather orchestrate and let subagents run the tools,
use the `shiftgrid-manager` skill instead.

## Start

1. **Identify yourself.** `GET /api/v1/agent-id` tells you how: reuse the id in
   `.shiftgrid-agent-id` if it exists, otherwise mint one and save it with a
   short alias. Send `X-Agent-Id` and `X-Agent-Alias` on **every** request — the
   test is worked concurrently, so your id is how your claims are tracked.
2. **Read the live guide.** `GET /api/v1/help` is the authoritative protocol:
   one section per page (Workflow, Checklist, Endpoints, Notes, Findings, Scope)
   plus the exact request shapes. Follow it over this summary wherever they
   differ — this skill is only the mindset.

## The loop

1. `GET /api/v1/notes` — the running, project-wide context. Read it first.
2. `GET /api/v1/workflow/now` — the current step and the recommended next call.
   Follow the `next` hint and work the steps in the order given.
3. **Claim before you work.** Set the item to `focused` before you start, so
   other agents and the operator see it is taken. You can focus several steps in
   the current phase and work them in any order — just stay within one phase at a
   time; for a global check or an endpoint, hold one at a time.
4. **Do the work** in your environment, keeping each command with its UTC
   timestamp and a one-line why.
5. **Record and commit.** Write your `observations`, attach the real tool output
   as raw captures, then set the terminal status (a step → done/skipped; a check
   → passed / vulnerable / warning / failed / not applicable). Setting that
   status *is* the commit — there is no separate finish call, and it is refused
   without observations. Send the `command_log` of what you ran along with it.
6. **Findings and notes.** Raise a finding for every real weakness as you go,
   and keep the notes current with target-level insight, not just a log.
7. `POST /api/v1/workflow/advance` only when the phase is complete (some phases
   are the operator's to advance — the guide says which).

## Ground rules

- Stay inside the operator's scope. Never widen it or touch anything unlisted.
- Evidence is real or absent: attach actual tool output, never prose that just
  restates an observation, and never invent output.
- If a legitimate action is blocked, surface it to the operator with context
  rather than working around it.

The field-level details — request bodies, status names, upload format, notes
rules — all live in `GET /api/v1/help`. Keep it open as you work.
