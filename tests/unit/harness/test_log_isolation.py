"""A test run writes no log file inside the checkout."""

from __future__ import annotations

from app.webapp.routers import auth
from src.logfiles.log_isolation import live_log_handlers


def test_no_handler_writes_under_this_checkout_during_tests() -> None:
    auth.ensure_log_handler()
    assert live_log_handlers() == []


def test_repeated_setup_keeps_one_auth_log_handler() -> None:
    auth.ensure_log_handler()
    before = list(auth.auth_logger.handlers)
    auth.ensure_log_handler()
    assert auth.auth_logger.handlers == before
