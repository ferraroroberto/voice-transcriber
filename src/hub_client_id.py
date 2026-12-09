"""The ``X-Client-Id`` header every request to a local LLM hub carries.

A hub logs which app and feature sent each request from this one header, in the
fleet form ``<repo>/<feature>``; a request without it cannot be attributed.
"""

from __future__ import annotations

from typing import Dict

CLIENT_ID_HEADER = "X-Client-Id"
_APP = "voice-transcriber"

# One id per feature that talks to the hub.
FEATURE_POLISH = "polish"
FEATURE_TRANSCRIBE = "transcribe"
FEATURE_HUB_PROBE = "hub-probe"


def client_id_headers(feature: str) -> Dict[str, str]:
    """The headers naming ``feature`` as the sender of one hub request."""
    return {CLIENT_ID_HEADER: f"{_APP}/{feature}"}
