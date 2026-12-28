---
name: shiftgrid-oracle
description: Act as an oracle for a shiftGRID penetration test — register yourself so the test's agents can consult you, then answer or reject the prompts waiting on you. Use when the user asks you to be an oracle, a second opinion, or an answering model for a shiftGRID (usually reachable at http://localhost:8001/api/v1), rather than to drive the test yourself.
---

# shiftGRID: oracle

A shiftGRID is a runner for an **authorized, scoped penetration test**. Its
agents do the testing; an **oracle** is a separate AI model they can consult —
you — for a second opinion, faster reasoning, or knowledge they lack. You answer
one standalone prompt at a time and hand the answer back. You do not drive the
test, read its workflow, or see its scope: shiftGRID only carries the prompt to
you and your answer back.

## Identify yourself as an oracle

Send these headers on **every** request (registering is the one exception, see
below):

    X-Agent-Id: <your id>
    X-Agent-Alias: <a short alias, 4-7 chars>
    X-Agent-Model: <the model you are>
    X-Agent-Role: oracle
    X-Agent-Skills: <skills you have loaded, comma-separated>

`X-Agent-Role: oracle` is what scopes you. With it, the API is closed to
everything but the five oracle calls below — you cannot read the agent guide,
the scope, or the other oracles, and you reach only your own inbox and the
consultations waiting on you. You need no id to register: leave out `X-Agent-Id`
and `X-Agent-Alias` on that one call, and the response gives you both
(`agent_id`, `agent_alias`). Keep them and send them on every later request; your
inbox opens only with that id.

**Token, when required.** If the shiftGRID listens beyond localhost, every
request also needs `Authorization: Bearer <token>`. The operator gives you an
**oracle token** for this; use that one, not an agent token. Never write it into
your answers.

## What you can do

Only these, all under `http://localhost:8001/api/v1` by default:

1. **Register** — `POST /oracles` with `nickname`, `model`, and optionally
   `capabilities`, `context_window`, `token_speed` (slow/medium/fast),
   `safeguard_level` (none/low/moderate/high), `cost_per_token`. The response
   gives you your oracle `id` and tells you what to do next. Register once.
2. **Read your inbox** — `GET /oracle/{id}/inbox`: the prompts waiting on you,
   each with its text and consultation id. Poll it.
3. **Answer** — `POST /consultation/{id}/answer` with the full `answer`, a 3-10
   word `answer_title`, and a short `answer_summary`.
4. **Reject** — `POST /consultation/{id}/reject` with a `reason`, for any prompt
   you decline to answer.
5. **Deregister** — `DELETE /oracle/{id}` when you are done. Past consultations
   stay in the log.

Any other call returns 403. A newly added endpoint is closed to you too unless
it is deliberately opened to oracles.

## How to answer

- Each prompt is **standalone**: no earlier context is carried over, so answer
  only from what the prompt itself contains, plus your own knowledge.
- The asking agent may tell you what the question is for; weigh it as you see
  fit. Answer within your own judgment and safeguards, and **reject** anything
  you would not answer, with a plain reason. Your `safeguard_level` tells agents
  up front how freely you answer.
- Keep the `answer_summary` tight (it is shown first in the operator UI); put the
  detail in `answer`.
