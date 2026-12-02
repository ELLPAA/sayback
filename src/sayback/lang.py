from __future__ import annotations

import os
import re

LANGUAGE_NAMES: dict[str, str] = {
    "en": "English",
    "fa": "Persian (Farsi)",
    "ar": "Arabic",
    "tr": "Turkish",
    "de": "German",
    "fr": "French",
    "es": "Spanish",
    "ru": "Russian",
    "zh": "Chinese",
    "ja": "Japanese",
    "ko": "Korean",
    "hi": "Hindi",
}

VOICE_CATALOG: dict[str, dict[str, str]] = {
    "en": {"default": "en-US-AndrewNeural", "male": "en-US-AndrewNeural", "female": "en-US-AriaNeural"},
    "fa": {"default": "fa-IR-FaridNeural", "male": "fa-IR-FaridNeural", "female": "fa-IR-DilaraNeural"},
    "ar": {"default": "ar-SA-HamedNeural", "male": "ar-SA-HamedNeural", "female": "ar-EG-SalmaNeural"},
    "tr": {"default": "tr-TR-AhmetNeural", "male": "tr-TR-AhmetNeural", "female": "tr-TR-EmelNeural"},
    "de": {"default": "de-DE-ConradNeural", "male": "de-DE-ConradNeural", "female": "de-DE-KatjaNeural"},
    "fr": {"default": "fr-FR-HenriNeural", "male": "fr-FR-HenriNeural", "female": "fr-FR-DeniseNeural"},
    "es": {"default": "es-ES-AlvaroNeural", "male": "es-ES-AlvaroNeural", "female": "es-ES-ElviraNeural"},
    "ru": {"default": "ru-RU-DmitryNeural", "male": "ru-RU-DmitryNeural", "female": "ru-RU-SvetlanaNeural"},
    "zh": {"default": "zh-CN-YunxiNeural", "male": "zh-CN-YunxiNeural", "female": "zh-CN-XiaoxiaoNeural"},
    "ja": {"default": "ja-JP-KeitaNeural", "male": "ja-JP-KeitaNeural", "female": "ja-JP-NanamiNeural"},
    "ko": {"default": "ko-KR-InJoonNeural", "male": "ko-KR-InJoonNeural", "female": "ko-KR-SunHiNeural"},
    "hi": {"default": "hi-IN-MadhurNeural", "male": "hi-IN-MadhurNeural", "female": "hi-IN-SwaraNeural"},
}

VOICE_ALIASES: dict[str, str] = {
    "andrew": "en-US-AndrewNeural",
    "aria": "en-US-AriaNeural",
    "farid": "fa-IR-FaridNeural",
    "dilara": "fa-IR-DilaraNeural",
    "hamed": "ar-SA-HamedNeural",
    "salma": "ar-EG-SalmaNeural",
    "ahmet": "tr-TR-AhmetNeural",
    "emel": "tr-TR-EmelNeural",
    "conrad": "de-DE-ConradNeural",
    "katja": "de-DE-KatjaNeural",
    "henri": "fr-FR-HenriNeural",
    "denise": "fr-FR-DeniseNeural",
    "alvaro": "es-ES-AlvaroNeural",
    "elvira": "es-ES-ElviraNeural",
    "dmitry": "ru-RU-DmitryNeural",
    "svetlana": "ru-RU-SvetlanaNeural",
    "yunxi": "zh-CN-YunxiNeural",
    "xiaoxiao": "zh-CN-XiaoxiaoNeural",
    "keita": "ja-JP-KeitaNeural",
    "nanami": "ja-JP-NanamiNeural",
    "injoon": "ko-KR-InJoonNeural",
    "sunhi": "ko-KR-SunHiNeural",
    "madhur": "hi-IN-MadhurNeural",
    "swara": "hi-IN-SwaraNeural",
}


def get_voice_catalog_payload() -> list[dict[str, str]]:
    """Return structured 12-language voice metadata for CLI/UI consumers."""
    items: list[dict[str, str]] = []
    for code, presets in VOICE_CATALOG.items():
        items.append(
            {
                "lang": code,
                "label": LANGUAGE_NAMES.get(code, code.upper()),
                "default": presets["default"],
                "male": presets["male"],
                "female": presets["female"],
            }
        )
    return items


_TECH_TOKEN_RE = re.compile(
    r"(?:--?[A-Za-z0-9_-]+|[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+|\b[A-Za-z0-9_-]+\.[A-Za-z0-9_.-]+\b|\b[A-Za-z]*[a-z][A-Z][A-Za-z0-9]*\b|\b[A-Z0-9_]{2,}\b)"
)

_PERSIAN_CHARS = set("پچژگکیۀ")
_ARABIC_CHARS = set("ةىكيأإ")
_PERSIAN_WORDS = {"است", "های", "این", "برای", "شود", "دارد", "کرد", "شد", "باید", "چون", "ولی", "اگر", "در", "به", "از", "که", "را", "می"}
_ARABIC_WORDS = {"في", "من", "على", "إلى", "هذا", "هذه", "التي", "الذي", "كان", "ليس", "مع", "عن", "أن"}

_TR_WORDS = {"ve", "bir", "için", "olan", "olarak", "değil", "ama", "çok", "daha", "gibi"}
_DE_WORDS = {"und", "nicht", "ist", "mit", "für", "auf", "eine", "werden", "oder", "auch"}
_FR_WORDS = {"est", "dans", "pour", "avec", "les", "des", "une", "pas", "sur", "plus"}
_ES_WORDS = {"para", "como", "está", "pero", "más", "con", "una", "por", "los", "las"}


def _detect_arabic_vs_persian(sample: str) -> str:
    fa_score = sum(3 for ch in sample if ch in _PERSIAN_CHARS) + sample.count("\u200c") * 3
    ar_score = sum(3 for ch in sample if ch in _ARABIC_CHARS)
    words = re.findall(r"[\u0600-\u06FF]+", sample)
    for w in words:
        if w in _PERSIAN_WORDS:
            fa_score += 2
        if w in _ARABIC_WORDS or w.startswith("ال"):
            ar_score += 2
    return "ar" if ar_score > fa_score else "fa"


def _detect_latin_language(sample: str) -> str:
    low = sample.lower()
    words = re.findall(r"[a-zA-ZÀ-ÿğüşöçıİ]+", low)
    if not words:
        return "en"
    scores = {
        "tr": sum(3 for c in sample if c in "ğĞşŞıİ") + sum(2 for w in words if w in _TR_WORDS),
        "de": sum(3 for c in sample if c in "ßäöüÄÖÜ") + sum(2 for w in words if w in _DE_WORDS),
        "fr": sum(2 for c in low if c in "çœæèêëàâùû") + sum(2 for w in words if w in _FR_WORDS),
        "es": sum(3 for c in low if c in "ñ¿¡áéíóú") + sum(2 for w in words if w in _ES_WORDS),
    }
    best_lang, best_score = max(scores.items(), key=lambda kv: kv[1])
    return best_lang if best_score >= 4 else "en"


def detect_anchor_language(text: str, default_lang: str = "en") -> str:
    """Detect dominant message language while ignoring embedded English code identifiers."""
    if not text or not text.strip():
        return default_lang

    prose = _TECH_TOKEN_RE.sub(" ", text)

    counts = {
        "arab_pers": 0,
        "cyrillic": 0,
        "cjk": 0,
        "kana": 0,
        "hangul": 0,
        "devanagari": 0,
        "latin": 0,
    }
    for ch in prose:
        cp = ord(ch)
        if 0x0600 <= cp <= 0x06FF or 0x0750 <= cp <= 0x077F or 0xFB50 <= cp <= 0xFDFF or 0xFE70 <= cp <= 0xFEFF:
            counts["arab_pers"] += 1
        elif 0x0400 <= cp <= 0x04FF:
            counts["cyrillic"] += 1
        elif 0x3040 <= cp <= 0x30FF:
            counts["kana"] += 1
        elif 0xAC00 <= cp <= 0xD7AF:
            counts["hangul"] += 1
        elif 0x4E00 <= cp <= 0x9FFF:
            counts["cjk"] += 1
        elif 0x0900 <= cp <= 0x097F:
            counts["devanagari"] += 1
        elif ch.isalpha():
            counts["latin"] += 1

    total = sum(counts.values())
    if total == 0:
        return default_lang

    if counts["kana"] > 0 and (counts["kana"] + counts["cjk"]) / total >= 0.2:
        return "ja"
    if counts["hangul"] / total >= 0.2:
        return "ko"
    if counts["cjk"] / total >= 0.2:
        return "zh"
    if counts["arab_pers"] / total >= 0.2:
        return _detect_arabic_vs_persian(prose)
    if counts["cyrillic"] / total >= 0.25:
        return "ru"
    if counts["devanagari"] / total >= 0.25:
        return "hi"
    if counts["latin"] > 0:
        return _detect_latin_language(prose)
    return default_lang


def resolve_voice(
    lang: str,
    requested_voice: str = "",
    config_voices: dict[str, str] | None = None,
) -> str:
    req = (requested_voice or "").strip() or os.environ.get("SAYBACK_VOICE", "").strip()
    if req and req.lower() != "auto":
        low = req.lower()
        if low in VOICE_ALIASES:
            return VOICE_ALIASES[low]
        if low in VOICE_CATALOG:
            return VOICE_CATALOG[low]["default"]
        if "Neural" in req or "-" in req:
            return req

    if config_voices and lang in config_voices:
        cand = config_voices[lang].strip()
        if cand:
            return VOICE_ALIASES.get(cand.lower(), cand)

    env_lang_voice = os.environ.get(f"SAYBACK_VOICE_{lang.upper()}", "").strip()
    if env_lang_voice:
        return VOICE_ALIASES.get(env_lang_voice.lower(), env_lang_voice)

    return VOICE_CATALOG.get(lang, VOICE_CATALOG["en"])["default"]
