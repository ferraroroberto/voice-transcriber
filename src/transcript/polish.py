"""Local-LLM-hub client for polishing transcripts.

Sends transcripts to `local-llm-hub` (Anthropic-shaped `/v1/messages`
endpoint) with a strict prompt that removes filler words only — no
rephrasing, no summarising, no reordering. The hub routes to whichever
model the caller picked. Clients address the model via a stable
version-free alias the hub maps to the current display_name:
`claude_haiku` / `claude_sonnet` / `claude_opus` for the Claude
subscription path, and `gemini_lite` / `gemini_flash` / `gemini_pro`
for the Google AI Pro path. When Anthropic or Google ship a new
version, only the hub's `display_name` needs updating — these aliases
stay the same.

Where the hub is comes from :mod:`src.hub_endpoint`: `llm_hub_url` in
`config/webapp_config.json`, else `FLEET_LOCAL_LLM_HUB_URL`, else
`~/.fleet/endpoints.toml` -- an address named any of these ways is the only one
used -- else the hub detected on this PC.
"""

from __future__ import annotations

# Standard library imports
import logging
import re
from dataclasses import dataclass
from typing import Optional

# Third-party imports
import requests

from src import hub_endpoint
from src.hub.hub_client_id import FEATURE_HUB_PROBE, FEATURE_POLISH, client_id_headers
from src.transcript.polish_prompts import FILLER_WORDS_SYSTEM_PROMPT

logger = logging.getLogger(__name__)

_THINK_BLOCK_RE = re.compile(r"<think\b[^>]*>.*?</think\s*>", re.DOTALL | re.IGNORECASE)
_OPEN_THINK_RE = re.compile(r"<think\b[^>]*>", re.IGNORECASE)


# The default polish prompt is the filler-word cleanup system prompt,
# owned by src.transcript.polish_prompts (single source of truth). Re-exported under
# this name for callers (and tests) that reference the polish module's
# default directly.
POLISH_SYSTEM_PROMPT = FILLER_WORDS_SYSTEM_PROMPT

DEFAULT_TIMEOUT = 120.0
# `GET /v1/models` only lists the registry, so a hub that is up answers well inside this.
HUB_PROBE_TIMEOUT_S = 2.0
# Reasoning models (qwen3.5-*, glm) emit a <think>...</think> chain before
# the answer; the hub strips it server-side, but only when both tags are
# present. With a tight budget the model can spend the whole allowance
# thinking and never close </think>, so the raw chain leaks through. 16k
# leaves comfortable headroom for typical transcript polishing; non-thinking
# models (gemma, claude) ignore the unused budget.
DEFAULT_MAX_TOKENS = 16384


class PolishError(Exception):
    """Raised when the LLM hub is unreachable or returns an error."""


@dataclass
class PolishResult:
    polished_text: str
    model: str
    request_payload: dict
    response_payload: dict


class PolishClient:
    """Thin wrapper around `local-llm-hub`'s `/v1/messages` endpoint."""

    def __init__(
        self,
        base_url: str = "",
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        # The saved setting; empty leaves the address to the hub resolver.
        self._saved = base_url
        self.timeout = timeout
        self._session = requests.Session()
        self._detector = hub_endpoint.Detector(hub_endpoint.candidates(), fetch=self._fetch_healthz)

    @property
    def base_url(self) -> str:
        """The named hub, else the one last detected; empty when unknown. Never blocks."""
        return hub_endpoint.resolve(self._saved, detector_fn=self._last_detected).url

    def close(self) -> None:
        self._session.close()

    def is_reachable(self) -> bool:
        """Quick liveness check — the hub answers `GET /v1/models` on success."""
        hub = self._hub()
        if not hub.url:
            return False
        if self._answers(hub.url):
            return True
        if hub.source != hub_endpoint.SOURCE_DETECTED:
            return False
        # A detected hub that went away: another may be listening.
        self._detector.reset()
        return bool(self._hub().url)

    def _hub(self) -> hub_endpoint.HubEndpoint:
        return hub_endpoint.resolve(self._saved, detect=True, detector_fn=self._detector.detect)

    def _last_detected(self) -> hub_endpoint.HubEndpoint:
        found, _fresh = self._detector.cached()
        return found or hub_endpoint.HubEndpoint("", hub_endpoint.SOURCE_UNKNOWN, "not looked for yet")

    def _answers(self, url: str) -> bool:
        try:
            # security-exempt: the hub address is the owner's llm_hub_url or the fixed loopback candidates from hub_endpoint, never a value a request names (POST /api/config cannot write it)
            return self._session.get(
                url + "/v1/models",
                headers=client_id_headers(FEATURE_HUB_PROBE),
                timeout=HUB_PROBE_TIMEOUT_S,
            ).status_code == 200
        except requests.RequestException:
            return False

    def _fetch_healthz(self, url: str, timeout: float) -> tuple[int, object]:
        """The detector's probe over this client's session; raises ``OSError`` on no answer."""
        # security-exempt: the hub address is the owner's llm_hub_url or the fixed loopback candidates from hub_endpoint, never a value a request names (POST /api/config cannot write it)
        response = self._session.get(url, headers=client_id_headers(FEATURE_HUB_PROBE), timeout=timeout)
        try:
            return response.status_code, response.json()
        except ValueError:
            return response.status_code, None

    def polish(
        self,
        text: str,
        model: str,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        system: Optional[str] = None,
    ) -> PolishResult:
        """Send `text` through the hub for polishing. Returns the cleaned text
        plus the raw request/response payloads for archival.

        ``system`` overrides the built-in filler-word prompt; pass the
        ``system`` field of any entry from
        :mod:`src.transcript.polish_prompts` to apply a different polish style.
        """
        if not text.strip():
            raise PolishError("nothing to polish (empty text)")

        # Someone is waiting on this call: a cached "no hub" is looked for again.
        last, _fresh = self._detector.cached()
        if last is not None and not last.url:
            self._detector.reset()
        hub = self._hub()
        if not hub.url:
            raise PolishError(
                f"no LLM hub to polish with ({hub.reason}); start one, "
                "or set llm_hub_url in config/webapp_config.json"
            )

        system_prompt = system if (system and system.strip()) else POLISH_SYSTEM_PROMPT
        url = hub.url + "/v1/messages"
        payload = {
            "model": model,
            "max_tokens": max_tokens,
            "system": system_prompt,
            "messages": [
                {
                    "role": "user",
                    # security-exempt: the instructions are in `system`; this user message holds only the tagged transcript
                    "content": f"<transcript>\n{text}\n</transcript>",
                }
            ],
        }

        logger.info(f"✨ POST {url} model={model}")
        try:
            response = self._session.post(  # security-exempt: owner's llm_hub_url, no request names it
                url,
                json=payload,
                timeout=self.timeout,
                headers={"Content-Type": "application/json", **client_id_headers(FEATURE_POLISH)},
            )
        except requests.RequestException as exc:
            # A detected hub that stopped answering is looked for again next time.
            if isinstance(exc, requests.ConnectionError):
                self._detector.reset()
            raise PolishError(
                f"could not reach LLM hub at {url}: {exc}"
            ) from exc

        if response.status_code != 200:
            raise PolishError(
                f"hub returned {response.status_code}: {response.text[:500]}"
            )

        try:
            body = response.json()
        except ValueError as exc:
            raise PolishError(f"hub returned non-JSON: {exc}") from exc

        polished = _extract_text(body)
        stop_reason = body.get("stop_reason")
        if _OPEN_THINK_RE.search(polished) or (
            not polished and stop_reason == "max_tokens"
        ):
            raise PolishError(
                f"polish model exhausted its token budget while reasoning "
                f"(model={model}, stop_reason={stop_reason}). Try one of "
                f"the claude_* or gemini_* models."
            )
        if not polished:
            raise PolishError(
                f"hub returned an empty response (model={model})"
            )

        return PolishResult(
            polished_text=polished,
            model=model,
            request_payload=payload,
            response_payload=body,
        )


def _extract_text(body: dict) -> str:
    """Pull the assistant's text out of an Anthropic-shaped response.

    Strips any complete ``<think>...</think>`` blocks the hub didn't catch
    (defence in depth — the hub already does this, but a future shape change
    shouldn't leak reasoning into the user-facing transcript). Unterminated
    ``<think>`` blocks are left intact so the caller can detect the
    mid-reasoning truncation case and surface a clearer error.
    """
    content = body.get("content")
    if not isinstance(content, list):
        return ""
    parts = []
    for block in content:
        if isinstance(block, dict) and block.get("type") == "text":
            parts.append(str(block.get("text", "")))
    return _THINK_BLOCK_RE.sub("", "".join(parts)).strip()
