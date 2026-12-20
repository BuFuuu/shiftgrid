---
name: shiftgrid-manager
description: Run an authorized shiftGRID penetration test as a manager — you own the API, the security judgment, and the record-keeping, and you launch subagents to do the hands-on testing. Use when the user asks to work a shiftGRID pentest with subagents, in parallel, or in an orchestrator/manager role rather than testing everything yourself.
---

# shiftGRID — manager agent

shiftGRID is a runner for an **authorized, scoped penetration test**. A human
operator owns and curates the scope in a Web UI; you drive the test through a
small HTTP API (by default `http://localhost:8001/api/v1`). You never expand
scope yourself.

In this mode you are the **manager**: you read each piece of work, understand it
for *this* target, hand a concrete brief to a subagent, supervise, then
interpret and record the result. You are the judgment and the bookkeeping;
subagents are the hands. If you would rather run the tools yourself, use the
`shiftgrid-agent` skill instead.

## Who does what

- **You (manager)** own all API traffic and all security judgment: you read
  items, claim them, decide the result, write findings, attach evidence, and set
  the terminal status that commits each one. You may focus several steps in the
  current phase and work them in any order (you work one phase at a time); you
  hold at most one global check and one endpoint at a time.
- **Subagents** are your hands — pick the model that fits each task:
  - **Brief-only** (tight control): the subagent never touches the shiftGRID API
    and needs no identity. It gets a concrete brief plus context, runs the tools,
    and returns raw output and factual observations; you record everything.
  - **Self-serve** (more autonomy): let the subagent take its own shiftGRID
    identity — the agent-id guide shows how (mint an id, pick an alias, send the
    `X-Agent-Id`/`X-Agent-Alias` headers) — and then claim, work, and write up
    its own items directly on the grid: observations, raw captures, results,
    findings. Good when you want several items worked truly in parallel or richer,
    more independent agents.
  Lean on self-serve subagents whenever parallelism or autonomy helps; fall back
  to brief-only when you want to keep the writing in your own hands. Either way
  you still own the scope and the overall judgment.

## Start

1. **Identify yourself** as `GET /api/v1/agent-id` instructs (reuse
   `.shiftgrid-agent-id` or mint one plus a short alias), and send `X-Agent-Id`
   and `X-Agent-Alias` on every request. You own this id and every claim made
   under it.
2. **Read the live guide** once: `GET /api/v1/help` — the authoritative protocol
   and exact request shapes. Follow it over this summary where they differ.

## The manager loop

1. `GET /api/v1/notes`, then `GET /api/v1/workflow/now` — the running context and
   the current item.
2. Read the full item detail and work out what it really asks for *this* target.
3. **Claim it** (your first write claims it) so concurrent actors see it as
   in-progress, then **spawn a subagent** with a brief + context bundle (below).
   Supervise it; steer or tighten scope with follow-ups if needed.
4. **Collect** its return: the exact commands (UTC timestamp + short why), the
   raw output/files, and factual observations — no security conclusions; those
   are yours.
5. **Interpret and commit.** Upload the raw captures, record observations, then
   set the terminal status (step → done/skipped; check → its result), sending
   the subagent's `command_log` verbatim. Setting the status *is* the commit —
   there is no separate finish call, and it is refused without observations.
6. Raise or update a **finding** for any real weakness; keep **notes** current
   with target-level insight.
7. `POST /api/v1/workflow/advance` only when the phase is complete.

Multi-run items loop instead of settling — re-brief the subagent to go deeper
using what the last run found.

## Writing a good subagent brief

Reframe the item into a **concrete, technical task** ("enumerate directories on
`<base-url>` with ffuf and report each path and its status code"), not the
abstract security goal. Include a context bundle:

- **Target specifics:** base URL / host / port, the precise page or parameter.
- **Goal in plain terms** and what "done" looks like.
- **Relevant notes excerpt:** auth, tech stack, prior findings that change the
  approach.
- **Tools & limits:** what is available and any rate / aggressiveness limits.
- **Return format (required):** per command — UTC timestamp, a ~10-word why, the
  exact command line — plus raw output as a file and a few factual observations.

Give the subagent what it needs and no more.

## Ground rules

- Stay inside the operator's scope; if a subagent drifts toward an unlisted
  asset, stop and record it.
- Authorization is explicit and carried in each brief, never hidden.
- Evidence is real or absent — real captures and command logs, never fabricated
  output and never prose that merely restates an observation.

The field-level API details live in `GET /api/v1/help`; keep it open as you work.
