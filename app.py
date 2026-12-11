from factory import create_app, run
from Extensions import management

# The core alone is single-project (`create_app(single_project=True,
# lock_scope_on_create=True)`); the management extension adds multi-project
# management, the Scope page and credentials on top.
app = create_app(**management.factory_kwargs())


def main() -> None:
    """Entry point for `python app.py` and the installed `shiftgrid` command."""
    management.startup_banner()
    run(app)


if __name__ == "__main__":
    main()
