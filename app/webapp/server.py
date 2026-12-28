"""FastAPI webapp — mobile-first voice transcriber.

Routes are split across ``app/webapp/routers/`` — one module per concern:

    GET  /                          → static/index.html         (misc)
    GET  /static/{file}             → CSS / JS / mobileconfig    (static mount)
    GET  /healthz                   → liveness probe            (misc)
    GET  /install-ca                → iOS .mobileconfig         (misc)
    GET  /api/version               → build identity            (misc)

    GET  /api/config                → current webapp_config.json (config)
    POST /api/config                → patch + persist           (config)
    GET  /api/status                → whisper + LLM hub probes   (config)

    POST /api/login                 → swap password for token   (auth)
    GET/POST /api/security/password → read / set the password   (security_routes)

    POST   /api/sessions[...]       → record / transcribe / polish / history
    POST   /api/polish-text         → polish pasted text         (sessions)
    POST   /api/save-text           → save pasted text           (sessions)

    GET  /api/activity               → persistent event log       (activity)
    GET  /api/analytics/summary      → today's take/wpm/time-saved (analytics)
    GET  /api/schema                 → SQLite tables and links, no rows (data_structure)

This module keeps only the wiring: ``create_app()``, the lifespan hook,
the static mount, and the module-level ``app`` for
``uvicorn app.webapp.server:app``.

The lifespan hook prunes sessions older than the configured retention
window on every boot, matching the user's expectation that startup is
when "the app cleans the history". It also initializes and prunes the
separate, much-longer-retention persistent activity log.
"""

from __future__ import annotations

# Standard library imports
import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Dict

# Third-party imports
from fastapi import FastAPI
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles

from app.webapp.middleware import BearerTokenMiddleware, require_authenticated
from app.webapp.partial_worker import PartialWorker
from app.webapp.routers import (
    activity,
    analytics,
    auth,
    config,
    data_structure,
    misc,
    session_audio,
    session_history,
    sessions,
    task_os,
)
from app.webapp.routers._helpers import (
    PROJECT_ROOT,
    STATIC_DIR,
    adopt_webapp_config,
    current_webapp_config,
)
from app.webapp.security_headers import SecurityHeadersMiddleware
from src import build_transcription_client, load_app_config
from src.audio.ffmpeg_tool import FFMPEG_INSTALL_COMMAND, find_ffmpeg
from src.compression import StreamSafeGZipMiddleware
from src.health_routes import health_router
from src.history import activity_log
from src.history.archive import SessionArchive
from src.login_lockout import LoginLockout
from src.request_timing import RequestTimingMiddleware, default_executor
from src.runtime_data import runtime_data_dir, runtime_db_path
from src.schema_routes import SchemaDatabase
from src.security_routes import security_router
from src.self_restart import TRAY_RESTART, RestartTarget, restart_router
from src.settings.webapp_config import (
    WebappConfig,
    load_webapp_config,
    text_retention_days,
)
from src.transcript.polish import PolishClient
from src.usage_log import usage_router
from src.web.static_versioning import BuildInfo
from src.web.stream_tickets import TicketStore
from src.whisper_server import WhisperServerManager

logger = logging.getLogger(__name__)

# Build identity, computed once at import — the tray restarts on every
# code edit, so a fresh process always reflects the deployed code.
BUILD_INFO = BuildInfo(STATIC_DIR, PROJECT_ROOT)

# Icons + manifest revalidate daily — they almost never change but we
# don't want a year of staleness either. Hash-stamped assets (.js / .css)
# get a one-year immutable cache, handled per-suffix in CachingStaticFiles.
_DAILY_ASSETS = frozenset({
    "manifest.webmanifest",
    "favicon.ico",
    "icon-180.png",
    "icon-512.png",
    "icon-512-maskable.png",
})

_IMMUTABLE_CACHE = "public, max-age=31536000, immutable"


# static-mount-exempt: this repo's own static mount; moving it to static_mount.py is its own change
class CachingStaticFiles(StaticFiles):
    """``StaticFiles`` with per-file ``Cache-Control`` + JS import stamping.

    Starlette's mount serves every file with only ``ETag`` /
    ``Last-Modified``, leaving iOS Safari free to heuristic-cache. This
    subclass stamps an explicit policy keyed on the suffix, and rewrites
    the ``import './x.js'`` URLs inside every ``.js`` module with a
    content hash so a stale module can never be served — the hashed URL
    changes on every edit.
    """

    def __init__(self, *, directory: str, build_info: BuildInfo) -> None:
        super().__init__(directory=directory)
        self._build_info = build_info

    def file_response(self, full_path, *args, **kwargs):  # type: ignore[override]
        path = Path(full_path)
        suffix = path.suffix.lower()

        if suffix == ".js":
            # Rewrite the module graph's `import './x.js'` URLs with a
            # content hash, then long-cache — the hashed URL is the
            # cache key, so an edit invalidates it for free. The importer's
            # static-relative directory keys nested modules correctly
            # (a vendored `../icons/icons.js` import must resolve against
            # its own folder, not the static root).
            try:
                body = path.read_text(encoding="utf-8")
                base = path.parent.resolve().relative_to(
                    Path(self.directory).resolve()
                ).as_posix()
            except OSError:
                return super().file_response(full_path, *args, **kwargs)
            except ValueError:
                base = ""
            return Response(
                content=self._build_info.rewrite_js_imports(
                    body, base="" if base == "." else base
                ),
                media_type="text/javascript",
                headers={"Cache-Control": _IMMUTABLE_CACHE},
            )

        response = super().file_response(full_path, *args, **kwargs)
        if suffix == ".css":
            response.headers["Cache-Control"] = _IMMUTABLE_CACHE
        elif path.name.lower() in _DAILY_ASSETS:
            response.headers["Cache-Control"] = "public, max-age=86400"
        return response


@asynccontextmanager
async def _lifespan(app: FastAPI):
    """Startup: prune archive older than retention window. Shutdown: close clients."""
    # Any work still handed to the loop's own pool is timed under its name,
    # so a request's Server-Timing shows it was not on a named pool.
    asyncio.get_running_loop().set_default_executor(default_executor())
    cfg: WebappConfig = app.state.webapp_config
    archive: SessionArchive = app.state.archive
    try:
        removed = archive.cleanup_older_than(
            cfg.history_retention_days, text_retention_days(cfg)
        )
        if removed:
            logger.info(f"🧹 Pruned {removed} old sessions on boot")
        archive.drop_partial_audio()
    except Exception as exc:  # noqa: BLE001 — never block startup
        logger.warning(f"⚠️  Archive prune failed: {exc}")

    try:
        activity_log.init_db()
        activity_log.prune_older_than(activity_log.DEFAULT_RETENTION_DAYS)
    except Exception as exc:  # noqa: BLE001 — never block startup
        logger.warning(f"⚠️  Activity log init/prune failed: {exc}")

    if find_ffmpeg(PROJECT_ROOT) is None:
        logger.warning(
            "⚠️  ffmpeg not found. Webm/opus uploads will fail until you install it: "
            f"{FFMPEG_INSTALL_COMMAND}"
        )

    if not (cfg.auth_token or "").strip():
        logger.error(
            "❌ No auth_token configured: only this PC can use the webapp; "
            "every other caller (LAN, tailnet, tunnel) is refused until one is "
            "set. Run scripts/gen_token.py to create it."
        )

    # Probe once now so the first /api/status read finds an answer.
    app.state.status_cache.prime()

    yield

    try:
        app.state.transcription_client.close()
    except Exception:
        pass
    try:
        app.state.polish_client.close()
    except Exception:
        pass


def _mount_restart(app: FastAPI) -> None:
    """The build readout's restart sheet: runs this repo's own `tray.bat --restart`.

    Behind the same bearer gate as every other /api write (loopback bypasses it).
    """
    app.include_router(restart_router(
        targets=[RestartTarget("app", "Restart app", TRAY_RESTART)],
        status_dir=runtime_data_dir("voice-transcriber") / "restart",
        guard=require_authenticated,
        # The startup toast restarts this one declared recipe, never another.
        startup_target="app",
    ))


def _mount_security(app: FastAPI) -> None:
    """Settings > Security: set the sign-in password from the page.

    Behind the same gate as the restart (a token, or this PC). Every login reads
    the stored hash, so a new password applies at once and nothing needs a restart.
    """
    app.include_router(security_router(
        guard=require_authenticated,
        restart_needed=lambda: False,
        # The old plaintext value still counts as a password until a hash replaces it.
        legacy=lambda: current_webapp_config(app).auth_password,
    ))


def _add_stream_state(app: FastAPI) -> None:
    """The per-app state behind the live session event stream."""
    # Per-session rolling-transcription workers. Keyed by session_id;
    # populated lazily on the first chunk and cleaned up on /finish or
    # session delete.
    app.state.partial_workers: Dict[str, PartialWorker] = {}
    # Single-use tickets the page trades its bearer token for to open the
    # session event stream, which EventSource cannot send a header on.
    app.state.stream_tickets = TicketStore()


def create_app() -> FastAPI:
    """Build the FastAPI app — wired with all dependencies."""
    app_config = load_app_config()
    webapp_cfg = load_webapp_config()
    server_manager = WhisperServerManager()
    archive = SessionArchive()
    transcription_client = build_transcription_client(
        app_config, server_manager.config.base_url,
    )
    polish_client = PolishClient(webapp_cfg.llm_hub_url)

    auth.ensure_log_handler()

    app = FastAPI(
        title="Voice Transcriber",
        version="0.2.0",
        lifespan=_lifespan,
    )

    _add_middleware(app)

    # Stash dependencies on app.state so handlers can reach them without
    # a global. This also keeps the module import-side-effect-free, which
    # matters because the tray imports it to start uvicorn programmatically.
    app.state.app_config = app_config
    adopt_webapp_config(app, webapp_cfg)
    app.state.server_manager = server_manager
    app.state.archive = archive
    app.state.transcription_client = transcription_client
    app.state.polish_client = polish_client
    app.state.build_info = BUILD_INFO
    app.state.status_cache = config.build_status_cache(app)
    # Bounds the rate at which the un-gated /api/login route can be
    # exercised and alerts the owner on guessing. Lives on app.state (not
    # module level) so each app built in a test gets its own clean counter.
    app.state.login_lockout = LoginLockout(
        on_alert=auth.make_login_alert(lambda: current_webapp_config(app))
    )
    _add_stream_state(app)

    if STATIC_DIR.exists():
        app.mount(
            "/static",
            CachingStaticFiles(directory=str(STATIC_DIR), build_info=BUILD_INFO),
            name="static",
        )

    # The fleet's standard liveness and build identity routes (vendored).
    app.include_router(health_router(service="voice-transcriber-webapp", identity=BUILD_INFO.as_dict()))
    app.include_router(misc.router)
    app.include_router(config.router)
    app.include_router(auth.router)
    app.include_router(session_audio.router)
    app.include_router(session_history.router)
    app.include_router(sessions.router)
    app.include_router(activity.router)
    app.include_router(analytics.router)
    app.include_router(task_os.router)
    # Local-only view/tap log: the vendored usage_router stores
    # events in this app's runtime-data SQLite file and sits behind the
    # same bearer-token middleware as every other /api route. The env var
    # is the highest-precedence override, as for the activity log.
    usage_db = runtime_db_path(
        "voice-transcriber", "usage.sqlite3",
        env_var="VT_USAGE_DB_PATH", create=True,
    )
    app.include_router(usage_router(usage_db))
    # Settings > Data structure shows these two, each at the path its writer uses.
    app.state.schema_databases = (
        SchemaDatabase("activity", "Activity log", activity_log.DEFAULT_DB_PATH),
        SchemaDatabase("usage", "Usage log", usage_db),
    )
    app.include_router(data_structure.router)
    _mount_restart(app)
    _mount_security(app)

    logger.info(
        f"ℹ️  webapp build {BUILD_INFO.git_sha} "
        f"(app.js {BUILD_INFO.asset_hashes.get('app.js')}) "
        f"built {BUILD_INFO.built_at}"
    )

    return app


# Module-level app for `uvicorn app.webapp.server:app`.


def _add_middleware(app: FastAPI) -> None:
    """The middleware stack, innermost first: bearer gate, request timing, security headers, gzip."""
    # Read the token from the live config on every request so a rotation
    # (/api/config patch or a config-file edit) takes effect without a restart.
    app.add_middleware(
        BearerTokenMiddleware,
        get_token=lambda: current_webapp_config(app).auth_token,
    )

    # Wraps the bearer gate, so a 401 is timed too: every /api request gets a
    # Server-Timing header and a slow one logs where its time went.
    app.add_middleware(RequestTimingMiddleware)

    # Outside the gate, so a 401 refusal and every other reply carries the
    # frame, nosniff and referrer headers; inside gzip, which stays outermost.
    app.add_middleware(SecurityHeadersMiddleware)

    # Registered last so it is the outermost layer: an auth 401 or a
    # bodyless 304 passes through it unchanged. The one stream route
    # (session SSE) is ``text/event-stream``, which it never compresses.
    app.add_middleware(StreamSafeGZipMiddleware, bypass_paths=())


app = create_app()
