"""Management extension: multi-project management, the Scope hub and credentials.

Adds the Projects page (list / switch / backup / delete, custom per-project
workflow + checklist), the Scope page (scope, project details, timezone,
notes-required toggle, credentials), the credentials API, and the admin-agent
projects API (gated by ALLOW_ADMIN_AGENTS, default off).

Wired in by `app.py` via `create_app(**factory_kwargs())`.
"""
from pathlib import Path

from Server.start_message import bold, warn

from .credentials_api import router as credentials_router
from .managed_project_service import ManagedProjectService
from .management_routes import management_bp
from .nav import EXTRA_NAV
from .projects_api import router as projects_router, admin_agents_enabled
from .scope_routes import scope_bp

_HERE = Path(__file__).resolve().parent


def factory_kwargs() -> dict:
    """The `create_app` knobs this extension sets. Lists are fresh copies, so a
    caller stacking another extension on top can extend them in place."""
    return dict(
        project_service_cls=ManagedProjectService,
        extra_blueprints=[management_bp, scope_bp],
        extra_api_routers=[credentials_router, projects_router],
        extra_template_dirs=[str(_HERE / "templates")],
        extra_workflow_dirs=[],
        extra_checklist_dirs=[],
        extra_nav=list(EXTRA_NAV),
        notes_template=(_HERE / "notes-template.md").read_text(encoding="utf-8"),
        project_home="scope_bp.scope",
        projects_view="management.projects",
    )


def startup_banner(edition: str = "") -> None:
    """Print the name (and edition) that is starting. Admin mode adds a warning:
    agents can then create/switch projects and set scope over the API."""
    print(f"\n  {bold('shiftGRID')}{f'  {edition}' if edition else ''}", flush=True)
    if admin_agents_enabled():
        print("  " + warn("Admin agents are ON: agents can create and switch projects "
                          "and set the scope."), flush=True)
