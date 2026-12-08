"""Shared by both services: request ids, one JSON log line per request, one error format.

Use it like this in a service:

    app = FastAPI()
    install(app, "rooms")          # adds the middleware and the error handlers
    log_event("something", key=1)  # one JSON line, with the request id added

Request id: taken from the X-Request-ID header if the caller sent a valid one,
otherwise made up. It is sent back in the X-Request-ID response header, is part
of every log line and of every error body.

Error format (every error of both services):
    {"error": {"code": "...", "message": "...", "request_id": "...", "details": [...]}}
"""
import contextvars
import datetime
import json
import re
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic_core import PydanticCustomError
from starlette.exceptions import HTTPException as StarletteHTTPException

request_id_var = contextvars.ContextVar("request_id", default="-")
service_name = "service"
_VALID_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def current_request_id() -> str:
    return request_id_var.get()


def log_event(event: str, **fields) -> None:
    """Write one JSON line to the standard output."""
    line = {"ts": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="milliseconds"),
            "service": service_name, "event": event, "request_id": request_id_var.get()}
    line.update(fields)
    print(json.dumps(line), flush=True)


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------
class ApiError(Exception):
    """Raise this anywhere in a service to answer with the common error format."""

    def __init__(self, status: int, code: str, message: str, details: list | None = None):
        super().__init__(message)
        self.status, self.code, self.message, self.details = status, code, message, details


def error_response(status: int, code: str, message: str, details: list | None = None) -> JSONResponse:
    body = {"code": code, "message": message, "request_id": request_id_var.get()}
    if details:
        body["details"] = details
    return JSONResponse(status_code=status, content={"error": body})


def problem(field: str, message: str) -> dict:
    return {"field": field, "problem": message}


def raise_if_problems(problems: list) -> None:
    """Called at the end of a validator: one error that carries ALL the problems found."""
    if problems:
        raise PydanticCustomError("invalid_request", "{count} problem(s) in the request",
                                  {"count": len(problems), "problems": problems})


def problems_from_errors(errors: list) -> list:
    """Turn the errors of Pydantic/FastAPI into one flat list of {field, problem}."""
    result = []
    for err in errors:
        ctx = err.get("ctx") or {}
        if err.get("type") == "invalid_request" and "problems" in ctx:
            result.extend(ctx["problems"])
        else:  # a type error, a missing field, a bad path or query value ...
            field = ".".join(str(part) for part in err.get("loc", ()) if part != "body")
            result.append(problem(field or "body", err.get("msg", "invalid value")))
    return result


# ---------------------------------------------------------------------------
# Installation
# ---------------------------------------------------------------------------
def install(app: FastAPI, service: str) -> None:
    """Add the request id / logging middleware and the error handlers to the app.

    Call it AFTER defining any other middleware of the service, so that this one
    is the outermost: it then sees (and logs) the answers of the others too.
    """
    global service_name
    service_name = service

    @app.middleware("http")
    async def request_id_and_log(request: Request, call_next):
        sent = request.headers.get("x-request-id", "")
        request_id = sent if _VALID_ID.match(sent) else uuid.uuid4().hex[:12]
        token = request_id_var.set(request_id)
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception as exc:  # a bug in our own code
            log_event("unhandled_exception", error=repr(exc))
            response = error_response(500, "internal_error", "Unexpected error in the service")
        response.headers["X-Request-ID"] = request_id
        log_event("request", method=request.method, path=request.url.path,
                  status=response.status_code,
                  duration_ms=round((time.perf_counter() - started) * 1000, 1))
        request_id_var.reset(token)
        return response

    @app.exception_handler(ApiError)
    async def handle_api_error(request: Request, exc: ApiError):
        return error_response(exc.status, exc.code, exc.message, exc.details)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(request: Request, exc: RequestValidationError):
        details = problems_from_errors(exc.errors())
        return error_response(422, "validation_error",
                              f"The request has {len(details)} problem(s). Fix them and send it again.",
                              details)

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_error(request: Request, exc: StarletteHTTPException):
        code = {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "http_error")
        return error_response(exc.status_code, code, str(exc.detail))
