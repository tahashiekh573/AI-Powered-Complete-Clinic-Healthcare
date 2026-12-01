"""Natural text-to-speech for Taha Bot using Gemini TTS (same GEMINI_API_KEY as the assistant).

Gemini returns 24 kHz 16-bit mono PCM (or WAV on newer models); we always hand the browser a WAV file.
"""
import base64
import hashlib
import io
import logging
import re
import wave
from collections import OrderedDict

import httpx
from fastapi import HTTPException

from app.core.config import settings

log = logging.getLogger("tcms.tts")
_cache: "OrderedDict[str, bytes]" = OrderedDict()
CACHE_SIZE = 64

ROMAN_URDU_HINTS = {"hai", "hain", "aap", "ap", "kya", "mein", "main", "ki", "ka", "ke", "ko", "aaj", "kar", "karein", "nahi", "nahin",
                    "kitne", "kitni", "mareez", "shukriya", "liye", "yeh", "ye", "woh", "wo", "abhi", "sakte", "tafseel", "kul", "jin", "se"}


def language_of(text: str) -> str:
    if re.search(r"[؀-ۿ]", text):
        return "urdu"
    words = re.findall(r"[a-zA-Z]+", text.lower())
    hits = sum(1 for w in words if w in ROMAN_URDU_HINTS)
    return "roman_urdu" if words and hits >= max(2, len(words) // 8) else "english"


def clean_for_speech(text: str, max_chars: int = 320) -> str:
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    t = re.sub(r"^\s*\|.*\|\s*$", "", t, flags=re.M)  # drop markdown tables
    t = re.sub(r"[*_#`>|]", "", t)
    t = re.sub(r"^\s*[-•]\s+", "", t, flags=re.M)
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) <= max_chars:
        return t
    cut = t[:max_chars]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "), cut.rfind("۔"))
    return cut[: end + 1] if end > 80 else cut.rsplit(" ", 1)[0] + "."


def _style(lang: str) -> str:
    if lang == "roman_urdu":
        return ("Read the following Roman Urdu text aloud in natural, fluent Pakistani Urdu pronunciation, "
                "with a warm, friendly and clear voice at a calm pace:")
    if lang == "urdu":
        return "Read the following Urdu text aloud fluently, in a warm, friendly and clear voice at a calm pace:"
    return "Say the following in a warm, friendly, clear and professional voice at a natural pace:"


def _to_wav(data: bytes, mime: str) -> bytes:
    if data[:4] == b"RIFF":
        return data
    rate = int(m.group(1)) if (m := re.search(r"rate=(\d+)", mime)) else 24000
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(data)
    return buf.getvalue()


def tts_available() -> bool:
    return bool(settings.GEMINI_API_KEY)


def synthesize(text: str) -> bytes:
    if not tts_available():
        raise HTTPException(503, "Natural voice needs GEMINI_API_KEY on the server.")
    spoken = clean_for_speech(text)
    if not spoken:
        raise HTTPException(422, "Nothing to say.")
    lang = language_of(spoken)
    key = hashlib.sha256(f"{settings.GEMINI_TTS_VOICE}|{lang}|{spoken}".encode()).hexdigest()
    if key in _cache:
        _cache.move_to_end(key)
        return _cache[key]
    body = {
        "contents": [{"parts": [{"text": f"{_style(lang)}\n\n{spoken}"}]}],
        "generationConfig": {"responseModalities": ["AUDIO"],
                             "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": settings.GEMINI_TTS_VOICE}}}},
    }
    models = [settings.GEMINI_TTS_MODEL] + [m.strip() for m in settings.GEMINI_TTS_FALLBACK_MODELS.split(",") if m.strip()]
    last = ""
    for model in dict.fromkeys(models):
        try:
            r = httpx.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                           params={"key": settings.GEMINI_API_KEY}, json=body, timeout=25)
        except httpx.HTTPError as exc:
            last = type(exc).__name__
            continue
        if r.status_code != 200:
            last = f"{model}: HTTP {r.status_code}"
            log.info("TTS model %s failed (%s); trying next", model, r.status_code)
            continue
        try:
            part = r.json()["candidates"][0]["content"]["parts"][0]["inlineData"]
            wav = _to_wav(base64.b64decode(part["data"]), part.get("mimeType", ""))
        except (KeyError, IndexError, ValueError):
            last = f"{model}: no audio in response"
            continue
        _cache[key] = wav
        if len(_cache) > CACHE_SIZE:
            _cache.popitem(last=False)
        return wav
    raise HTTPException(503, f"The voice service is busy right now ({last}). Showing text only.")
