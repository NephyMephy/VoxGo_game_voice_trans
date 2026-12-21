from dataclasses import dataclass
import ipaddress
import re
from voxgo.config.models import (
    OverlayConfig as OverlayConfig,
    HotkeyConfig as HotkeyConfig,
    RuntimeConfig as RuntimeConfig,
    DebugConfig as DebugConfig,
)

from voxgo.audio.capture import AudioConfig
from voxgo.i18n import UI_LANGUAGE_ZH, normalize_ui_language
from voxgo.mobile.server import WebSocketConfig
from voxgo.asr.whisper_engine import WhisperConfig
from voxgo.translation import TranslationConfig
from voxgo.update.checker import UpdateSettings
from voxgo.languages import LANGUAGE_ALIASES as LANGUAGE_ALIASES, LANGUAGE_NAMES as LANGUAGE_NAMES, OPPOSITE_LANGUAGE as OPPOSITE_LANGUAGE
from voxgo.languages import normalize_language_code as _normalize_language_code


WHISPER_DEVICE_NAMES = {
    "auto": "自动检测（GPU 优先）",
    "cuda": "NVIDIA GPU / CUDA",
    "cpu": "CPU",
}


@dataclass
class AppConfig:
    audio: AudioConfig = None
    whisper: WhisperConfig = None
    translation: TranslationConfig = None
    overlay: OverlayConfig = None
    websocket: WebSocketConfig = None
    hotkeys: HotkeyConfig = None
    app: RuntimeConfig = None
    debug: DebugConfig = None
    update: UpdateSettings = None


OPERATING_MODES = ("standalone", "client", "server")


def normalize_network_settings(config):
    """Validate persisted network settings before they reach socket or UI code."""
    mode = str(getattr(config.app, "mode", "standalone") or "").strip().lower()
    config.app.mode = mode if mode in OPERATING_MODES else "standalone"
    for name, default in (("server_host", "127.0.0.1"), ("bind_host", "127.0.0.1")):
        value = str(getattr(config.app, name, default) or default).strip()
        candidate = value.strip("[]")
        try:
            ipaddress.ip_address(candidate)
            valid = True
        except ValueError:
            valid = bool(re.fullmatch(r"[A-Za-z0-9.-]{1,253}", candidate))
        setattr(config.app, name, candidate if valid else default)
    for name, default, low, high in (("server_port", 8766, 1, 65535), ("max_clients", 4, 1, 64)):
        try:
            value = int(getattr(config.app, name, default))
        except (ValueError, TypeError, OverflowError):
            value = default
        setattr(config.app, name, max(low, min(high, value)))
    token = str(getattr(config.app, "auth_token", "") or "")
    config.app.auth_token = token[:256]
    config.app.forward_audio = bool(getattr(config.app, "forward_audio", False))


def normalize_language_code(value: str, default: str = "en") -> str:
    return _normalize_language_code(value, default)


def normalize_whisper_device(value: str) -> str:
    value = (value or "").strip().lower()
    aliases = {
        "gpu": "cuda",
        "nvidia": "cuda",
        "nvidia gpu": "cuda",
        "自动": "auto",
        "自动检测": "auto",
    }
    value = aliases.get(value, value)
    return value if value in WHISPER_DEVICE_NAMES else "auto"


def ui_language_of(config) -> str:
    return normalize_ui_language(getattr(getattr(config, "app", None), "language", UI_LANGUAGE_ZH))
