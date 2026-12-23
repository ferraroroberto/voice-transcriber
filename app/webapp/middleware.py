"""Bearer-token / loopback auth middleware for the webapp.

Split out of ``server.py`` so the auth gate is a self-contained unit —
``server.py`` only registers it, the routers never touch it.
"""

from __future__ import annotations

# Standard library imports
import re
from urllib.parse import urlsplit

# Third-party imports
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from src.web.secret_compare import secrets_equal

# Loopback addresses bypass the bearer-token gate so the tk window and
# local probes keep working without carrying the token. Tailscale and
# tunnel traffic both arrive with a non-loopback client IP and so must
# present the token.
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})


def is_pc_itself(request: Request) -> bool:
    """True when the request comes from the PC itself.

    uvicorn runs with ``--proxy-headers`` trusting only the local tunnel,
    so ``client.host`` is the real caller even behind cloudflared; a
    public request is never reported as loopback. This is the one check
    that lets the PC skip the token and the password lock-out.
    """
    return bool(request.client) and request.client.host in _LOOPBACK_HOSTS

# Endpoints that must remain reachable without the token: liveness probes
# (/healthz), the iOS profile install (/install-ca), the page boot
# (/ + /static/*) so the JS can pick up the token from a tokenised first
# visit and attach it to subsequent API calls, /api/login so a device with no
# token can swap a password for the bearer token, and /api/version so
# the build line renders before the user has authenticated.
def require_authenticated(request: Request) -> None:
    """Route dependency: refuse unless :class:`BearerTokenMiddleware` let this call in.

    The middleware marks a request it admitted by auth (loopback, or a
    matching token); the exempt paths (``/``, ``/static/*``,
    login) are admitted without that mark. A route that must never be reachable
    on an exempt path, such as the restart, depends on this so it cannot be
    mounted open, and an app built without the middleware refuses it too.
    """
    if not getattr(request.state, "auth_passed", False):
        raise HTTPException(status_code=401, detail="missing or invalid bearer token")


# Only the static mount is a prefix; every other exempt route matches whole,
# so a later route that merely starts with "/healthz" is still gated.
_AUTH_EXEMPT_PREFIXES = ("/static/",)
_AUTH_EXEMPT_EXACT = frozenset(
    {"/", "/healthz", "/install-ca", "/api/login", "/api/version"}
)


# A remote caller is told why it was refused when the PC has no token at all,
# so a phone that cannot connect points the owner at the fix, not at a typo.
NO_TOKEN_DETAIL = "remote access is off until an auth_token is configured"

_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

# The one route a browser opens without being able to send a header
# (``EventSource``): it presents a single-use ticket in the query instead of the token.
_STREAM_PATH = re.compile(r"^/api/sessions/(?P<session_id>[^/]+)/events$")


def _stream_ticket_admits(request: Request) -> bool:
    """True when this is the session event stream and its query carries a ticket minted for it."""
    if request.method != "GET":
        return False
    match = _STREAM_PATH.match(request.url.path)
    store = getattr(request.app.state, "stream_tickets", None)
    ticket = request.query_params.get("ticket", "")
    if match is None or store is None or not ticket:
        return False
    caller = request.client.host if request.client else ""
    return store.redeem(ticket, match.group("session_id"), caller)


def is_cross_origin_write(request: Request) -> bool:
    """True for a browser write whose page came from another origin.

    A loopback request is admitted without a token and so carries no
    credential, so a page on another site open in a browser that
    can reach the app could otherwise send it a form-style write that needs
    no CORS preflight. Browsers name the page's origin on every such write;
    scripts and the tray send no ``Origin`` and are not affected.
    """
    if request.method in _SAFE_METHODS:
        return False
    origin = request.headers.get("origin")
    if origin is None:
        return False
    host = request.headers.get("host") or request.url.netloc
    return urlsplit(origin).netloc.lower() != host.lower()


class BearerTokenMiddleware(BaseHTTPMiddleware):
    """Require Authorization: Bearer <token> on API endpoints.

    Behaviour:

    - Loopback callers (127.0.0.1, ::1) always bypass — the tk window
      and any local scripts keep working without the token.
    - Every other caller needs the token. With no token configured none
      can match, so a remote caller is refused (``NO_TOKEN_DETAIL``) and
      the app serves only the PC itself until a token is set.
    - A loopback request is refused when it is a write from a page of
      another origin (``is_cross_origin_write``).
    - The page itself (`/`, `/static/*`) and probes (`/healthz`,
      `/install-ca`) are exempt so the JS can boot, read the token
      from the tokenised first visit, and attach it to subsequent API
      fetches.
    - Otherwise the token must arrive in an `Authorization: Bearer
      <token>` header. The token is never read from the query string: the
      session event stream, which `EventSource` opens without headers,
      presents a single-use ticket instead
      (`POST /api/sessions/{id}/events-ticket`, `src/web/stream_tickets.py`).
    """

    def __init__(self, app, get_token):
        super().__init__(app)
        self._get_token = get_token

    async def dispatch(self, request: Request, call_next):
        token = (self._get_token() or "").strip()
        if is_pc_itself(request):
            if is_cross_origin_write(request):
                return JSONResponse(
                    status_code=403,
                    content={"detail": "cross-origin request refused"},
                )
            request.state.auth_passed = True
            return await call_next(request)

        path = request.url.path
        if path in _AUTH_EXEMPT_EXACT or any(
            path.startswith(p) for p in _AUTH_EXEMPT_PREFIXES
        ):
            return await call_next(request)

        if not token:
            return JSONResponse(
                status_code=401,
                content={"detail": NO_TOKEN_DETAIL},
                headers={"WWW-Authenticate": 'Bearer realm="voice-transcriber"'},
            )

        presented = ""
        auth_header = request.headers.get("authorization", "")
        if auth_header.lower().startswith("bearer "):
            presented = auth_header[7:].strip()

        if (presented and secrets_equal(presented, token)) or _stream_ticket_admits(request):
            request.state.auth_passed = True
            return await call_next(request)

        return JSONResponse(
            status_code=401,
            content={"detail": "missing or invalid bearer token"},
            headers={"WWW-Authenticate": 'Bearer realm="voice-transcriber"'},
        )
