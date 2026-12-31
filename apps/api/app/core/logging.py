"""Structured logging and request correlation.

Logs are emitted as one JSON object per line in non-development
environments. A request ID (from the `X-Request-ID` header or generated)
is attached to every log record emitted while handling a request.

Never log passwords, tokens, national IDs or other sensitive values.
"""

from __future__ import annotations

import contextvars
import json
import logging
import sys
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from app.core.client_ip import IP_HEADER, SIGNATURE_HEADER, verified_client_ip
from app.core.config import get_settings
from app.core.metrics import http_metrics
from app.core.request_context import RequestContext, reset_request_context, set_request_context

request_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "request_id", default=None
)

_RESERVED = set(logging.LogRecord("", 0, "", 0, "", (), None).__dict__.keys()) | {
    "message",
    "asctime",
}

# Keys whose values must never appear in logs, even if passed via `extra`.
SENSITIVE_KEYS = {
    "password",
    "password_hash",
    "token",
    "access_token",
    "refresh_token",
    "authorization",
    "national_id",
    "secret",
    "cookie",
    "set-cookie",
    "idempotency_key",
    "data_encryption_key",
    "storage_s3_secret_access_key",
    # Personal data that logs never need.
    "phone",
    "latitude",
    "longitude",
    "lat",
    "lng",
}


def _scrub(value: Any, key: str | None = None) -> Any:
    if key is not None and key.lower() in SENSITIVE_KEYS:
        return "[REDACTED]"
    if isinstance(value, dict):
        return {k: _scrub(v, k) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_scrub(v) for v in value]
    return value


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        rid = request_id_var.get()
        if rid:
            payload["request_id"] = rid
        for key, value in record.__dict__.items():
            if key not in _RESERVED and not key.startswith("_"):
                payload[key] = _scrub(value, key)
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


class RequestIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # An explicit `extra={"request_id": ...}` wins (e.g. the 500 handler,
        # which runs after the request context has been reset).
        if not getattr(record, "request_id", None):
            record.request_id = request_id_var.get() or "-"
        return True


def configure_logging(level: str = "INFO", json_logs: bool = True) -> None:
    handler = logging.StreamHandler(sys.stdout)
    if json_logs:
        handler.setFormatter(JsonFormatter())
    else:
        handler.addFilter(RequestIdFilter())
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s [%(request_id)s] %(name)s: %(message)s")
        )
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level.upper())
    # Uvicorn's access log duplicates our request log and may include query strings.
    logging.getLogger("uvicorn.access").disabled = True


access_logger = logging.getLogger("app.access")


def route_label(request: Request) -> str:
    """Route template (e.g. /api/v1/fuel/{tx_id}), never the raw path: ids in
    metric labels would be unbounded. Unknown paths share one label."""
    if request.scope.get("route") is None:
        return "unmatched"
    path = request.url.path
    for name, value in (request.scope.get("path_params") or {}).items():
        path = path.replace(f"/{value}", f"/{{{name}}}", 1)
    return path


def security_headers(response: Response) -> None:
    """Defaults for an API that returns personal and financial data."""
    h = response.headers
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("X-Frame-Options", "DENY")
    h.setdefault("Referrer-Policy", "no-referrer")
    # Responses are per-user; shared caches and browsers must not keep them.
    h.setdefault("Cache-Control", "no-store")
    if get_settings().is_production:
        h.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Assigns a request ID, echoes it in the response and logs one line per request."""

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        incoming = request.headers.get("x-request-id", "")
        rid = incoming if 0 < len(incoming) <= 64 and incoming.isprintable() else uuid.uuid4().hex
        token = request_id_var.set(rid)
        # Kept on the scope too: the 500 handler runs after this middleware.
        request.scope["godaily.request_id"] = rid
        # The office user's address when the admin web vouches for it (S2-7),
        # otherwise the connection's own address.
        client_ip = verified_client_ip(
            request.headers.get(IP_HEADER), request.headers.get(SIGNATURE_HEADER)
        ) or (request.client.host if request.client else None)
        request.scope["godaily.client_ip"] = client_ip
        ctx_token = set_request_context(
            RequestContext(
                ip_address=client_ip,
                user_agent=(request.headers.get("user-agent") or "")[:255] or None,
            )
        )
        start = time.perf_counter()
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
            response.headers["X-Request-ID"] = rid
            security_headers(response)
            return response
        finally:
            elapsed = time.perf_counter() - start
            duration_ms = round(elapsed * 1000, 1)
            http_metrics.observe(request.method, route_label(request), status_code, elapsed)
            # Path only, never the query string (it may contain identifiers).
            access_logger.info(
                "request",
                extra={
                    "method": request.method,
                    "path": request.url.path,
                    "status": status_code,
                    "duration_ms": duration_ms,
                },
            )
            reset_request_context(ctx_token)
            request_id_var.reset(token)
