import logging

import structlog

from app.middleware.logging import redact_secrets, setup_logging


def test_setup_logging_debug():
    setup_logging(debug=True)
    config = structlog.get_config()
    renderer = config["processors"][-1]
    assert isinstance(renderer, structlog.dev.ConsoleRenderer)


def test_setup_logging_production():
    setup_logging(debug=False)
    config = structlog.get_config()
    renderer = config["processors"][-1]
    assert isinstance(renderer, structlog.processors.JSONRenderer)


def test_checkout_session_ids_are_hidden_in_logged_paths():
    assert (
        redact_secrets("/api/v1/checkout/sessions/cs_live_a1B2c3D4e5F6")
        == "/api/v1/checkout/sessions/cs_live_[hidden]"
    )
    assert redact_secrets("/cart/success?session_id=cs_test_XyZ&x=1") == "/cart/success?session_id=cs_test_[hidden]&x=1"
    assert redact_secrets("/api/v1/photographer/photos/123/preview") == "/api/v1/photographer/photos/123/preview"


def test_uvicorn_access_log_hides_checkout_session_ids():
    setup_logging(debug=False)
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:5000", "GET", "/api/v1/checkout/sessions/cs_live_Secret123", "1.1", 200),
        None,
    )

    for log_filter in logging.getLogger("uvicorn.access").filters:
        log_filter.filter(record)

    assert "cs_live_Secret123" not in record.getMessage()
    assert "cs_live_[hidden]" in record.getMessage()
