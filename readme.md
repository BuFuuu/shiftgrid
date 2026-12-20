# <img src="Web/static/logo-ot.png" alt="shiftGRID" height="44" align="texttop"> &nbsp;shiftGRID

<p align="center">
  <a href="https://github.com/BuFuuu/shiftgrid/releases/latest"><img src="https://img.shields.io/github/v/release/BuFuuu/shiftgrid?label=release&color=2ea44f" alt="Latest release"></a>
  <a href="https://github.com/BuFuuu/shiftgrid/blob/main/LICENSE"><img src="https://img.shields.io/github/license/BuFuuu/shiftgrid?color=blue" alt="License: MIT"></a>
  <a href="https://github.com/BuFuuu/shiftgrid/blob/main/pyproject.toml"><img src="https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white" alt="Python 3.10+"></a>
  <a href="https://github.com/BuFuuu/shiftgrid/tree/main/Workflows"><img src="https://img.shields.io/github/directory-file-count/BuFuuu/shiftgrid/Workflows?type=file&label=workflows&color=8a5cf6" alt="Workflows"></a>
  <a href="https://github.com/BuFuuu/shiftgrid/tree/main/Checklists"><img src="https://img.shields.io/github/directory-file-count/BuFuuu/shiftgrid/Checklists?type=file&label=checklists&color=e8a317" alt="Checklists"></a>
  <a href="https://x.com/_shiftgrid"><img src="https://img.shields.io/badge/X-@_shiftgrid-black?logo=x" alt="X: @_shiftgrid"></a>
</p>

An open-source **prompt engine** for agentic pentesting with human oversight. You point your agent (or agents) at shiftGRID's API and from there it knows the scope, follows the prompts and works through the checklists. 
Test observations, notes.md and a findings list help keep track of all actions and provide transparency and traceability. At any point, you can switch agents or continue testing yourself. The shiftGRID is the extended context window. *(This text is typed by actual fingers)*

<p align="center">
  <a href="Media/shiftgrid-film.mp4">
    <img src="Media/shiftgrid-film-preview.webp" width="800" alt="shiftGRID film: Shift the blue dot tests a website">
  </a>
</p>

**Ideas behind this project:**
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

**All in all it comes down to:**
- LLM token stream (thinking) -> ChatGPT (talking) -> Claude Code agent (acting) -> Workflows (working)
- context window (short-term mem) -> notes page (project-wide mem) -> observations (detailed, long-term mem)

The tool is independent of the workflows, checklists, agents, and models you use. As a result, a simple workflow using a low-cost model can produce dramatically different output from a more detailed workflow using premium models running concurrently.

# Installation

shiftGRID is a plain Python app: no database, no external services, just a few Python dependencies.

```
pipx install git+https://github.com/BuFuuu/shiftgrid
```

After start:
1. create a project at localhost:8000
2. point your agent(s) (claude, pi, ..) to it: "Do the work on the shiftGRID at http://localhost:8001/api/v1/help"

Projects are stored in `~/shiftgrid-projects`.

**Optional:** for a quicker start your agent can use a ready-made skill — `shiftgrid-agent` (it tests directly) or `shiftgrid-manager` (it delegates to subagents), both in the [`Skills/`](Skills) folder. Not required: pointing an agent at the API is enough.

**From source:** clone the repo, run `pip install -r requirements.txt` in a venv, then `python app.py`.

# Security model
This is a local application bound to 127.0.0.1. One port is used for the API (agent access) and one port for the web UI (human operator access). Separation of agent and human operator privileges is enforced through the port. Human operator authentication is provided by the operating system. Do not expose these ports to the wider network.

**Admin agents:** by default agents cannot create or switch projects or set scope, that stays with the human operator in the web UI. Starting shiftGRID with `ALLOW_ADMIN_AGENTS=true` lets agents do this over the API (`/api/v1/projects`). That breaks the operator/agent separation above, so only enable it when you trust the agent with scope. The startup banner shows a red warning while it is on.

# Technical details

A screen recording of a real run, from the agent's terminal to the web UI: [technical-details.gif](Media/technical-details.gif) · [shiftGRID demo on X](https://x.com/_shiftgrid/status/2083610857854931267)
