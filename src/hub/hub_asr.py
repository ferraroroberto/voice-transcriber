"""Ask the hub whether it serves the transcribe role's ASR on this PC, and record it.

Two routes answer it, on both `local-llm-hub` and `local-llm-hub-lite`:

* ``GET /admin/api/roles`` names the ``audio.transcribe`` model and its fallbacks;
* ``GET /v1/audio/health`` lists the audio backends the hub serves on its own PC,
  one still loading its model included.

The hub has a local ASR backend when a model of the first is a ``whisper``
backend of the second. The hub asked is the one :mod:`src.hub_endpoint` is told
about (``llm_hub_url``, the environment variable or the machine's endpoints
file), or with none named the first of its candidate addresses on this PC that
answers as a hub. Anything that stops the question being answered is
``unknown``, never "no ASR".
"""

from __future__ import annotations

# Standard library imports
import json
import logging
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable, Dict, List, Tuple
from urllib.parse import urlsplit

# Third-party imports
import requests

from src import hub_endpoint, runtime_files
from src.hub.asr_choice import (
    CHOICE_HUB,
    CHOICE_OWN,
    CHOICE_UNKNOWN,
    FILE_NAME,
    AsrChoice,
)
from src.hub.hub_client_id import FEATURE_HUB_PROBE, client_id_headers
from src.runtime.process_supervisor import is_port_in_use
from src.transcript.polish import HUB_PROBE_TIMEOUT_S

logger = logging.getLogger(__name__)

TRANSCRIBE_ROLE = "audio.transcribe"
_LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")
# The full hub probes its audio backends one after another, about a second for each
# one that is down (measured 4.1 s); only setup waits on this.
_HEALTH_TIMEOUT_S = 20.0

PortProbe = Callable[[str, int], bool]


class _NoAnswer(Exception):
    """A question the hub did not answer; the message says which and how."""


def ask_hub(
    configured_url: str,
    session: requests.Session,
    port_held: PortProbe = is_port_in_use,
) -> AsrChoice:
    """The ASR choice this PC's hub setup leads to."""
    named = hub_endpoint.configured(saved=configured_url)
    if named is None:
        return _ask_usual_places(session, port_held)
    if not named.url:
        return AsrChoice(CHOICE_UNKNOWN, reason=named.reason)
    host = urlsplit(named.url).hostname
    if not host:
        return AsrChoice(CHOICE_UNKNOWN, reason=f"the hub address {named.url!r} has no host")
    if host not in _LOOPBACK_HOSTS:
        return AsrChoice(CHOICE_OWN, reason=f"the configured hub {named.url} is not on this PC")
    return _ask(named.url, session)


def _ask_usual_places(session: requests.Session, port_held: PortProbe) -> AsrChoice:
    candidates = hub_endpoint.candidates()
    for url in candidates:
        parts = urlsplit(url)
        # A closed loopback port can take seconds to refuse on Windows, which
        # would read as a hub that does not answer.
        if not port_held(parts.hostname or "", parts.port or 80):
            continue
        try:
            # security-exempt: the hub address is the owner's llm_hub_url or the fixed loopback candidates from hub_endpoint, never a value a request names (POST /api/config cannot write it)
            response = session.get(
                url + "/v1/models",
                headers=client_id_headers(FEATURE_HUB_PROBE),
                timeout=HUB_PROBE_TIMEOUT_S,
            )
        except requests.RequestException as exc:
            return AsrChoice(
                CHOICE_UNKNOWN,
                reason=f"{url} is listening but did not answer ({type(exc).__name__})",
            )
        if response.status_code >= 500:
            return AsrChoice(CHOICE_UNKNOWN, reason=f"{url} answered HTTP {response.status_code}")
        if _is_model_list(response):
            return _ask(url, session)
    return AsrChoice(
        CHOICE_OWN,
        reason=f"no hub is configured and none runs on {' or '.join(candidates)}",
    )


def _is_model_list(response: requests.Response) -> bool:
    if response.status_code != 200:
        return False
    try:
        body = response.json()
    except ValueError:
        return False
    return isinstance(body, dict) and isinstance(body.get("data"), list)


def _ask(url: str, session: requests.Session) -> AsrChoice:
    try:
        chain = _transcribe_chain(url, session)
        if not chain:
            return AsrChoice(CHOICE_OWN, reason=f"the hub at {url} names no {TRANSCRIBE_ROLE} model")
        backends = _local_audio_backends(url, session)
    except _NoAnswer as exc:
        return AsrChoice(CHOICE_UNKNOWN, reason=f"the hub at {url} did not say: {exc}")
    for model_id in chain:
        for backend in backends:
            if backend.get("id") == model_id and backend.get("backend") == "whisper":
                port = backend.get("port")
                return AsrChoice(
                    CHOICE_HUB,
                    reason=f"the hub at {url} serves {model_id} for {TRANSCRIBE_ROLE}",
                    hub_url=url,
                    asr_port=port if isinstance(port, int) else None,
                )
    return AsrChoice(
        CHOICE_OWN,
        reason=f"the hub at {url} serves none of {', '.join(chain)} on this PC",
    )


def _transcribe_chain(url: str, session: requests.Session) -> List[str]:
    """The transcribe role's model and its fallbacks; empty when it names none."""
    roles = _get_json(url, "/admin/api/roles", session, (200,)).get("roles")
    if not isinstance(roles, dict):
        raise _NoAnswer("GET /admin/api/roles holds no roles")
    role = roles.get(TRANSCRIBE_ROLE)
    if role is None:
        return []
    if not isinstance(role, dict):
        raise _NoAnswer(f"GET /admin/api/roles holds an unreadable {TRANSCRIBE_ROLE}")
    fallback = role.get("fallback") or []
    if not isinstance(fallback, list):
        raise _NoAnswer(f"GET /admin/api/roles holds an unreadable {TRANSCRIBE_ROLE} fallback")
    names = [role.get("model_id"), *fallback]
    return [name for name in names if isinstance(name, str) and name]


def _local_audio_backends(url: str, session: requests.Session) -> List[Dict[str, Any]]:
    # 503 is the route's own "degraded / none", with the same body as 200.
    body = _get_json(url, "/v1/audio/health", session, (200, 503), _HEALTH_TIMEOUT_S)
    if body.get("status") == "refused":
        raise _NoAnswer(f"it refused its transcription target ({body.get('detail')})")
    backends = body.get("backends")
    if not isinstance(backends, list):
        raise _NoAnswer("GET /v1/audio/health lists no backends")
    return [b for b in backends if isinstance(b, dict)]


def _get_json(
    url: str,
    path: str,
    session: requests.Session,
    statuses: Tuple[int, ...],
    timeout: float = HUB_PROBE_TIMEOUT_S,
) -> Dict[str, Any]:
    try:
        # security-exempt: the hub address is the owner's llm_hub_url or the fixed loopback candidates from hub_endpoint, never a value a request names (POST /api/config cannot write it)
        response = session.get(url + path, headers=client_id_headers(FEATURE_HUB_PROBE), timeout=timeout)
    except requests.RequestException as exc:
        raise _NoAnswer(f"no answer to GET {path} ({type(exc).__name__})") from exc
    if response.status_code not in statuses:
        raise _NoAnswer(f"GET {path} answered HTTP {response.status_code}")
    try:
        body = response.json()
    except ValueError as exc:
        raise _NoAnswer(f"GET {path} is not JSON") from exc
    if not isinstance(body, dict):
        raise _NoAnswer(f"GET {path} is not a JSON object")
    return body


def _configured_hub(config_dir: Path) -> str:
    """``llm_hub_url``, empty when the config names none or does not exist."""
    path = config_dir / "webapp_config.json"
    if not path.exists():
        return ""
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict):
        raise ValueError(f"{path.name} is not a JSON object")
    return str(raw.get("llm_hub_url") or "")


def record_asr_choice(
    config_dir: Path,
    session: requests.Session,
    port_held: PortProbe = is_port_in_use,
) -> AsrChoice:
    """Ask, write ``config_dir/asr_choice.json`` and return what was written."""
    try:
        configured = _configured_hub(config_dir)
    except (OSError, ValueError) as exc:
        choice = AsrChoice(
            CHOICE_UNKNOWN,
            reason=f"webapp_config.json could not be read, so the configured hub is not known ({type(exc).__name__})",
        )
    else:
        choice = ask_hub(configured, session, port_held)
    runtime_files.save_text(config_dir / FILE_NAME, json.dumps(asdict(choice), indent=2) + "\n")
    level = logging.WARNING if choice.choice == CHOICE_UNKNOWN else logging.INFO
    logger.log(level, f"🗣️  Speech recognition choice: {choice.choice} ({choice.reason})")
    return choice
