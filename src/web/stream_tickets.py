"""Single-use, short-lived tickets for a stream a browser cannot send a header on.

``EventSource`` cannot set ``Authorization``, and a bearer token in the URL lands in logs, browser
history and proxy records. The page instead mints a ticket over an authenticated request and opens
the stream with that: random, valid for seconds, bound to one scope (a session id) and one caller
address, and redeemed once. A ticket that leaks is spent or expired before anyone can replay it.
Stdlib only; the store lives in memory, so a restart invalidates every outstanding ticket.
"""

from __future__ import annotations

import logging
import secrets
import threading
import time
from collections import OrderedDict
from typing import Callable

logger = logging.getLogger(__name__)

# The page opens the stream right after minting, so seconds are plenty; a short life keeps a
# leaked URL useless almost at once.
TICKET_TTL_SECONDS = 30.0
# 32 random bytes, URL-safe: the size every fleet token is made with.
_TICKET_BYTES = 32
# Bounds the memory an authenticated caller can pin by minting without redeeming.
_MAX_OUTSTANDING = 256


class TicketStore:
    """Mints and redeems tickets; every redeem consumes the ticket, whether or not it admits."""

    def __init__(
        self,
        ttl_seconds: float = TICKET_TTL_SECONDS,
        max_outstanding: int = _MAX_OUTSTANDING,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl = ttl_seconds
        self._max = max_outstanding
        self._clock = clock
        self._lock = threading.Lock()
        # ticket -> (scope, caller, expires_at), oldest first.
        self._tickets: "OrderedDict[str, tuple[str, str, float]]" = OrderedDict()

    def mint(self, scope: str, caller: str) -> str:
        """A fresh ticket good for ``scope`` from ``caller`` until it expires or is redeemed."""
        ticket = secrets.token_urlsafe(_TICKET_BYTES)
        now = self._clock()
        with self._lock:
            self._drop_expired(now)
            while len(self._tickets) >= self._max:
                self._tickets.popitem(last=False)
            self._tickets[ticket] = (scope, caller, now + self._ttl)
        return ticket

    def redeem(self, ticket: str, scope: str, caller: str) -> bool:
        """True once, for the scope and caller the ticket was minted for, before it expires."""
        if not ticket:
            return False
        with self._lock:
            entry = self._tickets.pop(ticket, None)
        if entry is None:
            return False
        minted_scope, minted_caller, expires_at = entry
        if self._clock() >= expires_at:
            return False
        if minted_scope != scope or minted_caller != caller:
            logger.warning("⚠️ A stream ticket was presented for another session or address")
            return False
        return True

    def _drop_expired(self, now: float) -> None:
        # Oldest first and one ttl for all, so the first live ticket ends the sweep.
        while self._tickets:
            oldest = next(iter(self._tickets))
            if self._tickets[oldest][2] > now:
                break
            del self._tickets[oldest]
