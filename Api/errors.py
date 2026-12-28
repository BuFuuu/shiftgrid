from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from Domain import (
    FocusRequiredError,
    NoProjectLoadedError,
    ObservationsTooLongError,
    ProjectNotFoundError,
    RunAgainError,
    ScopeLockedError,
    WorkflowOrderError,
)

from .routes import api_resource_map


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(StarletteHTTPException)
    async def _http_exception(request: Request, exc: StarletteHTTPException):
        # For a path that does not exist, return the resource map so the agent can
        # correct course instead of guessing more paths. A route that ran and did
        # not find its item says so in its own words.
        if exc.status_code == 404 and exc.detail == "Not Found" and request.url.path.startswith("/api/v1"):
            return JSONResponse(
                status_code=404,
                content={
                    "detail": exc.detail,
                    "hint": "this path does not exist; pick one from `resources` below or call GET /api/v1/help for the discovery root",
                    "resources": api_resource_map(),
                },
            )
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    @app.exception_handler(ProjectNotFoundError)
    async def _project_not_found(request: Request, exc: ProjectNotFoundError):
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @app.exception_handler(ScopeLockedError)
    async def _scope_locked(request: Request, exc: ScopeLockedError):
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(NoProjectLoadedError)
    async def _no_project(request: Request, exc: NoProjectLoadedError):
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(WorkflowOrderError)
    async def _workflow_order(request: Request, exc: WorkflowOrderError):
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(FocusRequiredError)
    async def _focus_required(request: Request, exc: FocusRequiredError):
        # Mandatory focus gate: surface the same structured shape the agent gets
        # for other recoverable 409s — an error code, the message, and a `fix`.
        return JSONResponse(
            status_code=409,
            content={"detail": {"error": exc.kind, "message": str(exc), "fix": exc.fix}},
        )

    @app.exception_handler(RunAgainError)
    async def _run_again(request: Request, exc: RunAgainError):
        # Runs gate: this finish reset the item for another run instead of
        # completing it. Nothing went wrong, so this is a success (200), not an
        # error — but it says plainly that the item is NOT finished yet.
        return JSONResponse(
            status_code=200,
            content={
                "finished": False,
                "looped": True,
                "message": (
                    f"Not finished yet: another run is required. {exc} "
                    "Start this item again from the beginning (for an endpoint: focus it and "
                    "decide its checks again)."
                ),
                "runs_completed": exc.runs_completed,
                "runs_target": exc.target,
            },
        )

    @app.exception_handler(ObservationsTooLongError)
    async def _observations_too_long(request: Request, exc: ObservationsTooLongError):
        return JSONResponse(
            status_code=400,
            content={
                "error": "observations_too_long",
                "field": exc.field,
                "word_count": exc.word_count,
                "limit": exc.limit,
                "detail": str(exc),
            },
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError):
        # Registering as an oracle self-documents: an oracle cannot read /help,
        # so a malformed register body is answered with what to send, not a bare
        # 422. Every other route keeps FastAPI's default validation shape.
        if request.method == "POST" and request.url.path == "/api/v1/oracles":
            return JSONResponse(
                status_code=400,
                content={
                    "error": "oracle_registration_invalid",
                    "message": (
                        "To register as an oracle, POST /api/v1/oracles with a JSON body: "
                        "nickname (string, required), model (string, required), and "
                        "optionally capabilities (string), context_window (int), "
                        "token_speed (slow|medium|fast), safeguard_level "
                        "(none|low|moderate|high), cost_per_token (number). Send the "
                        "header X-Agent-Role: oracle (off localhost, also "
                        "Authorization: Bearer <your oracle token>). X-Agent-Id and "
                        "X-Agent-Alias are optional here: without them the response "
                        "gives you both."
                    ),
                    "fields": jsonable_encoder(exc.errors()),
                },
            )
        return JSONResponse(status_code=422, content={"detail": jsonable_encoder(exc.errors())})

    @app.exception_handler(ValueError)
    async def _value_error(request: Request, exc: ValueError):
        return JSONResponse(status_code=400, content={"detail": str(exc)})
