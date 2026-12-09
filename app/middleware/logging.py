import logging
import re
import time
import uuid

import structlog
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

# A Stripe Checkout session id opens that order (with the buyer's email) without a login
_CHECKOUT_SESSION_ID = re.compile(r"cs_(live|test)_[A-Za-z0-9]+")


def redact_secrets(text: str) -> str:
    return _CHECKOUT_SESSION_ID.sub(r"cs_\1_[hidden]", text)


class _RedactAccessLog(logging.Filter):
    """Uvicorn's access log line has the request path (with the success page's session id)."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(redact_secrets(arg) if isinstance(arg, str) else arg for arg in record.args)
        return True


def setup_logging(debug: bool = False) -> None:
    access_logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, _RedactAccessLog) for f in access_logger.filters):
        access_logger.addFilter(_RedactAccessLog())

    processors = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]
    if debug:
        processors.append(structlog.dev.ConsoleRenderer())
    else:
        processors.append(structlog.processors.JSONRenderer())

    structlog.configure(
        processors=processors,
        wrapper_class=structlog.make_filtering_bound_logger(0),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )


class RequestLoggingMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:
        request_id = str(uuid.uuid4())
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)

        logger = structlog.get_logger()
        start = time.perf_counter()

        response = await call_next(request)

        duration_ms = round((time.perf_counter() - start) * 1000, 2)
        await logger.ainfo(
            "request_completed",
            method=request.method,
            path=redact_secrets(request.url.path),
            status_code=response.status_code,
            duration_ms=duration_ms,
        )

        response.headers["X-Request-ID"] = request_id
        return response
