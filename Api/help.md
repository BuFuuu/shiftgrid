# ShiftGrid API

ShiftGrid is a workflow/checklist-driven pentest project runner. A human
operator owns scope via the Web UI; a pentester AIs drive the test
through the API.

**Identify yourself first.** ShiftGrid is worked concurrently, so every request
(except this one and `GET /api/v1/agent-id`) must carry `X-Agent-Id` and
`X-Agent-Alias` headers — calls without them are rejected. `GET /api/v1/agent-id`
mints an id and explains how to pick an alias and persist both (it also tells
restarted agents and subagents what to do). Do that before anything else.

Start here: `GET /api/v1/workflow/now` — the current step's full detail and the
next action to take. There are phases like recon, checklist-work, free-testing
etc.; each phase has different steps.

Notes (short-term memory for the test): `GET /api/v1/notes` — read first,
refresh after each step/advance/check/endpoint transition. Use Markdown for them.
They should provide an overview of the target, vulnerabilities, and workflow observations. However, they should be more than just a log of the test. They should also support important decisions and help resolve issues an agent might encounter during testing. So they have this holistic view of the test which cares about the question what is the risk model the app cares about. They are the central source of information that transcends steps, phases, checks, and tests.

Write findings along the way. Anytime you discover a weakness, report it or change an existing one wtih /api/v1/finding/{finding_id}.

**One item at a time (focus).** Every step, global check and endpoint you work on is
claimed (`focused`) by you, so concurrent agents see what's in progress. You don't
need a separate call for it: your first write to a pending step/check (or to a
check of a `todo` endpoint) claims it for you. You can hold only one step, one
global check and one endpoint at a time — writing to a second one is rejected until
you finish or release the first. (Setting `focused` explicitly still works.)

Add raw_captures to workflow steps, check and findings when ever a tool produced meaning full output or you want to add evidence like a raw file or a screenshot to your observations. Do not skip this step. It is part of the loops! Never upload information that basically just repeat the observation.

Endpoint lists and checklists stay workable — and resettable — in any phase; the workflow itself stays linear and gated to have a good mix of flexibility and structured work.

**Runs (repeat count).** A phase, global check, or endpoint can be set to run more
than once for a deeper dive (`runs`: an int, default 1 = once, or `"indefinite"`).
When you finish a check / mark an endpoint tested / advance a phase that still has
runs left, it does not settle: it resets to its starting state (status back to
pending/todo, observations kept) and the response says `"finished": false,
"looped": true` with a message telling you it is not finished yet and to work
through it again, harder, using what you learned last time. On the final
run it settles normally. The operator's "Try harder" switches are shortcuts: the
one on the checklist page adds one run (+1) to every global check, the one on the
endpoints page adds one run (+1) to every endpoint.

Full OpenAPI spec: `/api/v1/openapi.json` · interactive docs: `/api/v1/docs`.

**Raw captures are file uploads** (`multipart/form-data`) — send the file bytes as
the `file` field, never base64 or JSON. E.g. `curl -F file=@nmap.txt -F source_type=tool_output
-F description=... -F this_really_is_raw_capture_and_not_an_ai_script=true -F agent_composed=false .../raw-captures`.

# Agent Workflow Loop
     
1. GET /api/v1/notes  — read the pentest notes for ongoing context
2. GET /api/v1/workflow/now  — see the current step + next action
3. choose the step to work on (prioritize pending steps). Your first write to it claims it.
3. action: do the work in your environment. For every command you run, record its UTC timestamp at execution time (`date -u +%Y-%m-%dT%H:%M:%S.%3NZ`), a ~10-word *why*, and the exact command line
4. PUT /api/v1/workflow/phases/{phase_id}/steps/{step_id}  — set observations and status (done|skipped), or send both on the finish call (step 6) instead (capped at 200 words) (Use newlines to separate thoughts, `**bold**` for key findings, `*italic*` for emphasis, and `# heading` for section labels)
5. POST /api/v1/workflow/phases/{phase_id}/steps/{step_id}/raw-captures (not mandatory but very important)  — attach raw tool output, screenshots, captured HTTP responses, etc. NEVER for anything you wrote, narrated, summarized, or wrapped
6. POST /api/v1/workflow/phases/{phase_id}/steps/{step_id}/finish  — moves /workflow/now to the next step. Body may also carry `status` and `observations`. Body: `{"command_log": [{"ts": "2026-11-11T14:03:22.481Z", "title": "Check which TLS versions the server accepts", "command": "nmap -Pn -p 443 --script ssl-enum-ciphers host"}]}` — every command you executed for this step, verbatim (the operator audits it). Ran a script you wrote? Write it to a file first (`cat > probe.py <<'EOF'`, not an inline heredoc), upload it with `curl -F file=@probe.py .../steps/{step_id}/scripts` (returns its sha256 — the source costs no tokens), find the 2-5 lines that matter with `grep -n`, and add `"script": {"sha256": "<from upload>", "key_lines": [{"line": 14, "why": "TLS handshake with chosen SNI", "values": "7 SNIs: a.x, b.x, ..."}]}`. When notes_required=true, also carry notes_old_string + notes_new_string
[7. optional: PATCH /api/v1/notes  — include insights from this step (optional, only when notes_required=false)]
8. only when phase_complete=true: POST /api/v1/workflow/advance (advancing never requires a notes diff, even when notes_required=true — PATCH /api/v1/notes separately if you have context to record; a multi-run phase resets its steps to pending and loops instead of advancing — the `next` hint shows `(run N/M)`; see Runs)

# Work-on-Checklist phase loop

During the "Work on Checklist" phase, advance only after every global-scope check has been focused, worked on, and finished. Loop per check:

1. GET /api/v1/checklist/filter?status=pending&scope=global  — pick one global-check that is still pending (unfocused ones first)
2. GET /api/v1/check/{check_id}  — read its full detail
3. do the work in your environment
4. POST /api/v1/check/{check_id}/raw-captures  — attach raw tool output (your first write claims the check for you)
5. POST /api/v1/check/{check_id}/finish `{"status": "...", "observations": "..."}`  — record the result and finish in one call. Status: passed, vulnerable, warning, failed, not applicable (be precise! `passed` = ran and target is fine; `vulnerable` = confirmed vuln; `warning` = suspicious-unconfirmed; `failed` = could not run; `not applicable` = doesn't apply, observations required). When notes_required=true and the status is passed|warning|vulnerable, carry notes_old_string + notes_new_string here. (You can still use PUT .../observations and PUT .../status separately and then finish with an empty body.) A multi-run check answers `finished: false, looped: true` and is back to pending for the next run; see Runs.
6. PATCH /api/v1/notes  — optional, only when notes_required=false

# Work-on-Endpoints phase loop

During the "Work on Endpoints" (`endpoint_testing`) phase, advance only after every endpoint is either `tested` or `out-of-scope`. Each endpoint walks this guarded state machine:  out-of-scope <-> todo  <->  focused  ->  (decide checks  ->  !actually execute testing here!)  ->  tested

"Decide checks" does NOT mean adding/removing checks (the operator curates the check set in the Web UI). It means: think through EVERY check assigned to this endpoint and decide whether it applies here. You send all decisions in one call; nothing can be recorded on the endpoint's checks before that.

`reopen` sends an endpoint back to `todo` from any state (tested, focused or out-of-scope) so it can be worked again.

Guards: `focused` requires a feature group; `tested` requires checks decided + every per-endpoint check non-pending + endpoint observations.

[0: PUT /api/v1/endpoint/{endpoint_id}/feature-group]
[0: GET /api/v1/endpoint/{endpoint_id}]  — its `checklist_links` lists the assigned checks
1. POST /api/v1/endpoint/{endpoint_id}/checks-adjusted  — one decision per assigned check: `{"decisions": [{"check_id": "sqli", "run": true}, {"check_id": "xxe", "run": false, "reason": "endpoint takes JSON only, no XML parser"}]}`. Every assigned check needs exactly one decision; run=false needs a reason (it becomes the check's observation, status `not applicable`). This also claims the endpoint for you (you can hold one endpoint at a time; POST .../focus still works).
2. For each check you decided to run: do the work now! It's testing time! Test one check at a time.
3. PUT /api/v1/check/{check_id}/status with `endpoint_id`, `observations` and `command_log` in one call (notes diff as in the checklist loop). passed|warning|vulnerable REQUIRE `command_log`: every command you ran for THIS check, each with the UTC time you ran it. Commands that ran before the previous check on this endpoint was recorded are rejected — they belong to another check. Scripts go inline: `"script": {"name": "probe.py", "source": "...", "key_lines": [...]}`. The response's `next` names the next pending check. Read a single per-endpoint check with GET /api/v1/check/{check_id}?endpoint_id=…
4. POST /api/v1/endpoint/{endpoint_id}/finish `{"observations": "..."}`  — marks it tested; observations may be sent here. Its `next` points at the next candidate. A multi-run endpoint answers `finished: false, looped: true` and is back to todo for the next run (decide its checks again); see Runs.
- POST /api/v1/endpoint/{endpoint_id}/unfocus  — hand an endpoint back without finishing it (a notes diff is optional).

# API Endpoints

{{ENDPOINTS}}
