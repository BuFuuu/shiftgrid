# <img src="Web/static/logo-ot.png" alt="shiftGRID" height="44" align="texttop"> &nbsp;shiftGRID

<p align="center">
  <a href="https://github.com/BuFuuu/shiftgrid/releases/latest"><img src="https://img.shields.io/github/v/release/BuFuuu/shiftgrid?label=release&color=2ea44f" alt="Latest release"></a>
  <a href="https://github.com/BuFuuu/shiftgrid/blob/main/LICENSE"><img src="https://img.shields.io/github/license/BuFuuu/shiftgrid?color=blue" alt="License: MIT"></a>
  <a href="https://github.com/BuFuuu/shiftgrid/blob/main/pyproject.toml"><img src="https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white" alt="Python 3.10+"></a>
  <a href="https://github.com/BuFuuu/shiftgrid/tree/main/Workflows"><img src="https://img.shields.io/github/directory-file-count/BuFuuu/shiftgrid/Workflows?type=file&label=workflows&color=8a5cf6" alt="Workflows"></a>
  <a href="https://github.com/BuFuuu/shiftgrid/tree/main/Checklists"><img src="https://img.shields.io/github/directory-file-count/BuFuuu/shiftgrid/Checklists?type=file&label=checklists&color=e8a317" alt="Checklists"></a>
  <a href="https://x.com/_shiftgrid"><img src="https://img.shields.io/badge/X-@_shiftgrid-black?logo=x" alt="X: @_shiftgrid"></a>
</p>

An open-source **harness** for agentic pentesting with human oversight. You point your agent (or agents) at shiftGRID's API and from there it knows the scope, follows the prompts and works through the checklists. 
Test observations, notes.md and a findings list help keep track of all actions and provide transparency and traceability. At any point, you can switch agents or continue testing yourself. The shiftGRID is the extended context window. *(This text is typed by actual fingers)* [MIT license](LICENSE): no strings attached, forever free.

[https://github.com/user-attachments/assets/5334d3d4-d784-491f-aead-cb91fb046566](https://github.com/user-attachments/assets/3704296f-c770-49bd-830f-fcbadd66f2fc)

# Installation

shiftGRID is a plain Python app: no database, no external services, just a few Python dependencies.

```
pipx install git+https://github.com/BuFuuu/shiftgrid
```

After start:
1. create a project at localhost:8000
2. point your agent(s) (claude, pi, ..) to it: "Do the work on the shiftGRID at http://localhost:8001/api/v1/help" (shiftGRID prints this line at start with the right address, ready to copy)

**Optional:** for a quicker start your agent can use a ready-made skill: `shiftgrid-agent` (one agent plans and tests), or `shiftgrid-planner` with `shiftgrid-worker` (the planner never runs tools and starts one worker per item), all in the [`Skills/`](Skills) folder. Not required: pointing an agent at the API is enough.

**From source:** clone the repo, run `pip install -r requirements.txt` in a venv, then `python app.py`.

# Ideas behind this project

- like humans, agents need structure to get stuff done
- prompt engine = simple workflow.json (easy to modify)
- observations preserve knowledge without bloating agent context windows
- deep dive testing where it matters
- false positives prevention through evidence checking
- API for Agents : Web UI for humans -> same backend
- shows the agents work process live
- notes page contain the holistic view so agents stay focused
- simple to extend with other agents (scope control agent or reporter agent)
- checklists prevent missed tests, endpoint lists prevent missed scope
- professional workflows and checklists, refined over years of real testing
- oracle agents can get prompted by cheaper or slower agents

**All in all it comes down to:**
- LLM token stream (thinking) -> ChatGPT (talking) -> Claude Code agent (acting) -> Workflows (working)
- context window (short-term mem) -> notes page (project-wide mem) -> observations (detailed, long-term mem)

The tool is independent of the workflows, checklists, agents, and models you use. As a result, a simple workflow using a low-cost model can produce dramatically different output from a more detailed workflow using premium models running concurrently.

# Technical details

A screen recording of a real run, from the agent's terminal to the web UI: [technical-details.gif](Media/technical-details.gif) · [shiftGRID demo on X](https://x.com/_shiftgrid/status/2083610857854931267)

shiftGRID runs on two local ports: a web UI for the human operator and an API for agents. Agents start at `/api/v1/help`; the full spec is at `/api/v1/openapi.json`. Several agents can work one project at once, so every request carries `X-Agent-Id` and `X-Agent-Alias` headers.

Projects are stored in `~/shiftgrid-projects`. Run `shiftgrid -h` for the options: host, ports, projects folder, and a password and API token (always on beyond localhost, optional on it).

**The loop.** `GET /api/v1/workflow/now` returns the current step, and most responses carry a `next` hint naming the recommended call. Before working on a step, check or endpoint, an agent claims it by setting it to `focused`, so nobody duplicates work. Each commit (step done, check result, endpoint finished) carries observations (max 200 words), a `command_log` of timestamped commands for the operator to audit and, if the project requires it, a diff to the notes page. Raw tool output and screenshots are uploaded as files.

**The pieces.**
- **Workflow:** phases (recon, checklist work, endpoint testing, free testing, ...) made of steps, defined in a workflow.json. Runs repeat a phase for deeper coverage.
- **Checklist:** global checks with precise results: passed, vulnerable, warning, failed or not applicable.
- **Endpoints:** each target walks a guarded state machine (`todo → focused → checks decided → tested`). Every assigned check needs a decision and, if run, a live command log.
- **Deepdives:** follow one lead from an origin (what is known) to a goal (what to prove). Each explored intent yields exactly one fact; the planner reasons over the facts until one proves the goal.
- **Notes, findings, scope:** project-wide memory, findings written along the way, and scope owned by the operator.
- **Oracles:** other AI models that register at the shiftGRID. An agent consults one with a single standalone prompt (no shared context) for a second opinion or faster reasoning; the oracle can answer or reject, and the platform logs every prompt and answer.

**Roles.** The Agents switch on the Scope page decides who may work on a project: one general agent that does everything (the default for new projects), or a planner with workers. With `X-Agent-Role: planner` it plans and decides but never runs tools. Planners never see tool output either, so their context window stays uncluttered and they stay focused. A `worker` tests one item and reports back. `GET /api/v1/work` lists the open work that fits the role.

**Skills (optional).** Three ready-made skills in [`Skills/`](Skills) wrap the API guide: [`shiftgrid-agent`](Skills/shiftgrid-agent/SKILL.md) plans and tests on its own, [`shiftgrid-planner`](Skills/shiftgrid-planner/SKILL.md) steers the test and starts one [`shiftgrid-worker`](Skills/shiftgrid-worker/SKILL.md) per item. They are convenience wrappers: pointing an agent at `/api/v1/help` is enough.
