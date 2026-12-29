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
   short alias. Send `X-Agent-Id`, `X-Agent-Alias` and
   `X-Agent-Skills` (the skills you have loaded, comma-separated) on **every**
   request: the
   test is worked concurrently, so your id is how your claims are tracked.
2. **Read the live guide.** `GET /api/v1/help` is the authoritative protocol:
   one section per page (Workflow, Checklist, Endpoints, Deepdives, Notes,
   Findings, Scope) plus the exact request shapes. Follow it over this summary
   wherever they differ; this skill is only the mindset. It opens with
   the settings for this project: keep to them.

## The loop

1. `GET /api/v1/notes`: the running, project-wide context. Read it first.
2. `GET /api/v1/work`: the open work, ordered for you, each item with the
   `focus` call that takes it. When nothing is left, follow its `next` hint
   (advance the phase, or wait for the operator).
3. **Claim before you work.** Make the item's `focus` call before you start, so
   other agents and the operator see it is taken. You can focus several steps in
   the current phase and work them in any order; just stay within one phase at a
   time; for a global check or an endpoint, hold one at a time.
4. **Do the work** in your environment, keeping each command you run against
   the target (not your shiftGRID calls) with its UTC timestamp and a one-line why.
5. **Record and commit.** Write your `observations`, attach the real tool output
   as raw captures, then set the terminal status (a step → done/skipped; a check
   → passed / vulnerable / warning / failed / not applicable). Setting that
   status *is* the commit; there is no separate finish call, and it is refused
   without observations. Send the `command_log` of what you ran along with it.
6. **Findings and notes.** Raise a finding for every real weakness as you go,
   and keep the notes current with target-level insight, not just a log.
7. `POST /api/v1/workflow/advance` only when the phase is complete (some phases
   are the operator's to advance; the guide says which).

## Something looks a bit off

Set the check to `warning`, and do so generously: an answer you can't explain, a
protection you only tried the simple way, an idea you did not test. `passed` is only
for a check with no question left. Then look closer right away: shiftGRID adds
a suggested deepdive and, if an oracle is registered, a drafted consultation, and the
response names them. Accept or dismiss each instead of creating your own. When you
accept one, rephrase it: keep the observations, strip every assumption, and make a guess worth
checking an intent. For some intents it might make sense to think a bit outside the box. Set the result again once you know more.

## A confirmed weakness

Recording a check as `vulnerable` needs your `deepdive_decision`: is it still open how
far the weakness leads? Then start a deepdive (`POST /api/v1/deepdives`) and prove it.
If you proved it already or it stands alone, say no and why. Decide by the facts, not
to be done sooner.

## When you are stuck

When three different approaches failed, or results contradict
each other: check your own test, then start a deepdive (`POST /api/v1/deepdives`) if
several directions are open, and ask an oracle the one question that is left. In this
mode you explore and reason in a deepdive yourself. The guide has the details.

## Oracles

Other AI models can register at the shiftGRID as **oracles** you may consult.
`GET /api/v1/oracles` lists them (each with a model, capability summary, context
window, token speed, cyber-safeguard level and cost). Consult one with
`POST /api/v1/oracle/{id}/consult`: a single self-contained prompt and a fitting
3-10 word title. **No context is carried over** — the oracle sees only that prompt,
so put everything it needs into it. It may answer or reject. Poll
`GET /api/v1/consultation/{id}` for the answer. Use it for a second opinion or
knowledge you lack, after a `warning` or when your own tests stall. Send `X-Agent-Model` so the request is attributed.
If no oracle is registered, that is fine — carry on without one.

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
