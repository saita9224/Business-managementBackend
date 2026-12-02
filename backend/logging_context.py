# backend/logging_context.py

"""
Structured logging utilities, request/tenant context propagation, and
HTTP request logging middleware.

Uses contextvars so request_id, tenant_schema, user_id, and client_ip
are safely propagated across both async GraphQL resolvers and
sync_to_async worker threads.
"""

from contextvars import ContextVar, Token
from datetime import datetime, timezone
import json
import logging
import time
import uuid

from django.db import connection

logger = logging.getLogger("backend.request")

_UNSET = object()

_request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)
_tenant_schema_var: ContextVar[str | None] = ContextVar("tenant_schema", default=None)
_user_id_var: ContextVar[str | None] = ContextVar("user_id", default=None)
_client_ip_var: ContextVar[str | None] = ContextVar("client_ip", default=None)

_CONTEXT_VARS = {
    "request_id": _request_id_var,
    "tenant_schema": _tenant_schema_var,
    "user_id": _user_id_var,
    "client_ip": _client_ip_var,
}

# Standard LogRecord attributes that should not be treated as user-supplied extra fields
_RESERVED_LOG_RECORD_ATTRS = frozenset({
    "args",
    "asctime",
    "created",
    "exc_info",
    "exc_text",
    "filename",
    "funcName",
    "levelname",
    "levelno",
    "lineno",
    "module",
    "msecs",
    "message",
    "msg",
    "name",
    "pathname",
    "process",
    "processName",
    "relativeCreated",
    "stack_info",
    "thread",
    "threadName",
    "taskName",
})


def set_log_context(
    *,
    request_id=_UNSET,
    tenant_schema=_UNSET,
    user_id=_UNSET,
    client_ip=_UNSET,
) -> dict[str, Token]:
    """Set one or more logging context variables and return reset tokens."""
    updates = {
        "request_id": request_id,
        "tenant_schema": tenant_schema,
        "user_id": user_id,
        "client_ip": client_ip,
    }
    tokens: dict[str, Token] = {}
    for key, value in updates.items():
        if value is not _UNSET:
            normalized = None if value is None else str(value)
            tokens[key] = _CONTEXT_VARS[key].set(normalized)
    return tokens


def reset_log_context(tokens: dict[str, Token]) -> None:
    """Reset logging context variables using tokens from set_log_context."""
    for key, token in tokens.items():
        var = _CONTEXT_VARS.get(key)
        if var is not None:
            var.reset(token)


def get_log_context() -> dict[str, str]:
    """Return the active logging context with '-' fallbacks for unset fields."""
    return {
        key: var.get() or "-"
        for key, var in _CONTEXT_VARS.items()
    }


class ContextFilter(logging.Filter):
    """Attach request/tenant/user context fields to every LogRecord."""

    def filter(self, record: logging.LogRecord) -> bool:
        ctx = get_log_context()
        for key, value in ctx.items():
            if not hasattr(record, key):
                setattr(record, key, value)
        return True


class JsonFormatter(logging.Formatter):
    """Format LogRecords as single-line JSON for stdout/journald ingestion."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "request_id": getattr(record, "request_id", "-"),
            "tenant_schema": getattr(record, "tenant_schema", "-"),
            "user_id": getattr(record, "user_id", "-"),
            "client_ip": getattr(record, "client_ip", "-"),
        }

        for key, value in record.__dict__.items():
            if key in _RESERVED_LOG_RECORD_ATTRS or key in payload or key.startswith("_"):
                continue
            payload[key] = value

        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        if record.stack_info:
            payload["stack_info"] = self.formatStack(record.stack_info)

        return json.dumps(payload, default=str, ensure_ascii=False)


def _extract_client_ip(request) -> str:
    meta = getattr(request, "META", {}) or {}
    x_forwarded_for = meta.get("HTTP_X_FORWARDED_FOR")
    if x_forwarded_for:
        return x_forwarded_for.split(",")[0].strip()
    return meta.get("REMOTE_ADDR", "-")


def _extract_request_id(request) -> str:
    headers = getattr(request, "headers", {}) or {}
    incoming = headers.get("X-Request-ID", "")
    if isinstance(incoming, str):
        cleaned = incoming.strip()
        if cleaned and len(cleaned) <= 64 and cleaned.isascii():
            return cleaned
    return uuid.uuid4().hex


class RequestLoggingMiddleware:
    """
    Propagate request_id, client_ip, and initial tenant_schema into
    logging contextvars and emit a structured summary log per HTTP request.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request_id = _extract_request_id(request)
        client_ip = _extract_client_ip(request)
        schema_name = getattr(connection, "schema_name", None) or "public"

        tokens = set_log_context(
            request_id=request_id,
            tenant_schema=schema_name,
            user_id=None,
            client_ip=client_ip,
        )

        start = time.perf_counter()
        response = None
        try:
            response = self.get_response(request)
            return response
        finally:
            duration_ms = round((time.perf_counter() - start) * 1000, 2)
            status_code = getattr(response, "status_code", 500)
            method = getattr(request, "method", "-")
            path = getattr(request, "path", "-")

            # Re-read schema_name in case downstream sync middleware changed it
            final_schema = getattr(connection, "schema_name", None) or schema_name
            set_log_context(tenant_schema=final_schema)

            if response is not None:
                try:
                    response["X-Request-ID"] = request_id
                except TypeError:
                    pass

            log_fn = logger.info
            if status_code >= 500:
                log_fn = logger.error
            elif status_code >= 400:
                log_fn = logger.warning

            log_fn(
                "%s %s -> %s (%.2fms)",
                method,
                path,
                status_code,
                duration_ms,
                extra={
                    "http_method": method,
                    "http_path": path,
                    "status_code": status_code,
                    "duration_ms": duration_ms,
                },
            )
            reset_log_context(tokens)
