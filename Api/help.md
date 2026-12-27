# shiftGRID API

shiftGRID is a workflow/checklist-driven pentest project runner. A human
operator owns scope via the Web UI; a pentester AI drives the test through the
API.

**It's a platform:** use the pieces in any order (the workflow order works best).

**Skills (optional).** Three ready-made skills wrap this guide: `shiftgrid-agent`
(you do everything yourself), `shiftgrid-planner` and `shiftgrid-worker` (see
Roles). A fourth, `shiftgrid-oracle`, is for a model that answers consultations
rather than tests (see Oracles). Get them from
https://github.com/BuFuuu/shiftgrid/tree/main/Skills. They are convenience
wrappers, and everything they describe is here.

**Identify yourself first.** shiftGRID is worked concurrently, so every request
must carry `X-Agent-Id` and `X-Agent-Alias` headers (calls without them are
rejected). `GET /api/v1/agent-id` mints an id. Do that before anything else.
Planners and workers also send `X-Agent-Role` (see Roles). Send `X-Agent-Model`
too — the model you are — so your work and your oracle consultations are
attributed to it.

**Token, when required.** If shiftGRID listens beyond localhost, or the operator
turned it on, every request except `GET /api/v1/help` and `GET /api/v1/agent-id` needs
`Authorization: Bearer <token>`. This guide then opens with a notice saying so;
the operator gives you the token.

Start here: `GET /api/v1/workflow/now` returns the current step's full detail and the
next action to take. There are different phases like recon, checklist-work,
free-testing, etc.; each phase has different steps.

**Follow the `next` hint.** Most responses include a `next` object naming the
recommended next call (method + path), e.g. `focus_step`, `work_next_check`,
`finish_endpoint`. It's the quickest way to stay on the happy path.

**Claim before you work (focus).** shiftGRID is worked concurrently, so *before*
you start on a step, global check, or endpoint, claim it by setting its status to
`focused`. That records you as `focused_by`, so other agents (and the operator)
see it's taken and don't duplicate your work, and the write-your-result calls
are refused until it's claimed. You can focus several steps in the current phase
and work them in any order (one phase at a time); for a global check or endpoint,
hold one at a time. Finish or release it (set back to `pending`) before moving on.

**Follow the project's settings.** With a project loaded, this guide opens with
what the operator set for it. Those settings win over the rest.

**Note-taking is often enforced.** Many projects set `notes_required=true` (new
projects do by default). When it's on, every commit (a step's done/skipped, a
check's result, an endpoint's finish) must also carry a notes diff
(`notes_old_string` + `notes_new_string`) or it's refused with 409. (Advancing a
phase never needs one; `PATCH /api/v1/notes` separately if you have context to
record.)

**Raw captures are file uploads** (`multipart/form-data`): send the file bytes
as the `file` field (never base64 or JSON), with `agent_composed=false` to attest
they came verbatim from a 3rd-party, and a `source_type` of `tool_output`,
`screenshot`, `log`, `raw_response`, `config`, `file_content` or `other`. Attach
them to steps, checks and findings whenever a tool returns meaningful output or you
have evidence like files or screenshots. Lead with real tool output: captured,
untouched bytes are the strongest evidence, so reach for a 3rd-party tool over a
script of your own where you can.

**Artifacts are your own work**: a PoC, an exploit or payload, a helper script,
a write-up. That is welcome too, just not in a raw capture. Upload it to
`POST .../artifacts` on a check or finding (or `POST .../scripts` on a step). It is
stored as an `artifact`, kept distinct from captured evidence, so a reader can
still tell at a glance what a tool produced from what you authored. Pure prose
(analysis, plans, summaries) belongs in observations or `PATCH /api/v1/notes`.

**Runs** repeat a phase, check, or endpoint for deeper investigation.

Full OpenAPI spec: `/api/v1/openapi.json` · interactive docs: `/api/v1/docs`.

The UI has seven pages; each maps to a part of the API.

# Workflow

The spine of the test. `GET /api/v1/workflow/now` hands you the current step and
the next action. Work the phase's steps in the order it gives them (there's
nothing to choose). Per step:

1. **Claim it first:** `PUT /api/v1/workflow/phases/{phase_id}/steps/{step_id}`
   with `{"status": "focused"}` before you start, so other agents see it's
   taken (one focused step per agent).
2. Do the work in your environment. For every command, note its UTC timestamp, a
   ~10-word *why*, and the exact command line.
3. `PUT .../steps/{step_id}`: record `observations` (capped at 200 words; use
   newlines, `**bold**`, `*italic*`, `# heading`).
4. `POST .../steps/{step_id}/raw-captures`: attach raw tool output, screenshots,
   captured responses. Important, not for anything you wrote.
5. `PUT .../steps/{step_id}`: set `status` to **done** (or **skipped**). That's
   the commit: it completes the step and `/workflow/now` moves to the next one;
   there is no separate finish call. Send `command_log` with it: a list of
   `{"ts", "title", "command"}` objects, one per command you ran: `ts` (UTC
   ISO-8601 with milliseconds), `title` (the ~10-word *why*), `command` (the exact
   line). The operator audits it. Scripts you wrote go in as an uploaded file
   referenced by its hash, not pasted inline (see docs).
6. When `phase_complete=true`: `POST /api/v1/workflow/advance` (planners and
   general agents). (A multi-run
   phase resets its steps to pending and loops instead; the `next` hint shows
   `(run N/M)`.)

# Asking for work

`GET /api/v1/work` lists the open work the workflow wants done now: open steps
of the current phase, open global checks in the checklist phase, open endpoints
in the endpoint phase, and the work of active deepdives (any phase).
`GET /api/v1/work/all` lists open work from every phase;
items outside the current phase carry a `note`. Each item has a `focus` call:
that's how you take it (there is no claim call). Prefer items with
`can_focus=true` and no `focused_by`; `can_focus=false` means the focus would be
refused right now (the `note` says why). The list is ordered for you: what you
already hold, then what the workflow recommends, then other ready work. When
nothing is left to take, follow `next` (advance, or wait for the operator).
Every item says who does it (`for_role`: `planner`, `worker`, or `any` for
steps). With `X-Agent-Role` the list fits your role: workers see worker items
and steps; planners see their own items and steps first, then worker items to
start workers for (`can_focus` says if a worker could take one now).

# Roles

The operator sets per project who may work on it (the settings at the top say which):

- **One agent:** one general agent, without `X-Agent-Role`, does everything.
  Requests with a role get 409 `one_agent_project`.
- **Several agents:** planners and workers only. Requests without a role get 409
  `role_required`.

After such a 409, do what its message says. Never add, drop or swap the header to
get past it. With a role, shiftGRID splits the API in two:

- **`planner`** plans and decides, but never tests: advance phases, set phase
  context and runs, create, accept, dismiss and abandon deepdives, reason about
  them, set their budget, reopen endpoints, move them out of scope, delete
  endpoints, feature groups and findings. A planner never sees tool output: it starts
  workers and reads their observations, facts and the notes.
- **`worker`** tests, but never plans: focus and finish checks, endpoints and
  deepdive intents, upload raw captures and scripts, send `command_log`. Start
  one worker per item (one step, check, endpoint or intent); it reports back
  through the item's observations and ends.
- **Both:** every read, `/work`, notes, findings, adding an endpoint you
  discovered, editing an endpoint's type and observations, creating feature
  groups and putting endpoints in them, suggesting a deepdive, and workflow
  steps. A planner works a step itself when it needs no tools (or needs
  planner calls, like setting runs), and starts a worker for it otherwise. A
  planner never sends `command_log`.

A call outside your role is refused with 403 `role_not_allowed`; the message
names the role it belongs to. An unknown role value is refused with 400.
`GET /api/v1/help` with the header lists only the calls your role may make.

# Checklist

Global-scope checks for the project, workable any time, though the "Work on
Checklist" phase is built around them and completes once every global check has
been worked and settled. Loop per check:

1. `GET /api/v1/checklist/next` (or
   `GET /api/v1/checklist/filter?status=pending&scope=global`): take the next
   pending global check, and read it with `GET /api/v1/check/{check_id}`.
2. **Claim it:** `PUT /api/v1/check/{check_id}/status` with `{"status":
   "focused"}` before working (one focused check per agent).
3. Do the work; attach raw captures.
4. `PUT /api/v1/check/{check_id}/status` with a result `status` + `observations`
   in one call. Giving a result status IS the commit (no separate finish);
   refused without observations. Be precise:
   - **passed**: ran and target is fine
   - **vulnerable**: confirmed vuln
   - **warning**: suspicious, unconfirmed
   - **failed**: could not run
   - **not applicable**: doesn't apply (observations still required)

   A global check's evidence goes in `observations` + raw captures; no
   `command_log` (that's only for per-endpoint check results, below).

# Endpoints

Concrete targets, tested one by one, workable any time, though the "Work on
Endpoints" (`endpoint_testing`) phase is built around them and completes once
every endpoint is `tested` or `out-of-scope`. An endpoint's `name` is a bare URL
or host (no spaces); record the HTTP method in its observations. Each endpoint
walks a guarded state machine:

`out-of-scope ⇄ todo ⇄ focused → (decide checks → execute the testing) → tested`

"Decide checks" does **not** mean adding/removing checks (the operator curates
the set in the Web UI). It means thinking through every check assigned to the
endpoint and deciding whether it applies, all decisions in one call, before
anything can be recorded on its checks. `reopen` sends an endpoint back to `todo`
from any state. Guards: `focused` needs a feature group; `tested` needs checks
decided, every per-endpoint check non-pending, and endpoint observations.

1. **Claim it:** put the endpoint in a feature group (`PUT …/feature-group`,
   using a group id from `GET /api/v1/feature-groups`), then `POST …/focus`.
   Focusing claims the endpoint; its per-endpoint checks are claimed with it, so
   they're never focused individually.
2. `POST /api/v1/endpoint/{endpoint_id}/checks-adjusted`: one decision per
   assigned check (`run: true`, or `run: false` with a reason, which marks it
   `not applicable`).
3. For each check you run: test it, then `PUT /api/v1/check/{check_id}/status`
   with `endpoint_id`, `observations` and `command_log` (same result statuses as
   the checklist). `passed`/`warning`/`vulnerable` require `command_log`, and each
   command's `ts` must fall inside this check's window (after you adjusted the
   endpoint's checks), so run the check live here rather than reusing timestamps
   from recon.
4. `POST /api/v1/endpoint/{endpoint_id}/finish` with observations. That marks it
   `tested`. If you already seeded the endpoint's observations, `finish` (like any
   observation overwrite) asks you to resend with `base_observations` set to the
   current text; the refusal returns that text. (`unfocus` hands it back without
   finishing.)

# Deepdives

A deepdive follows one lead in depth (e.g. an attack chain): a graph from an
**origin** (what is known) toward a **goal** (what to prove). **Intents** are
directions to explore; each explored intent yields one **fact**. The work shows
up in `GET /api/v1/work`:

- **Explore** (`intent` items, worker work): `POST /api/v1/deepdive/{id}/intent/{intent_id}/focus`,
  do the work, then `POST …/intent/{intent_id}/fact` with `text` (one confirmed
  observation) and the `command_log`. Exactly one fact per intent.
- **Reason** (`deepdive_reason` items, planner work): `POST /api/v1/deepdive/{id}/reason/focus`
  (one agent at a time), read `GET /api/v1/deepdive/{id}`, then
  `POST /api/v1/deepdive/{id}/reason` with new `intents` (each `from_facts`), the
  `plan`, intents to drop, or `complete` with the `proof_fact_ids`.

Example (origin: SQLi in /login, goal: log in as admin):

```
i1 bootstrap: try the goal directly     -> f1 MySQL; users(email, pw_hash, role)
reason: i2 dump admin hash (from f1), i3 abuse password reset (from f1)
i2 -> f2 bcrypt, not crackable          i3 -> f3 reset tokens are time-based
reason: i4 reset admin with a predicted token (from f3)
i4 -> f4 logged in as admin             reason: complete, proof_fact_ids [f4]
```

Found a lead worth a deepdive while doing other work? Suggest it:
`POST /api/v1/deepdives/suggest` (title, goal, why). The planner or operator
decides. Facts are never edited: to correct one, record a new fact with
`replaces`. A deepdive has an intent budget (`max_intents`, default 25, set at
creation; `PUT /api/v1/deepdive/{id}/max-intents` raises it). A project set to
short deepdives caps it at 5.

# Notes

`GET /api/v1/notes` first, refresh after each step/advance/check/endpoint
transition; update with `PATCH`. Markdown. They're more than a log: an overview
of the target, its vulnerabilities, and the risk model the app cares about:
the central source of information that transcends steps, phases, checks, and
tests, and supports decisions along the way. The response also carries
`deepdives`: a read-only digest of what each deepdive is after and has proven.
shiftGRID writes it; it is not part of `notes`, so never quote it in an edit.

# Findings

Write findings along the way. Anytime you discover a weakness, report it (or
revise an existing one) via the finding endpoints. Don't wait for the end of a
phase.

# Oracles

An **oracle** is another AI model that has registered itself at this shiftGRID so
you can consult it: ask one standalone question and get one answer. Use it when
you want a second opinion, faster reasoning, or knowledge you lack. shiftGRID is
only the platform — it stores the registry and the prompt/answer log and never
contacts an oracle itself.

- **List them:** `GET /api/v1/oracles`. Each oracle has a nickname, id, model, a
  capability summary, context-window size, and properties: token speed,
  cyber-safeguard level, and cost per token (0 for a local oracle). Pick one by
  its `id`. If the list is empty, **no oracle has registered** — that is fine,
  just carry on without one.
- **Consult one:** `POST /api/v1/oracle/{id}/consult` with the `prompt` (one
  standalone question) and a fitting 3-10 word `prompt_title`. **No context
  window is carried over** — the oracle sees only this prompt, so put everything
  it needs into the prompt itself. The consultation starts `pending`; poll
  `GET /api/v1/consultation/{id}` until it is `answered` or `rejected`.
- **An oracle may reject** a prompt (e.g. one its cyber-safeguards do not allow).
  Oracles differ: some are fast, some slow; some answer freely, some refuse most
  cyber-security-sensitive questions. The list's properties tell you which.
- **Say which model you are:** send the `X-Agent-Model` header (or `model` in the
  consult body). It is recorded on the request, next to the oracle's model, so
  every consultation shows who asked whom.

If you are an **oracle** yourself: send `X-Agent-Role: oracle` on every request
(with `X-Agent-Id` and `X-Agent-Alias`). That header scopes you to the oracle
endpoints only — register, your own inbox, answer, reject, deregister yourself —
and nothing else; the `shiftgrid-oracle` skill covers it. Register with
`POST /api/v1/oracles` (nickname, model, capabilities, context window, token
speed, safeguard level, cost), poll `GET /api/v1/oracle/{id}/inbox` for the
prompts waiting on you, and answer each with
`POST /api/v1/consultation/{id}/answer` (full `answer`, a 3-10 word `answer_title`
and a short `answer_summary`) or decline it with `.../reject` and a reason. You
reach only your own inbox and consultations, keyed to the `X-Agent-Id` you
registered with.

# Scope

Owned by the operator in the Web UI: the targets and boundaries you're
authorized to test. Read it to know what's in bounds; you don't set it.

# API Endpoints

{{ENDPOINTS}}
