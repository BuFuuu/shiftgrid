import argparse
import os

from factory import create_app, run
from Extensions import management

# The core alone is single-project (`create_app(single_project=True,
# lock_scope_on_create=True)`); the management extension adds multi-project
# management, the Scope page and credentials on top.
#
# Settings are read from the environment when the app is built. main() parses
# the command line first and writes its options into the environment, so an
# option overrides the matching variable and both ways keep working.

_TRUTHY = {"1", "true", "yes", "on"}

_EPILOG = """\
Every option can also be set as an environment variable (shown in brackets);
an option on the command line wins over the variable.

secrets (environment variables only, so they don't show up in the process
list or your shell history):
  SHIFTGRID_PASSWORD   fixed web UI password (default: random at each start)
  SHIFTGRID_API_TOKEN  fixed agent API token (default: random at each start)
  SECRET_KEY           Flask secret key (default: random when a password is on)

examples:
  shiftgrid
  shiftgrid --port 9000 --api-port 9001
  shiftgrid --host 0.0.0.0              (password and token, printed at start)
  shiftgrid --require-auth              (password and token on localhost too)
  python app.py -h                      (from a source checkout)

Then open http://localhost:8000 and point your agent at
http://localhost:8001/api/v1/help
"""


def _version() -> str:
    try:
        from importlib.metadata import version
        return version("shiftgrid")
    except Exception:
        return "dev (source checkout)"


def _port(value: str) -> int:
    try:
        port = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a port number: {value!r}")
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError(f"port must be 1-65535, got {port}")
    return port


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in _TRUTHY


def _flag(parser, option: str, dest: str, env: str, help_text: str) -> None:
    """An on/off option defaulting to its environment variable. --no-<option>
    (hidden from -h) turns off a variable that is set to true."""
    parser.add_argument(option, dest=dest, action="store_true", default=_env_flag(env),
                        help=help_text)
    parser.add_argument("--no-" + option[2:], dest=dest, action="store_false",
                        help=argparse.SUPPRESS)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="shiftgrid",
        description="shiftGRID: a harness for agentic pentesting with human oversight. "
                    "Starts the web UI and the agent API.",
        epilog=_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--host", metavar="ADDRESS", default=os.environ.get("HOST", "127.0.0.1"),
        help="listen address [HOST] (default: 127.0.0.1). On localhost no password or "
             "token is needed; on any other address the web UI asks for a password and "
             "the API for a bearer token, both printed at start. Traffic is plain HTTP, "
             "so use a trusted network.")
    parser.add_argument(
        "--port", type=_port, default=os.environ.get("PORT", "8000"),
        help="web UI port for the human operator [PORT] (default: 8000)")
    parser.add_argument(
        "--api-port", type=_port, default=os.environ.get("API_PORT", "8001"),
        help="agent API port [API_PORT] (default: 8001)")
    parser.add_argument(
        "--projects-dir", metavar="DIR", default=os.environ.get("PROJECTS_DIR") or None,
        help="where projects are stored [PROJECTS_DIR] (default: ~/shiftgrid-projects)")
    _flag(parser, "--require-auth", "require_auth", "SHIFTGRID_REQUIRE_AUTH",
          "require the password and API token even on localhost "
          "[SHIFTGRID_REQUIRE_AUTH] (default: off; always on beyond localhost)")
    _flag(parser, "--allow-admin-agents", "allow_admin_agents", "ALLOW_ADMIN_AGENTS",
          "let agents create/switch projects and set scope over the API "
          "[ALLOW_ADMIN_AGENTS] (default: off)")
    parser.add_argument("-V", "--version", action="version", version=f"shiftgrid {_version()}")
    return parser


def apply_options(args: argparse.Namespace) -> None:
    """Write the parsed options into the environment the app reads at build time."""
    if args.port == args.api_port:
        raise SystemExit(f"shiftgrid: --port and --api-port must differ (both {args.port})")
    os.environ["HOST"] = args.host
    os.environ["PORT"] = str(args.port)
    os.environ["API_PORT"] = str(args.api_port)
    if args.projects_dir:
        os.environ["PROJECTS_DIR"] = args.projects_dir
    os.environ["SHIFTGRID_REQUIRE_AUTH"] = "true" if args.require_auth else "false"
    os.environ["ALLOW_ADMIN_AGENTS"] = "true" if args.allow_admin_agents else "false"


def build_app():
    return create_app(**management.factory_kwargs())


def main(argv=None) -> None:
    """Entry point for `python app.py` and the installed `shiftgrid` command."""
    args = build_parser().parse_args(argv)
    apply_options(args)
    app = build_app()
    management.startup_banner()
    run(app)


def __getattr__(name):
    # `uvicorn app:app` still finds an app (settings from the environment only).
    # Prefer `python app.py`: uvicorn alone serves only the UI port, no API.
    if name == "app":
        return build_app()
    raise AttributeError(name)


if __name__ == "__main__":
    main()
