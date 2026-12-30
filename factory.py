import copy
import logging
import os
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from a2wsgi import WSGIMiddleware
from fastapi import Depends, FastAPI
from flask import Flask, g
from jinja2 import ChoiceLoader, FileSystemLoader

from Api import api_router, register_exception_handlers
from Api.deps import require_agent
from Api.help import DEFAULT_HELP_TEMPLATE, build_help_router
from Application import ProjectService, activity, presence
from Infrastructure import JsonProjectRepository, load_workflows, load_checklists
from Server.auth import (
    TOKEN_NOTICE, ApiAuth, AuthConfig, LocalOnly, OperatorAuth, is_local_host, listen_host,
)
from Server.start_message import start_message
from Web import web_bp


API_DESCRIPTION = """
shiftGRID is a workflow/checklist-driven pentest project runner.
"""


def _api_port() -> int:
    return int(os.environ.get("API_PORT", 8001))


# live.js polls these constantly; suppress their access-log lines so they don't
# drown the log in near-identical 200s.
_QUIET_ACCESS_PATHS = frozenset({"/project/heartbeat", "/project/presence"})


class _QuietAccessFilter(logging.Filter):
    """Drop access-log records for _QUIET_ACCESS_PATHS.

    uvicorn's record.args is (client_addr, method, full_path, http_version,
    status_code); the path is index 2."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3:
            path = str(args[2]).split("?", 1)[0]
            if path in _QUIET_ACCESS_PATHS:
                return False
        return True


def _quiet_log_config() -> dict:
    """uvicorn's default log config plus _QuietAccessFilter on the access handler.
    uvicorn's own start and stop lines are dropped (start_message says it better);
    its warnings and errors, e.g. a port already in use, still show."""
    from uvicorn.config import LOGGING_CONFIG

    config = copy.deepcopy(LOGGING_CONFIG)
    config.setdefault("filters", {})["quiet_access"] = {
        "()": "factory._QuietAccessFilter",
    }
    access_handler = config.get("handlers", {}).get("access")
    if access_handler is not None:
        access_handler.setdefault("filters", []).append("quiet_access")
    config["loggers"]["uvicorn.error"]["level"] = "WARNING"
    return config


class _OneRequestAtATime:
    """Pure-ASGI middleware: handle one HTTP request at a time across the agent
    API and the operator UI. Both share one in-memory project, and sync routes
    run on a thread pool, so without this, concurrent agents mutate the same
    dicts and write the same JSON files at once (lost updates, check-then-act
    races on focus, and failed saves). Requests are short, so serializing them
    costs nothing noticeable. Both servers run on one event loop (see run()),
    so one asyncio.Lock, created lazily inside that loop, covers both."""

    def __init__(self, app, gate: dict):
        self.app = app
        self.gate = gate

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        lock = self.gate.get("lock")
        if lock is None:
            import asyncio
            lock = self.gate["lock"] = asyncio.Lock()
        async with lock:
            await self.app(scope, receive, send)


def _build_api(service: ProjectService, extra_api_routers=(), help_template=None) -> FastAPI:
    """The agent API (/api/v1) as a FastAPI app. Built twice — operator base and
    the standalone agent server — sharing one `service`.

    help_template: body for GET /api/v1/help; None -> built-in default (Api/help.md)."""
    api = FastAPI(
        title="shiftGRID API",
        description=API_DESCRIPTION,
        version="0.1.0",
        openapi_url="/api/v1/openapi.json",
        docs_url="/api/v1/docs",
        redoc_url=None,
    )
    api.state.service = service
    # The agent guide (GET /api/v1/help) template, also shown in the operator UI.
    api.state.help_template = help_template if help_template is not None else DEFAULT_HELP_TEMPLATE
    api.add_middleware(activity.Recorder, service=service)
    register_exception_handlers(api)
    api.include_router(api_router, prefix="/api/v1", dependencies=[Depends(require_agent)])
    # help router has no agent guard so agents can bootstrap an id first
    # (GET /help, GET /agent-id); every other route requires require_agent.
    help_router = build_help_router(help_template) if help_template is not None else build_help_router()
    api.include_router(help_router, prefix="/api/v1")
    for r in extra_api_routers:
        api.include_router(r, prefix="/api/v1", dependencies=[Depends(require_agent)])
    return api


def _build_flask(
    service: ProjectService,
    root: Path,
    default_projects_dir: str,
    extra_blueprints=(),
    extra_template_dirs=(),
    extra_nav=(),
    single_project=False,
    project_home="web.workflow",
    projects_view="web.landing",
) -> Flask:
    flask_app = Flask(
        __name__,
        template_folder=str(root / "Web" / "templates"),
        static_folder=str(root / "Web" / "static"),
    )
    if extra_template_dirs:
        # Searched first so a caller can override a built-in template by name.
        flask_app.jinja_loader = ChoiceLoader(
            [FileSystemLoader([str(d) for d in extra_template_dirs]), flask_app.jinja_loader]
        )
    flask_app.jinja_env.globals["extra_nav"] = extra_nav
    flask_app.jinja_env.globals["single_project"] = single_project
    # The API page builds its cross-port "Execute" links from this.
    flask_app.jinja_env.globals["api_port"] = _api_port()
    flask_app.secret_key = os.environ.get("SECRET_KEY", "dev-shiftgrid")
    flask_app.config["PROJECT_SERVICE"] = service
    flask_app.config["DEFAULT_PROJECTS_DIR"] = default_projects_dir
    flask_app.config["PROJECT_HOME"] = project_home
    flask_app.config["PROJECTS_VIEW"] = projects_view
    # Without this, each nav does a 304 per /static file and <head> scripts block
    # on them (~500ms/nav). 1-day cache; a changed file gets a new address (?v=), so
    # the browser never goes on using an old one.
    flask_app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 86400

    @flask_app.url_defaults
    def _static_version(endpoint, values):
        if endpoint == "static" and values.get("filename"):
            try:
                values["v"] = int((Path(flask_app.static_folder) / values["filename"]).stat().st_mtime)
            except OSError:
                pass

    def _fmt_dt(ts):
        try:
            ts_int = int(ts or 0)
        except (TypeError, ValueError):
            return ""
        if ts_int <= 0:
            return ""
        # Stored as UTC epoch ints; render in the project's timezone, falling
        # back to Berlin when none is loaded or the name is unknown.
        tz_name = "Europe/Berlin"
        project = service.current if service.is_loaded else None
        if project is not None:
            tz_name = project.timezone or tz_name
        try:
            tz = ZoneInfo(tz_name)
        except ZoneInfoNotFoundError:
            tz = ZoneInfo("Europe/Berlin")
        return datetime.fromtimestamp(ts_int, tz=timezone.utc).astimezone(tz).strftime("%H:%M - %d-%m-%Y")

    flask_app.jinja_env.filters["fmt_dt"] = _fmt_dt
    flask_app.jinja_env.globals["agent_card"] = lambda tag: presence.card_for(
        tag, service.current.id if service.is_loaded else None)

    flask_app.register_blueprint(web_bp)
    for bp in extra_blueprints:
        flask_app.register_blueprint(bp)

    @flask_app.before_request
    def _perf_start():
        g._perf_start = time.perf_counter()

    @flask_app.after_request
    def _perf_server_timing(resp):
        start = getattr(g, "_perf_start", None)
        if start is not None:
            dur_ms = (time.perf_counter() - start) * 1000
            resp.headers["Server-Timing"] = f'total;dur={dur_ms:.1f}'
        return resp

    return flask_app


def create_app(
    project_service_cls=ProjectService,
    extra_blueprints=(),
    extra_template_dirs=(),
    extra_workflow_dirs=(),
    extra_checklist_dirs=(),
    extra_nav=(),
    single_project=False,
    projects_dirname="shiftgrid-projects",
    extra_api_routers=(),
    help_template=None,
    lock_scope_on_create=False,
    notes_template="",
    project_home="web.workflow",
    projects_view="web.landing",
) -> FastAPI:
    root = Path(__file__).parent

    workflows = load_workflows(root / "Workflows")
    for d in extra_workflow_dirs:
        workflows.update(load_workflows(Path(d)))
    checklists = load_checklists(root / "Checklists")
    for d in extra_checklist_dirs:
        checklists.update(load_checklists(Path(d)))
    missing = [wf.checklist_id for wf in workflows.values() if wf.checklist_id not in checklists]
    if missing:
        raise RuntimeError(f"workflow references missing checklist(s): {missing}")

    default_base = Path(os.environ.get("PROJECTS_DIR") or (Path.home() / projects_dirname))
    repository = JsonProjectRepository()
    service = project_service_cls(
        default_base,
        workflows,
        checklists,
        repository=repository,
        lock_scope_on_create=lock_scope_on_create,
        notes_template=notes_template,
    )
    default_projects_dir = str(default_base.expanduser().resolve())

    # Single-project mode: open an existing project at startup so the app comes
    # up already loaded (no project -> landing page handles creation).
    if single_project:
        existing = service.find_existing_project()
        if existing is not None:
            try:
                service.open(existing)
            except (ValueError, OSError):
                pass

    flask_app = _build_flask(
        service,
        root,
        default_projects_dir,
        extra_blueprints=extra_blueprints,
        extra_template_dirs=extra_template_dirs,
        extra_nav=extra_nav,
        single_project=single_project,
        project_home=project_home,
        projects_view=projects_view,
    )

    # Agent-facing API: exposes only /api/v1, no operator UI.
    api_app = _build_api(service, extra_api_routers, help_template=help_template)
    # The operator UI shows the agent guide and the API as agents get them (Web/views/agent_guide.py, api_docs.py).
    flask_app.extensions["shiftgrid.api_app"] = api_app

    # Operator UI only — the API is deliberately NOT mounted here; operator and
    # agent both reach it on the API port. Carries `service` + api_app so run()
    # can serve both from one process.
    operator_app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    operator_app.state.service = service
    operator_app.state.api_app = api_app
    operator_app.mount("/", WSGIMiddleware(flask_app))
    # One gate shared by both apps: UI and API requests never interleave.
    gate: dict = {}
    api_app.add_middleware(_OneRequestAtATime, gate=gate)
    operator_app.add_middleware(_OneRequestAtATime, gate=gate)

    # Beyond localhost (or with --require-auth): password for the UI, bearer
    # token for the API. On loopback: a Host/Origin guard, with or without the
    # password (Server/auth.py). Added last, so they run first: a refused request never
    # reaches the apps or the request lock.
    host = listen_host()
    auth = AuthConfig.from_env(host)
    operator_app.state.auth = auth
    flask_app.jinja_env.globals["auth_enabled"] = auth is not None
    if auth is not None:
        if not os.environ.get("SECRET_KEY"):
            flask_app.secret_key = secrets.token_hex(32)
        api_app.state.token_notice = TOKEN_NOTICE
        api_app.add_middleware(ApiAuth, auth=auth)
        operator_app.add_middleware(OperatorAuth, auth=auth)
    if is_local_host(host):
        # Keep websites in the operator's browser out (DNS rebinding,
        # cross-site form posts). Outermost, so it runs first.
        api_app.add_middleware(LocalOnly)
        operator_app.add_middleware(LocalOnly)
    return operator_app


def run(app: FastAPI) -> None:
    """Serve UI and agent API on two ports from one process, sharing one
    in-memory ProjectService. UI -> PORT (8000); API -> API_PORT (8001).

    Isolation is the port split, so launch with `python app.py`, not
    `uvicorn app:app` (which binds only the UI port and exposes no API)."""
    import asyncio
    import contextlib
    import signal
    import uvicorn

    class _Server(uvicorn.Server):
        """Leaves signals to run(): uvicorn's own handling is made for one server
        per process. With two, Ctrl+C reaches only one of them and ends in a
        traceback."""

        @contextlib.contextmanager
        def capture_signals(self):
            yield

    # Local only by default. Any other address turns on the password/token
    # gate built in create_app() (Server/auth.py).
    host = listen_host()
    web_port = int(os.environ.get("PORT", 8000))
    api_port = _api_port()
    log_config = _quiet_log_config()
    servers = [
        _Server(uvicorn.Config(a, host=host, port=port, log_config=log_config, timeout_graceful_shutdown=5))
        for a, port in ((app, web_port), (app.state.api_app, api_port))
    ]

    def _stop(*_):
        # Both finish the requests they are on, for 5 seconds at most (see above).
        for s in servers:
            s.should_exit = True

    async def _print_start_message():
        # Only once both servers are up, so it never announces a failed start.
        while not all(s.started for s in servers):
            if any(s.should_exit for s in servers):
                return
            await asyncio.sleep(0.05)
        auth = getattr(app.state, "auth", None)
        print(start_message(host, web_port, api_port, auth), flush=True)

    failed = []

    async def _serve_one(server):
        # uvicorn logs why it can't start (e.g. port in use), then raises
        # SystemExit. Caught here, because inside asyncio it becomes a long
        # traceback; the other server is stopped too, half a shiftGRID is no use.
        try:
            await server.serve()
        except SystemExit:
            failed.append(server)
            for s in servers:
                s.should_exit = True

    async def _serve():
        await asyncio.gather(*(_serve_one(s) for s in servers), _print_start_message())

    # Set before asyncio.run(), which otherwise puts its own Ctrl+C handling in
    # place. SIGBREAK is Ctrl+Break on Windows.
    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), _stop)
    asyncio.run(_serve())
    if failed:
        raise SystemExit("\n  shiftGRID did not start. If a port is in use, another shiftGRID may "
                         "still be running;\n  stop it or pick other ports with --port and --api-port.\n")
    print("\n  shiftGRID stopped.\n", flush=True)
