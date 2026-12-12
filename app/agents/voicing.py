"""Общая озвучка мастера и чтение прежних настроек по каналам."""

from __future__ import annotations

from dataclasses import dataclass

LINE, TEXT = "line", "text"
INTRO = "intro"  # подготовка к игре: только облако
CHANNELS = (LINE, TEXT)
CLOUD = "gemini"
PROVIDERS = ("gemini", "voicestudio")
KEYS = (
    *(f"tts_{kind}_{field}" for kind in CHANNELS for field in ("enabled", "provider", "voice")),
    "tts_intro_enabled",
    "tts_intro_voice",
)
MASTER_KEYS = ("tts_enabled", "tts_provider", "tts_voice")


@dataclass(frozen=True)
class Channel:
    provider: str | None  # None — источник сервера по умолчанию
    voice: str | None  # None — голос источника по умолчанию


def _source(st: dict, kind: str) -> Channel:
    key = f"tts_{kind}_"
    if key + "provider" in st:
        return Channel(st[key + "provider"], st.get(key + "voice"))
    return Channel(st.get("tts_provider"), st.get("tts_voice"))


def channel(settings: dict | None, kind: str) -> Channel | None:
    """Источник и голос канала; None — канал выключен."""
    st = settings or {}
    if not st.get("tts_enabled", True) or not st.get(f"tts_{kind}_enabled", kind == LINE):
        return None
    return _source(st, kind)


def intro(settings: dict | None) -> Channel | None:
    """Озвучка подготовки к игре: всегда облако. Голос свой, иначе голос облачного канала кампании."""
    st = settings or {}
    if not st.get("tts_enabled", True) or not st.get("tts_intro_enabled", True):
        return None
    if st.get("tts_intro_voice"):
        return Channel(CLOUD, st["tts_intro_voice"])
    for kind in (TEXT, LINE):
        src = _source(st, kind)
        if src.provider == CLOUD and src.voice:
            return Channel(CLOUD, src.voice)
    return Channel(CLOUD, None)


def master_settings(settings: dict | None) -> dict:
    """Единая настройка с переносом голоса из ранее включённых каналов."""
    st = settings or {}
    source = Channel(st.get("tts_provider"), st.get("tts_voice"))
    enabled = bool(st.get("tts_enabled", True))
    if any(key in st for key in KEYS):
        channel_settings = {**st, "tts_enabled": True}
        legacy = channel(channel_settings, TEXT) or channel(channel_settings, LINE) or intro(channel_settings)
        enabled = enabled and legacy is not None
        if legacy is not None:
            source = legacy
    return {
        "tts_enabled": enabled,
        "tts_provider": source.provider or CLOUD,
        "tts_voice": source.voice,
    }
