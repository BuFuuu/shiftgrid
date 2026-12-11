import argparse

from factory import create_app, run
from Extensions import management

# The core alone is single-project (`create_app(single_project=True,
# lock_scope_on_create=True)`); the management extension adds multi-project
# management, the Scope page and credentials on top.
app = create_app(**management.factory_kwargs())

_EPILOG = """\
settings (environment variables):
  HOST                listen address (default: 127.0.0.1). There is no
                      authentication: only set 0.0.0.0 if you mean it.
  PORT                web UI port for the human operator (default: 8000)
  API_PORT            agent API port (default: 8001)
  PROJECTS_DIR        where projects are stored (default: ~/shiftgrid-projects)
  ALLOW_ADMIN_AGENTS  true lets agents create/switch projects and set scope
                      over the API (default: off)

examples:
  shiftgrid
  PORT=9000 API_PORT=9001 shiftgrid                 (macOS/Linux)
  $env:PORT="9000"; $env:API_PORT="9001"; shiftgrid  (Windows PowerShell)

Then open http://localhost:8000 and point your agent at
http://localhost:8001/api/v1/help
"""


def _version() -> str:
    try:
        from importlib.metadata import version
        return version("shiftgrid")
    except Exception:
        return "dev (source checkout)"


def main(argv=None) -> None:
    """Entry point for `python app.py` and the installed `shiftgrid` command."""
    parser = argparse.ArgumentParser(
        prog="shiftgrid",
        description="ShiftGrid: a prompt engine for agentic pentesting with human oversight. "
                    "Starts the web UI and the agent API.",
        epilog=_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("-V", "--version", action="version", version=f"shiftgrid {_version()}")
    parser.parse_args(argv)
    management.startup_banner()
    run(app)


if __name__ == "__main__":
    main()
