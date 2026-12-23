"""Application-level configuration loader (separate from server config)."""

from __future__ import annotations

# Standard library imports
import json
import logging
import platform
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from src.hub.asr_choice import FILE_NAME as ASR_CHOICE_FILE
from src.hub.asr_choice import load_asr_choice

logger = logging.getLogger(__name__)

# Full Whisper language map (99 entries) — ISO 639-1 (or 3-letter for haw/yue)
# keyed to a human-readable label. Mirrors whisper.cpp's `g_lang` table so any
# code Whisper accepts is in the picker. Order is alphabetical-by-label
# at module top so dropdowns render naturally; lookups by ISO are O(1) via
# the dict regardless.
WHISPER_LANGUAGES: Dict[str, str] = {
    "af": "Afrikaans", "sq": "Albanian", "am": "Amharic", "ar": "Arabic",
    "hy": "Armenian", "as": "Assamese", "az": "Azerbaijani", "ba": "Bashkir",
    "eu": "Basque", "be": "Belarusian", "bn": "Bengali", "bs": "Bosnian",
    "br": "Breton", "bg": "Bulgarian", "my": "Burmese", "yue": "Cantonese",
    "ca": "Catalan", "zh": "Chinese", "hr": "Croatian", "cs": "Czech",
    "da": "Danish", "nl": "Dutch", "en": "English", "et": "Estonian",
    "fo": "Faroese", "fi": "Finnish", "fr": "French", "gl": "Galician",
    "ka": "Georgian", "de": "German", "el": "Greek", "gu": "Gujarati",
    "ht": "Haitian Creole", "ha": "Hausa", "haw": "Hawaiian", "he": "Hebrew",
    "hi": "Hindi", "hu": "Hungarian", "is": "Icelandic", "id": "Indonesian",
    "it": "Italian", "ja": "Japanese", "jw": "Javanese", "kn": "Kannada",
    "kk": "Kazakh", "km": "Khmer", "ko": "Korean", "lo": "Lao",
    "la": "Latin", "lv": "Latvian", "ln": "Lingala", "lt": "Lithuanian",
    "lb": "Luxembourgish", "mk": "Macedonian", "mg": "Malagasy", "ms": "Malay",
    "ml": "Malayalam", "mt": "Maltese", "mi": "Maori", "mr": "Marathi",
    "mn": "Mongolian", "ne": "Nepali", "no": "Norwegian", "nn": "Nynorsk",
    "oc": "Occitan", "ps": "Pashto", "fa": "Persian", "pl": "Polish",
    "pt": "Portuguese", "pa": "Punjabi", "ro": "Romanian", "ru": "Russian",
    "sa": "Sanskrit", "sr": "Serbian", "sn": "Shona", "sd": "Sindhi",
    "si": "Sinhala", "sk": "Slovak", "sl": "Slovenian", "so": "Somali",
    "es": "Spanish", "su": "Sundanese", "sw": "Swahili", "sv": "Swedish",
    "tl": "Tagalog", "tg": "Tajik", "ta": "Tamil", "tt": "Tatar",
    "te": "Telugu", "th": "Thai", "bo": "Tibetan", "tr": "Turkish",
    "tk": "Turkmen", "uk": "Ukrainian", "ur": "Urdu", "uz": "Uzbek",
    "vi": "Vietnamese", "cy": "Welsh", "yi": "Yiddish", "yo": "Yoruba",
}

# Legacy mode names — the original 3-language picker accepted lowercased
# English names. Keep the table around so existing config.json files don't
# break and so the tk window's old constants resolve.
_LEGACY_MODE_TO_ISO: Dict[str, str] = {
    "english": "en", "spanish": "es", "italian": "it",
    # Pass-through for any other label spelled out in lowercase.
    **{label.lower(): iso for iso, label in WHISPER_LANGUAGES.items()},
}

VALID_LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


def resolve_iso(language: Optional[str]) -> Optional[str]:
    """Normalize an ``AppConfig.language`` value to a Whisper ISO code.

    Accepts:
    - ISO codes already in ``WHISPER_LANGUAGES`` ("en", "es", "haw", ...)
    - Legacy lowercase mode names ("english", "spanish")
    - Title-case labels ("English", "Spanish")
    - ``None`` / empty → returns ``None`` (whisper auto-detect)
    """
    if not language:
        return None
    val = language.strip()
    if val in WHISPER_LANGUAGES:
        return val
    lowered = val.lower()
    if lowered in _LEGACY_MODE_TO_ISO:
        return _LEGACY_MODE_TO_ISO[lowered]
    return None


@dataclass
class AppConfig:
    language: str = "english"
    max_record_seconds: int = 300
    sample_rate: int = 16000
    preferred_mics: Optional[List[str]] = None
    machine_specific_mics: Dict[str, List[str]] = field(default_factory=dict)
    hotkey: str = "<F8>"
    auto_copy: bool = True
    auto_start_server: bool = False
    log_level: str = "INFO"
    # Caret injection — when True, the tray simulates Ctrl+V into the focused
    # window after a hotkey-driven transcription, so the text lands at the
    # caret instead of just on the clipboard. Hotkey-flow only; tk-window
    # records are unaffected.
    auto_paste_after_hotkey: bool = True
    # When True, the global hotkey is consumed before reaching the focused
    # window (pynput low-level hook). Avoids collisions like a function key
    # (e.g. F10) opening an app's menu/ribbon. Tray menu exposes a live
    # toggle; default on.
    suppress_hotkey: bool = True
    # Toast notifications for record/transcribe lifecycle events. Tray menu
    # exposes a live toggle; turn off for a fully silent workflow once the
    # app is trusted.
    show_notifications: bool = True
    # Push-to-talk threshold: hold the hotkey ≥ this many ms and release
    # ends the take. Anything shorter is treated as a tap (toggle).
    ptt_threshold_ms: int = 600
    # A saved address for the primary transcription endpoint; empty means this
    # computer's local-llm-hub (`transcription_client.transcribe_hub` says
    # which). The hub resolves the `roles.audio.transcribe` chain — parakeet
    # (Mac ANE) primary with an automatic whisper failover — and records the
    # request in its observability ring. No `model` field is sent, so the hub
    # applies the role rather than a concrete model. When the hub process itself
    # is unreachable, the client falls back to the local whisper-server the app
    # already owns (see `build_transcription_client`), so dictation is never
    # worse than the pre-hub direct-:8090 path.
    transcribe_base_url: str = ""
    # The hub setup recorded as serving this PC's speech recognition, read from
    # asr_choice.json; ranks below a saved or machine-wide address.
    asr_hub_url: str = ""
    # Translation server URL — a second whisper-server instance loaded with
    # a translate-capable model (e.g. ggml-medium.bin). When the translate
    # toggle is on, requests route here instead of the primary turbo server.
    # Defaults to the local-llm-hub's :8091 contract. (Translate keeps its own
    # proven whisper endpoint — it does not route through the hub role.)
    translate_base_url: str = "http://127.0.0.1:8091"
    # Optional webapp section — when missing, the tray spawns the webapp
    # on `:8443` with default settings. Set webapp.enabled:false to opt out.
    webapp: Dict = field(default_factory=dict)
    # ISO codes to expose in the language picker (tk window + webapp). When
    # None or empty, all 99 Whisper languages are shown. Underlying CLI/API
    # paths still accept any ISO — this only narrows the UI.
    enabled_languages: Optional[List[str]] = None

    @property
    def whisper_language(self) -> Optional[str]:
        """ISO language code for the configured dictation mode (None = auto)."""
        return resolve_iso(self.language)

    def enabled_language_map(self) -> Dict[str, str]:
        """Return ``{iso: label}`` filtered by ``enabled_languages``.

        Falls back to the full Whisper map when no allowlist is configured.
        Unknown ISO codes in the allowlist are silently dropped.
        """
        if not self.enabled_languages:
            return dict(WHISPER_LANGUAGES)
        return {
            iso: WHISPER_LANGUAGES[iso]
            for iso in self.enabled_languages
            if iso in WHISPER_LANGUAGES
        }

    @property
    def hotkey_label(self) -> str:
        """Human-readable form of ``hotkey`` (e.g. ``<f8>`` → ``F8``)."""
        parts = []
        for token in self.hotkey.split("+"):
            token = token.strip().lstrip("<").rstrip(">")
            if not token:
                continue
            parts.append(token.capitalize() if len(token) > 1 else token.upper())
        return "+".join(parts)

    def resolve_preferred_mics(self) -> List[str]:
        """Pick the mic list for the current machine (explicit > machine-map > [])."""
        if self.preferred_mics:
            return self.preferred_mics
        machine = _machine_name()
        # The "*" entry serves a computer with no entry of its own, so the
        # tracked config can list mics without naming a computer.
        mapped = self.machine_specific_mics.get(machine) or self.machine_specific_mics.get("*")
        if mapped:
            logger.info(f"🎙️  Using machine-specific mics for '{machine}': {mapped}")
            return mapped
        logger.info(f"🎙️  No mic preferences for '{machine}' — will use the system default")
        return []


def _machine_name() -> str:
    try:
        return platform.node().lower()
    except Exception:
        return "unknown"


# Fields whose raw JSON value is treated as "absent" when falsy (empty
# string / empty dict), not just when the key is missing entirely — the
# optional mic/language overrides and the hub URLs fall back to their
# declared dataclass default even when a stale falsy value was persisted.
_OR_ABSENT_FIELDS = frozenset(
    {
        "preferred_mics",
        "machine_specific_mics",
        "transcribe_base_url",
        "translate_base_url",
        "webapp",
        "enabled_languages",
    }
)


def _caster_for(default: Any) -> Callable[[Any], Any]:
    """Infer a JSON-value coercion from a field's default value's type."""
    if default is None:
        return lambda v: v
    py_type = type(default)
    return list if py_type is list else py_type


def load_app_config(path: Optional[Path] = None) -> AppConfig:
    """Load `config/config.json` from next to this file (or an override).

    ``asr_hub_url`` comes from the ``asr_choice.json`` beside it.
    """
    if path is None:
        path = Path(__file__).resolve().parents[2] / "config" / "config.json"
    else:
        path = Path(path).resolve()

    if not path.exists():
        logger.warning(f"📂 Config not found at {path}, using defaults")
        return _with_asr_choice(AppConfig(), path.parent)

    raw = json.loads(path.read_text(encoding="utf-8"))
    _validate(raw)

    # One field list (dataclasses.fields()), not a hand-written copy of
    # every default: each field's own declared default supplies both the
    # fallback value and — via its Python type — the JSON coercion, so a
    # new knob needs no reader edit. Mirrors load_webapp_config's loop.
    defaults = AppConfig()
    kwargs: Dict[str, Any] = {}
    for f in fields(AppConfig):
        default = getattr(defaults, f.name)
        if f.name in _OR_ABSENT_FIELDS:
            raw_value = raw.get(f.name) or default
        else:
            raw_value = raw.get(f.name, default)
        kwargs[f.name] = _caster_for(default)(raw_value)
    return _with_asr_choice(AppConfig(**kwargs), path.parent)


def _with_asr_choice(config: AppConfig, config_dir: Path) -> AppConfig:
    choice = load_asr_choice(config_dir / ASR_CHOICE_FILE)
    config.asr_hub_url = choice.hub_asr_url if choice is not None else ""
    return config


def _validate(raw: Dict) -> None:
    if "language" in raw and resolve_iso(raw["language"]) is None:
        raise ValueError(
            f"language must be a Whisper ISO code or English name "
            f"(e.g. 'en', 'english'); got {raw['language']!r}"
        )
    if "enabled_languages" in raw and raw["enabled_languages"] is not None:
        v = raw["enabled_languages"]
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            raise ValueError("enabled_languages must be a list of ISO code strings")
        unknown = [x for x in v if x not in WHISPER_LANGUAGES]
        if unknown:
            raise ValueError(
                f"enabled_languages contains unknown ISO codes: {unknown}"
            )
        if v and "language" in raw:
            iso = resolve_iso(raw["language"])
            if iso is not None and iso not in v:
                raise ValueError(
                    f"language {raw['language']!r} (iso={iso!r}) is not in "
                    f"enabled_languages {v}"
                )
    if "log_level" in raw and raw["log_level"] not in VALID_LOG_LEVELS:
        raise ValueError(f"log_level must be one of {VALID_LOG_LEVELS}")
    if "max_record_seconds" in raw:
        v = raw["max_record_seconds"]
        if not isinstance(v, int) or v <= 0:
            raise ValueError("max_record_seconds must be a positive integer")
