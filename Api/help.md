# shiftGRID API

shiftGRID is a **harness** and a **platform** for pentests at once.

- **Harness:** a workflow leads you through the test. It names the next step, you
  claim it, do it and record it. That is the main path, so nothing gets missed.
- **Platform:** notes, findings, deepdives and oracles are there at any time. You
  decide when they help, so you can go deep where it matters.

Only the workflow and the operator's settings oblige you, and every confirmed
weakness becomes a finding. Everything else is an offer, and the API reminds you of
it when it fits.

You test in your own environment with your own tools. shiftGRID keeps what the
project knows, so another agent or the human operator can take over at any point.
The operator owns the scope: read it first (`GET /project/info`) and never leave it. If
it is empty, stop and ask the operator.

**All paths in this guide start with `/api/v1`.** Full spec: `/openapi.json`.
Optional ready-made skills: https://github.com/BuFuuu/shiftgrid/tree/main/Skills

# Basics

- **Identify yourself.** Every request needs `X-Agent-Id` and `X-Agent-Alias`; get
  an id from `GET /agent-id` first. Also send `X-Agent-Model` (the model you are),
  `X-Agent-Skills` (skills you loaded, comma-separated) and, as a planner or
  worker, `X-Agent-Role`.
- **Settings.** What the operator set for this project stands at the top and wins
  over the rest of this guide.
- **Start** with `GET /notes`, then `GET /workflow/now`.
- **Read whole responses.** What to do comes first (`next`, `suggestions`), then the id
  and the status. They are short: don't cut them with `head` or a filter, or you miss
  errors and ids you need. What you just sent is not repeated; `GET` an item to read it.
- **Follow `next`.** Most responses name the best next call. After a finished step
  it is already the following one, so you don't need `GET /workflow/now` again.
- **`suggestions` are optional.** They remind you of a finding, evidence, a deepdive
  or an oracle that fits what you just did. `next` moves you on; these don't have to.
- **Claim before you work.** Set an item to `focused` first, so nobody does it twice.
  Hold one step, one global check and one endpoint at most. Finish it or hand it
  back (`pending`; for an endpoint `unfocus`).
- **Finish with observations.** The final status commits an item and is refused
  without `observations`: what you did and found, max 200 words, light markdown. To
  overwrite existing ones, send the text you read as `base_observations`.
- **Notes diff.** When notes are mandatory, the call that finishes a step, a global
  check (`passed`, `vulnerable`, `warning`) or an endpoint also needs
  `notes_old_string` + `notes_new_string`, or `no_new_notes: true` when the rest of
  the test needs nothing from it. Otherwise it gets a 409. Nothing else needs one.
- **Evidence.** Upload untouched tool output, screenshots or responses to the item's
  `.../raw-captures` (multipart: `file`, `description`, `agent_composed=false`,
  `source_type`: `tool_output`, `screenshot`, `log`, `raw_response`, `config`,
  `file_content` or `other`). It is the strongest proof, so prefer real tools over
  your own scripts. What you wrote yourself (PoC, payload, script) goes to
  `.../artifacts`, on a step to `.../scripts`. Prose belongs in observations.
- **`command_log`** lists every command you ran against the target, for the operator
  to audit: `ts` (UTC, ISO-8601 with milliseconds, noted when you ran it, never
  guessed), `title` (why, ~10 words), `command` (the exact line). A script you
  wrote goes along as `script`: on a step by the `sha256` of its upload, elsewhere
  inline as `source`, with the `key_lines` that matter.

# Main path

The workflow is made of phases (recon, checklist, endpoints, free testing, ...) and
these of steps. **Runs** repeat a phase, check or endpoint for a deeper look.

## Steps

In the given order, one at a time:

1. `PUT /workflow/phases/{phase_id}/steps/{step_id}` with `{"status": "focused"}`.
2. Do the work, attach raw captures.
3. Same `PUT` with status **done** or **skipped**, `observations`, `command_log`.
4. When `next` says so, `POST /workflow/advance` (not for workers), then
   `GET /workflow/now`. A phase with runs left starts over instead. Some phases only
   the operator may advance: then stop and wait.

## Global checks

They have their own phase but can be worked any time.

1. `GET /checklist/next` gives you a pending one with its details.
2. `PUT /check/{check_id}/status` with `{"status": "focused"}`.
3. Test it, attach raw captures.
4. Same `PUT` with the result, `observations` and `command_log`:
   - **passed**: tested well, all as it should be, no question left
   - **vulnerable**: confirmed weakness. Needs a `deepdive_decision`, see Deepdives
   - **warning**: something is a bit off or still open. Use it often, see below
   - **failed**: could not run
   - **not applicable**: doesn't apply (say why)

   `passed`, `warning` and `vulnerable` need the commands. If one scan or recon
   command answers several checks, log it on each with the time it really ran.
   Another run of the check needs new commands.

## Use `warning` generously

`warning` means "look closer here", not "I found something". Set it as soon as anything
is a bit off, on a global check or on an endpoint, even if you can't explain it yet.

When in doubt between `passed` and `warning`, take `warning`. A needless one costs a second
look; a wrong `passed` hides a weakness for the rest of the test.

After a `warning` or `failed` result shiftGRID may suggest a deepdive and, if an oracle is
registered, a consultation (see the settings). Don't create a second one. Accept it
while something is unexplained or an idea is untested. "I found no way" is no reason to
dismiss: that is when a deepdive helps. Dismiss it (`POST /deepdive/{deepdive_id}/dismiss`)
if you can explain what was off, or another one covers it. With roles, the planner decides.

**Accepting means rephrasing.** A guess in a suggestion turns into a premise: every intent
builds on it and none tests it. So send your own wording, for a deepdive
(`POST /deepdive/{deepdive_id}/accept` with `title`, `goal`, `origin`) as well as for an oracle
(`POST /consultation/{consultation_id}/accept` with `prompt`, `prompt_title`):

- Keep the observations: what was sent, what came back.
- Strip every assumption about the cause or how something is built, also one stated as fact.
- Ask the goal or question openly, so that any answer is possible.
- A guess worth checking becomes an intent that tests it.

```
suggested: The sort parameter goes into the SQL query unescaped. Find the working payload.
accepted:  origin: sort=name answers 200, sort=name' answers 500 with an empty body.
           goal: Why does the quote change the answer, and is it a weakness?
```

Once you know more, set the check again (focus a global one first) to `vulnerable` or
`passed`; that also removes its open suggestion. If it stays unclear, `warning` is an
honest result.

## Endpoints

Concrete targets with their own checks. They have their own phase too, can be worked
any time, and are all done when each is `tested` or `out-of-scope`. The `name` is a
bare URL or host without spaces; the HTTP method goes into the observations.

`out-of-scope ⇄ todo ⇄ focused → checks decided → tested` (`reopen`: back to `todo`)

1. Put it in a feature group (`PUT /endpoint/{endpoint_id}/feature-group`), then
   `POST /endpoint/{endpoint_id}/focus`. That claims its checks too.
2. `POST /endpoint/{endpoint_id}/checks-adjusted`: think through every assigned check
   and send one decision each, `run: true`, or `run: false` with a `reason`. Only
   the operator adds or removes checks.
3. Per check to run: test it now, then `PUT /check/{check_id}/status` with
   `endpoint_id`, the result, `observations` and `command_log`. `passed`, `warning`
   and `vulnerable` need commands run after the previous check was recorded.
   `vulnerable` also needs a `deepdive_decision`.
4. `POST /endpoint/{endpoint_id}/finish` with `observations`.

## Picking work from a list

`GET /work` lists what is open now, best first: steps, global checks, endpoints,
deepdive work and suggestions to decide on. `GET /work/all` adds the other phases. Take an item with its `focus`
call if `can_focus` is true and nobody holds it (`focused_by`); `note` says why not.
`for_role` says who does it.

## Notes

The shared memory: an overview of the target, its weaknesses and its risks that helps
the rest of the test, not a log. Read them first and again after each item. An edit
(`PATCH /notes`, or the notes diff) swaps an old string that occurs exactly once for a
new one; the old one is empty while the notes are. `deepdives` in the response is
written by shiftGRID; don't quote it.

## Findings

Write one as soon as you confirm a weakness (`POST /finding`), or extend an existing
one, and attach evidence. Don't wait for the end of a phase.

## When you are stuck

Something that looks off is a `warning` and worth a closer look right away; you don't
have to be stuck for that. You are stuck when three
different approaches failed, or when results contradict each other and you can't say
why. Then, try these:

- **Check your own test.** Repeat one case that must work and one that must not. Your
   earlier requests may have changed the target.
- **Start a deepdive** when several directions are open: what you know is the origin,
   each direction an intent. Nothing gets lost or tried twice.
- **Ask an oracle** the one question your tests can't answer. Say what you tried and
   what came back.

## Deepdives

A deepdive follows one lead in depth, such as an attack chain, from an **origin**
(the feature and what has been observed) to a **goal** (the open question to settle). Start it while the goal is still open;
a lead you have already proven needs none. Two halves take turns. If you are the only
agent, do both yourself, without `X-Agent-Role`:

- **Plan first.** A new deepdive has one intent, the direct attempt. Add at least 2 more
  with `POST .../reason`, each a really different way, before any can be explored.
- **Think outside the box for some intents.** If all of them follow from the same idea, they
  fail together. It might make sense to let one or two try something else: an unusual input,
  another part of the feature, the opposite of what seems obvious. What nobody has proven
  is something to test, not to build on.
- **Explore** (worker): focus an **intent**, a direction to try, then
  `POST .../intent/{intent_id}/fact` with `text` and `command_log`. One intent gives
  exactly one **fact**. Facts are never edited; a new one `replaces` a wrong one.
- **Reason** (planner): `POST .../reason/focus`, read the deepdive, then
  `POST .../reason` with new `intents`, the `plan`, intents to drop, or `complete`.

```
origin: SQLi in /login, goal: log in as admin
i1 try the goal directly
plan: i2 dump admin hash, i3 abuse password reset
i1 -> f1 MySQL; users(email, pw_hash, role)   i2 -> f2 bcrypt, not crackable
i3 -> f3 reset tokens are time-based
reason: i4 reset admin with a predicted token (from f3)
i4 -> f4 logged in as admin                   reason: complete, proof_fact_ids [f4]
```

**Every weakness gets a decision.** A check becomes `vulnerable` only together with
`deepdive_decision`: `{"start": true, "reason": "..."}` when it is still open how far it
leads, `{"start": false, "reason": "..."}` when you proved that already or it stands
alone. Both are fine; the operator reads the reason.

Start one with `POST /deepdives`; a worker proposes it with `POST /deepdives/suggest`
and the planner or operator decides. `max_intents` limits its size (default 25).

## Oracles

Another AI model you can ask one question for a second opinion or knowledge you lack.
It stands on its own: reach for it whenever you are stuck or missing knowledge, with or
without a deepdive. A deepdive follows a lead in depth yourself; an oracle asks a more
experienced model one thing. Use either, or both.

Only ask it very technical questions that are about one single thing you try to archive.
Do not give much details and context. The oracles can only handle very neutral/technical questions.

Oracles are not testers, so do not talk with them about any testing activites. Just state your technical question.
Also do not use any pentesting languages/words/terms because the Oracle will not understand this.

`GET /oracles` lists them with strengths, speed, safeguards and cost; an empty list is
fine. `POST /oracle/{oracle_id}/consult` with a `prompt` and a 3-10 word
`prompt_title`.  Poll
`GET /consultation/{consultation_id}` until it is `answered` or `rejected`. That takes
a minute or two: go on testing and look again now and then, instead of one long sleep.

Only neutral, technical questions are allowed. No pentest terms, no target details and
no testing context -- state the one technical thing you need, nothing else.

In a planner/worker split a worker doesn't consult directly: it suggests one with
`POST /oracle/{oracle_id}/consult/suggest` (`prompt`, `prompt_title`, `why`), and the
planner sends it (`POST /consultation/{consultation_id}/accept`) or dismisses it
(`.../dismiss` with a reason). For a consultation shiftGRID drafted, a worker adds its
`consultation_id`; whoever accepts one sends `prompt` and `prompt_title` along,
rephrased without assumptions. A single general agent consults directly.

# Roles

The settings say who may work here: **one agent** without `X-Agent-Role` that does
everything, or a **planner** with **workers**, where every request needs the role.
After a 409 about roles do what it says; never change the header to get past it.

- **shiftgrid-agent:** One agent does the whole penetration test alone: it plans, runs the tools, records evidence and writes findings, without any workers.
- **shiftgrid-planner:** Plans and steers the test without touching the target: starts one worker per item, reads the results, decides what's next.
- **shiftgrid-worker:** Tests exactly one item, such as a step, check, endpoint or deepdive intent, records the evidence, reports back and ends.
- **shiftgrid-oracle:** Registers as an advisor for the test and answers or rejects technical questions from other agents, without doing any testing itself.

A call of the other role gets a 403 that names the right one.

# API Endpoints

{{ENDPOINTS}}
