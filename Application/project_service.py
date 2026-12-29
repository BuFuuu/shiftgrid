from __future__ import annotations

import json
import re
import time
import uuid
from pathlib import Path

from Domain import (
    Project,
    Workflow,
    Checklist,
    NoProjectLoadedError,
    EFFORT_LEVELS,
    EFFORT_MAX,
    EFFORT_POINTS,
    LEADS_POINTS,
    LEAD_KINDS,
    EVIDENCE_DIRS,
    effort_level,
    ensure_builtin_checks,
    _now,
)

RECENT_FILE = ".recent.json"
RECENT_LIMIT = 10


SLUG_RE = re.compile(r"[^a-z0-9_-]+")


def _slug(name: str) -> str:
    return SLUG_RE.sub("-", name.lower()).strip("-") or "project"


class ProjectService:
    """Holds the currently loaded project for the session."""

    def __init__(
        self,
        default_base: Path,
        workflows: dict[str, Workflow],
        checklists: dict[str, Checklist],
        repository,
        lock_scope_on_create: bool = False,
        notes_template: str = "",
    ):
        self._lock_scope_on_create = lock_scope_on_create
        self._notes_template = notes_template
        self.default_base = Path(default_base).expanduser().resolve()
        self.default_base.mkdir(parents=True, exist_ok=True)
        self.workflows = workflows
        self.checklists = checklists
        # Ids loaded from the Workflows/ and Checklists/ folders at startup. An
        # extension may register more (e.g. per-project custom definitions) into
        # the dicts above; pickers offer only these built-ins.
        self.builtin_workflow_ids = frozenset(workflows)
        self.builtin_checklist_ids = frozenset(checklists)
        self._repo = repository
        self._project: Project | None = None

    def _translate(self, path: str | Path) -> Path:
        """A user-entered project path as a Path (paths are used as given)."""
        return Path(str(path))

    @property
    def current(self) -> Project:
        if self._project is None:
            raise NoProjectLoadedError("no project loaded")
        return self._project

    @property
    def is_loaded(self) -> bool:
        return self._project is not None

    def workflow_for(self, project: Project) -> Workflow:
        wf = self.workflows.get(project.workflow_id)
        if wf is None:
            raise ValueError(f"workflow {project.workflow_id} not loaded")
        return wf

    def checklist_for(self, workflow: Workflow) -> Checklist:
        cl = self.checklists.get(workflow.checklist_id)
        if cl is None:
            raise ValueError(f"checklist {workflow.checklist_id} not loaded")
        return cl

    def save(self, project: Project) -> None:
        self._repo.save(project)

    def source_checklist(self, project: Project) -> Checklist:
        """The checklist file a project was made from. A project doesn't store which
        one, so take the one that covers most of its checks (the smallest of those)."""
        ids = {c["id"] for c in project.checklist}
        return max(self.checklists.values(), key=lambda c: (len(ids & c.items.keys()), -len(c.items)))

    # ---- effort (the cost options on the Scope page) ----

    def _fast_cuts(self, project: Project) -> tuple[set[str], set[tuple[str, str]]]:
        """What the fast version of this project leaves out: the checks with
        "risk_potential": "low" in its checklist file (low or informational issues
        that rarely matter) and the steps marked "full_only" in its workflow file (bookkeeping
        and second passes). Everything unmarked stays."""
        steps = {
            (phase["id"], step.get("id") or step.get("check"))
            for phase in self.workflow_for(project).phases
            for step in phase.get("steps", [])
            if step.get("full_only")
        }
        return self.low_risk_checks(project), steps

    def low_risk_checks(self, project: Project) -> set[str]:
        """The project's checks that are low-risk. The risk lives in the checklist
        file, not in the project's copy of a check."""
        ids = {c["id"] for c in project.checklist}
        source = self.source_checklist(project)
        return {cid for cid, i in source.items.items() if cid in ids and i.get("risk_potential") == "low"}

    # ---- leads ----

    def sync_lead(self, project: Project, check_id: str, endpoint_id: str | None = None, status: str | None = None,
                  create: tuple[str, ...] = LEAD_KINDS) -> dict:
        """To call after every change to a check's result, before saving: suggests a
        deepdive and an oracle for it, or takes them back (Domain/project/leads.py)."""
        return project.sync_lead(check_id, endpoint_id, check_id in self.low_risk_checks(project), status, create)

    def oracle_registered(self, project: Project) -> None:
        """Checks that got their result before there was an oracle get their consultation now."""
        project.sync_all_leads(self.low_risk_checks(project), create=("consultation",))

    def effort(self, project: Project) -> dict:
        """The five cost options, their points and the level they add up to."""
        on = {
            "notes": project.notes_required,
            "deepdives": project.full_deepdives,
            "agents": project.multi_agent,
            "coverage": project.full_coverage,
            "leads": project.auto_leads != "off",
        }
        # Nothing to cut: the option is fixed on "full".
        cuts = self._fast_cuts(project)
        locked = not any(cuts)
        if locked:
            on["coverage"] = True
        points = sum(p for key, p in EFFORT_POINTS.items() if on[key] and key != "leads")
        points += LEADS_POINTS[project.auto_leads]
        level = effort_level(points)
        return {
            "options": [
                {
                    "key": key, "on": on[key], "points": p,
                    "locked": locked and key == "coverage",
                    "unset": key == "agents" and not project.agent_mode_set,
                }
                for key, p in EFFORT_POINTS.items()
            ],
            "checks": {
                "skipped": project.skipped_checks(cuts[0]),
                "low_risk": sum(c["id"] in cuts[0] for c in project.checklist),
                "total": len(project.checklist),
            },
            "points": points,
            "max": EFFORT_MAX,
            "level": level,
            "name": EFFORT_LEVELS[level][1],
            "auto_leads": project.auto_leads,
        }

    def set_effort(self, project: Project, key: str, value: bool | str) -> None:
        """`value` is on or off; for leads it is one of AUTO_LEADS_MODES."""
        if key == "leads":
            project.set_auto_leads(value)
            project.sync_all_leads(self.low_risk_checks(project))
        elif key == "notes":
            project.set_notes_required(value)
        elif key == "deepdives":
            project.set_full_deepdives(value)
        elif key == "agents":
            project.set_multi_agent(value)
        elif key == "coverage":
            checks, steps = self._fast_cuts(project)
            if not checks and not steps:
                raise ValueError("this workflow has only one version")
            project.set_full_coverage(value, self.workflow_for(project), checks, steps)
        else:
            raise ValueError(f"unknown option {key!r}")

    # ---- recent projects ----

    def _recent_path(self) -> Path:
        return self.default_base / RECENT_FILE

    def _display_path(self, folder: Path) -> str:
        """The folder path as shown to the operator."""
        return str(folder)

    def recent_projects(self) -> list[dict]:
        path = self._recent_path()
        if not path.exists():
            return []
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError):
            return []
        if not isinstance(data, list):
            return []
        # Drop entries whose project folder no longer exists, so the recent
        # list never offers a project that can't be opened.
        existing = [e for e in data[:RECENT_LIMIT] if self._project_exists(e.get("path"))]
        return existing

    def _project_exists(self, display_path: str | None) -> bool:
        if not display_path:
            return False
        try:
            folder = self._translate(display_path).expanduser().resolve()
        except OSError:
            return False
        return self._repo.exists(folder)

    def _forget_recent(self, folder: Path) -> None:
        target = str(folder.resolve())
        recent = []
        for entry in self.recent_projects():
            try:
                entry_path = str(self._translate(entry.get("path", "")).expanduser().resolve())
            except OSError:
                entry_path = ""
            if entry_path != target:
                recent.append(entry)
        try:
            with open(self._recent_path(), "w", encoding="utf-8") as f:
                json.dump(recent[:RECENT_LIMIT], f, indent=2)
        except OSError:
            pass

    def _record_recent(self, project: Project) -> None:
        entry = {
            "id": project.id,
            "name": project.name,
            "workflow": project.workflow_id,
            "path": self._display_path(project.folder),
            "opened_at": int(time.time()),
        }
        recent = [e for e in self.recent_projects() if e.get("path") != entry["path"]]
        recent.insert(0, entry)
        recent = recent[:RECENT_LIMIT]
        try:
            self.default_base.mkdir(parents=True, exist_ok=True)
            with open(self._recent_path(), "w", encoding="utf-8") as f:
                json.dump(recent, f, indent=2)
        except OSError:
            pass

    def find_existing_project(self) -> Path | None:
        """Single-project bootstrap: the most recently modified project folder
        under the projects dir (or the dir itself), or None if there is none."""
        candidates = []
        if self._repo.exists(self.default_base):
            candidates.append(self.default_base)
        if self.default_base.exists():
            for child in self.default_base.iterdir():
                if child.is_dir() and self._repo.exists(child):
                    candidates.append(child)
        if not candidates:
            return None
        return max(candidates, key=lambda p: p.stat().st_mtime)

    def open(self, folder_path: str | Path) -> Project:
        if self._project is not None:
            raise RuntimeError("a project is already loaded; restart to switch")
        folder = self._translate(folder_path).expanduser().resolve()
        return self._load(folder)

    def _load(self, folder: Path) -> Project:
        """Make the project in `folder` the loaded one."""
        project = self._repo.load(folder)
        wf = self.workflows.get(project.workflow_id)
        if wf is None:
            raise ValueError(f"project references unknown workflow: {project.workflow_id}")
        if wf.phase(project.current_phase) is None:
            # The project stands in a phase its workflow no longer has (the old
            # opening scope phase): go on with the first one.
            project.data["current_phase"] = wf.phases[0]["id"]
        self._project = project
        self._record_recent(project)
        return project

    def create(
        self,
        name: str,
        workflow_id: str,
        scope: list[str],
        initial_endpoints: list[dict] | None = None,
        base_path: str | Path | None = None,
        checklist_id: str | None = None,
    ) -> Project:
        wf = self.workflows.get(workflow_id)
        if wf is None:
            raise ValueError(f"unknown workflow {workflow_id}")
        # The operator may pick a checklist independently of the workflow's
        # default; fall back to the workflow's checklist when none is chosen.
        if checklist_id:
            cl = self.checklists.get(checklist_id)
            if cl is None:
                raise ValueError(f"unknown checklist {checklist_id}")
        else:
            cl = self.checklist_for(wf)
        base = self._translate(base_path).expanduser().resolve() if base_path else self.default_base
        base.mkdir(parents=True, exist_ok=True)
        slug = _slug(name)
        pid = f"{slug}-{uuid.uuid4().hex[:6]}"
        folder = base / pid
        if folder.exists():
            raise ValueError("project folder already exists")
        folder.mkdir(parents=True)
        # Evidence folders, one per kind (workflow / checklist / endpoints /
        # findings). Pre-created so the project layout is visible from the start.
        for evidence_dir in EVIDENCE_DIRS:
            (folder / evidence_dir).mkdir()

        checklist = []
        for item in cl.to_dict().get("items", []):
            checklist.append({
                "id": item["id"],
                "phase": item.get("phase", "checklist"),
                "title": item["title"],
                "category": item.get("category", "uncategorized"),
                "category_name": item.get("category_name", "Uncategorized"),
                "scope": item.get("scope", "global"),
                "repeatable": item.get("repeatable", False),
                "runs": item.get("runs", 1),
                "produces_endpoints": item.get("produces_endpoints", False),
                "description": item.get("description", ""),
                "examples": item.get("examples", ""),
                "results": {},
            })

        data = {
            "id": pid,
            "name": name,
            "workflow": workflow_id,
            "scope": list(scope),
            "scope_locked": self._lock_scope_on_create,
            "credentials": [],
            "context": "",
            "current_phase": wf.phases[0]["id"],
            "endpoints": [],
            "checklist": checklist,
            "workflow_steps": {},
            "workflow_phases": {wf.phases[0]["id"]: {"advanced_at": _now()}},
            "findings": [],
            "details": "",
            "notes": self._notes_template,
            "notes_required": True,
            "multi_agent": False,
            "created_at": _now(),
            "updated_at": _now(),
        }
        # Add the built-in free-testing per-endpoint check before endpoints are
        # created, so initial endpoints get it assigned like any per-endpoint check.
        ensure_builtin_checks(data)
        project = Project(folder, data)
        for a in initial_endpoints or []:
            project.add_endpoint(
                a["name"],
                a.get("type", "host"),
                source="initial",
                observations=a.get("observations", ""),
            )
        self._repo.save(project)
        self._project = project
        self._record_recent(project)
        return project
