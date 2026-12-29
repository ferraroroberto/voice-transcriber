"""Webapp config + reachability status.

``GET/POST /api/config`` read and patch ``webapp_config.json``;
``GET /api/status`` probes whisper, the LLM hub, and ffmpeg; ``recheck_ffmpeg``
looks for ffmpeg again instead of serving the cached answer.
"""

from __future__ import annotations

# Standard library imports
from typing import Any, Dict

# Third-party imports
from fastapi import APIRouter, FastAPI, HTTPException, Request

from app.webapp.routers._helpers import (
    PROJECT_ROOT,
    adopt_webapp_config,
    current_webapp_config,
    maybe_json,
)
from src.audio.ffmpeg_tool import FFMPEG_INSTALL_COMMAND, find_ffmpeg
from src.runtime.probe_cache import ProbeCache
from src.settings.app_config import resolve_iso
from src.settings.webapp_config import (
    WebappConfig,
    config_to_client_dict,
    rolling_interval_for,
    update_webapp_config,
)
from src.transcript.polish_prompts import load_polish_prompts

router = APIRouter()


@router.get("/api/config")
async def get_config(request: Request) -> Dict[str, Any]:
    cfg: WebappConfig = current_webapp_config(request.app)
    app_cfg = request.app.state.app_config
    prompts = load_polish_prompts()
    data = config_to_client_dict(cfg)
    data.update(
        {
            "polish_prompts": [
                {
                    "id": p.id,
                    "label": p.label,
                    "description": p.description,
                    "system": p.system,
                }
                for p in prompts
            ],
            # Languages exposed in the picker — narrowed by
            # AppConfig.enabled_languages when set, otherwise the full
            # 99-language Whisper list. Sorted alphabetically by label so
            # the dropdown reads naturally. Each entry carries both the ISO
            # code (sent to the server) and the display label.
            "languages": sorted(
                [{"iso": iso, "label": label}
                 for iso, label in app_cfg.enabled_language_map().items()],
                key=lambda e: e["label"],
            ),
            "language_default": resolve_iso(app_cfg.language) or "en",
        }
    )
    return data


@router.post("/api/config")
async def patch_config(request: Request) -> Dict[str, Any]:
    body = await maybe_json(request)
    allowed = {
        "polish_model_default",
        "polish_prompt_default",
        "force_builtin_mic_default",
        "preferred_mic_id",
        "computer_input_id",
        "history_retention_days",
        "transcript_retention_days",
        "vad_auto_stop_enabled",
        "auto_stop_silence_ms",
        "gain_boost_enabled",
        "gain_boost_db",
        "task_os_enabled",
        "recording_quality",
    }
    patch = {k: v for k, v in body.items() if k in allowed}
    if "rolling_transcription_enabled" in body:
        enabled = body["rolling_transcription_enabled"]
        if not isinstance(enabled, bool):
            raise HTTPException(
                status_code=400, detail="rolling_transcription_enabled must be true or false",
            )
        current = current_webapp_config(request.app).partial_interval_seconds
        patch["partial_interval_seconds"] = rolling_interval_for(enabled, current)
    try:
        new_cfg = update_webapp_config(**patch)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    adopt_webapp_config(request.app, new_cfg)
    return {"ok": True, "config": config_to_client_dict(new_cfg)}


def build_status_cache(app: FastAPI) -> ProbeCache:
    """The reachability probes behind ``/api/status``.

    Each probe resolves its client through ``app.state`` when it runs, so a
    swapped client is probed, not the one captured at build time.
    """
    def whisper() -> Dict[str, Any]:
        st = app.state.server_manager.status()
        return {
            "running": st.running,
            "ownership": st.ownership,
            "base_url": st.base_url,
            "detail": st.detail,
            "listener": st.listener,
            "engine": st.engine,
            "model": st.model,
            "hub_asr": st.hub_asr,
        }

    return ProbeCache({
        "whisper": whisper,
        "llm_hub": lambda: app.state.polish_client.is_reachable(),
        "ffmpeg": lambda: find_ffmpeg(PROJECT_ROOT) is not None,
    })


@router.get("/api/status")
def status(request: Request, recheck_ffmpeg: bool = False) -> Dict[str, Any]:
    """Whisper, hub and ffmpeg state, served from the probe cache.

    A plain ``def`` so FastAPI runs it on a worker thread: the bounded wait
    on a cold probe must not hold the event loop. A probe with no answer is
    ``null`` (unknown), never ``false``; ``age_seconds`` says how old each
    answer is. ``whisper.listener`` says what holds the ASR port; ``engine``
    and ``model`` are the ASR backend's own report (``model`` is null when it
    gives none, as an external whisper.cpp does). ``whisper.hub_asr`` is set
    while nothing listens because setup chose the hub's ASR: ``waiting`` for it
    on this port, or served ``elsewhere``. ``recheck_ffmpeg`` drops the
    cached ffmpeg answer first (the "Check again" button after an install).
    """
    app = request.app
    cache: ProbeCache = app.state.status_cache
    if recheck_ffmpeg:
        cache.forget("ffmpeg")
    whisper, whisper_age = cache.read("whisper")
    hub, hub_age = cache.read("llm_hub")
    ffmpeg, ffmpeg_age = cache.read("ffmpeg")
    if whisper is None:
        whisper = {
            "running": None,
            "ownership": None,
            "base_url": app.state.server_manager.config.base_url,
            "detail": "not checked yet",
            "listener": None,
            "engine": None,
            "model": None,
            "hub_asr": None,
        }
    return {
        "whisper": whisper,
        "llm_hub": {"reachable": hub, "base_url": app.state.polish_client.base_url},
        "ffmpeg_present": ffmpeg,
        "ffmpeg_install_command": FFMPEG_INSTALL_COMMAND,
        "age_seconds": {
            name: None if age is None else round(age, 1)
            for name, age in (("whisper", whisper_age), ("llm_hub", hub_age), ("ffmpeg", ffmpeg_age))
        },
    }
