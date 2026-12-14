# ShiftGrid API

ShiftGrid is a workflow/checklist-driven pentest project runner. A human
operator owns scope via the Web UI; a pentester AI drives the test through the
API.

**It's a platform:** use the pieces in any order (the workflow order works best).

**Identify yourself first.** ShiftGrid is worked concurrently, so every request
must carry `X-Agent-Id` and `X-Agent-Alias` headers (calls without them are
rejected). `GET /api/v1/agent-id` mints an id. Do that before anything else.

Start here: `GET /api/v1/workflow/now` — the current step's full detail and the
next action to take. There are different phases like recon, checklist-work,
free-testing, etc.; each phase has different steps.

**Follow the `next` hint.** Most responses include a `next` object naming the
recommended next call (method + path) — e.g. `focus_step`, `work_next_check`,
`finish_endpoint`. It's the quickest way to stay on the happy path.

**Claim before you work (focus).** ShiftGrid is worked concurrently, so *before*
you start on a step, global check, or endpoint, claim it by setting its status to
`focused`. That records you as `focused_by`, so other agents (and the operator)
see it's taken and don't duplicate your work — and the write-your-result calls
are refused until it's claimed. You can hold one of each at a time; finish or
release it (set it back to `pending`) before claiming another.

**Note-taking is often enforced.** Many projects set `notes_required=true` (new
projects do by default). When it's on, every commit — a step's done/skipped, a
check's result, an endpoint's finish — must also carry a notes diff
(`notes_old_string` + `notes_new_string`) or it's refused with 409. (Advancing a
phase never needs one; `PATCH /api/v1/notes` separately if you have context to
record.)

**Raw captures are file uploads** (`multipart/form-data`) — send the file bytes
as the `file` field (never base64 or JSON) with a `source_type` of `tool_output`,
`screenshot`, `log`, `raw_response`, `config`, `file_content` or `other`. Attach
them to steps, checks, and findings whenever a tool returns meaningful output or
you have evidence like files or screenshots. Don't skip this — it's part of the
loop. But never attach anything you wrote, narrated, or summarized.

**Runs** repeat a phase, check, or endpoint for deeper investigation.

Full OpenAPI spec: `/api/v1/openapi.json` · interactive docs: `/api/v1/docs`.

The UI has six pages; each maps to a part of the API.

# Workflow

The spine of the test. `GET /api/v1/workflow/now` hands you the current step and
the next action — work the phase's steps in the order it gives them (there's
nothing to choose). Per step:

1. **Claim it first:** `PUT /api/v1/workflow/phases/{phase_id}/steps/{step_id}`
   with `{"status": "focused"}` — before you start, so other agents see it's
   taken (one focused step per agent).
2. Do the work in your environment. For every command, note its UTC timestamp, a
   ~10-word *why*, and the exact command line.
3. `PUT .../steps/{step_id}` — record `observations` (capped at 200 words; use
   newlines, `**bold**`, `*italic*`, `# heading`).
4. `POST .../steps/{step_id}/raw-captures` — attach raw tool output, screenshots,
   captured responses. Important, not for anything you wrote.
5. `PUT .../steps/{step_id}` — set `status` to **done** (or **skipped**). That's
   the commit: it completes the step and `/workflow/now` moves to the next one —
   there is no separate finish call. Send `command_log` with it — a list of
   `{"ts", "title", "command"}` objects, one per command you ran: `ts` (UTC
   ISO-8601 with milliseconds), `title` (the ~10-word *why*), `command` (the exact
   line). The operator audits it. Scripts you wrote go in as an uploaded file
   referenced by its hash, not pasted inline (see docs).
6. When `phase_complete=true`: `POST /api/v1/workflow/advance`. (A multi-run
   phase resets its steps to pending and loops instead — the `next` hint shows
   `(run N/M)`.)

# Checklist

Global-scope checks for the project — workable any time, though the "Work on
Checklist" phase is built around them and completes once every global check has
been worked and settled. Loop per check:

1. `GET /api/v1/checklist/next` (or
   `GET /api/v1/checklist/filter?status=pending&scope=global`) — take the next
   pending global check, and read it with `GET /api/v1/check/{check_id}`.
2. **Claim it:** `PUT /api/v1/check/{check_id}/status` with `{"status":
   "focused"}` — before working (one focused check per agent).
3. Do the work; attach raw captures.
4. `PUT /api/v1/check/{check_id}/status` with a result `status` + `observations`
   in one call. Giving a result status IS the commit (no separate finish);
   refused without observations. Be precise:
   - **passed** — ran and target is fine
   - **vulnerable** — confirmed vuln
   - **warning** — suspicious, unconfirmed
   - **failed** — could not run
   - **not applicable** — doesn't apply (observations still required)

   A global check's evidence goes in `observations` + raw captures — no
   `command_log` (that's only for per-endpoint check results, below).

# Endpoints

Concrete targets, tested one by one — workable any time, though the "Work on
Endpoints" (`endpoint_testing`) phase is built around them and completes once
every endpoint is `tested` or `out-of-scope`. An endpoint's `name` is a bare URL
or host (no spaces) — record the HTTP method in its observations. Each endpoint
walks a guarded state machine:

`out-of-scope ⇄ todo ⇄ focused → (decide checks → execute the testing) → tested`

"Decide checks" does **not** mean adding/removing checks (the operator curates
the set in the Web UI). It means thinking through every check assigned to the
endpoint and deciding whether it applies — all decisions in one call, before
anything can be recorded on its checks. `reopen` sends an endpoint back to `todo`
from any state. Guards: `focused` needs a feature group; `tested` needs checks
decided, every per-endpoint check non-pending, and endpoint observations.

1. **Claim it:** put the endpoint in a feature group (`PUT …/feature-group`,
   using a group id from `GET /api/v1/feature-groups`), then `POST …/focus`.
   Focusing claims the endpoint — its per-endpoint checks are claimed with it, so
   they're never focused individually.
2. `POST /api/v1/endpoint/{endpoint_id}/checks-adjusted` — one decision per
   assigned check (`run: true`, or `run: false` with a reason, which marks it
   `not applicable`).
3. For each check you run: test it, then `PUT /api/v1/check/{check_id}/status`
   with `endpoint_id`, `observations` and `command_log` (same result statuses as
   the checklist). `passed`/`warning`/`vulnerable` require `command_log`, and each
   command's `ts` must fall inside this check's window (after you adjusted the
   endpoint's checks) — so run the check live here rather than reusing timestamps
   from recon.
4. `POST /api/v1/endpoint/{endpoint_id}/finish` with observations — marks it
   `tested`. If you already seeded the endpoint's observations, `finish` (like any
   observation overwrite) asks you to resend with `base_observations` set to the
   current text — the refusal returns that text. (`unfocus` hands it back without
   finishing.)

# Notes

`GET /api/v1/notes` first, refresh after each step/advance/check/endpoint
transition; update with `PATCH`. Markdown. They're more than a log: an overview
of the target, its vulnerabilities, and the risk model the app cares about —
the central source of information that transcends steps, phases, checks, and
tests, and supports decisions along the way.

# Findings

Write findings along the way. Anytime you discover a weakness, report it (or
revise an existing one) via the finding endpoints — don't wait for the end of a
phase.

# Scope

Owned by the operator in the Web UI: the targets and boundaries you're
authorized to test. Read it to know what's in bounds; you don't set it.

# API Endpoints

{{ENDPOINTS}}
