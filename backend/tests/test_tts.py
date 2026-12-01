"""Gemini TTS adapter: language detection, text cleanup, WAV output and graceful fallback (no real API calls)."""
import base64

import httpx

from app.core.config import settings
from app.services import tts
from tests.conftest import register


def test_language_detection():
    assert tts.language_of("There are 43 appointments today.") == "english"
    assert tts.language_of("Aaj clinic mein kul 43 appointments hain, aur 4 mareez intezar kar rahe hain.") == "roman_urdu"
    assert tts.language_of("آج کلینک میں کل 43 اپوائنٹمنٹس ہیں۔") == "urdu"


def test_clean_for_speech_strips_markdown_and_tables():
    out = tts.clean_for_speech("**Total:** 43\n| A | B |\n|---|---|\n| 1 | 2 |\n- item one\n[Open](/x)")
    assert "|" not in out and "*" not in out and "Open" in out and "item one" in out


def test_speak_returns_wav_and_falls_back(client, monkeypatch):
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "test-key")
    calls = []
    pcm = b"\x00\x01" * 2400

    class R:
        def __init__(self, code, data=None):
            self.status_code, self._d = code, data or {}

        def json(self):
            return self._d

    def fake_post(url, params=None, json=None, timeout=None):
        calls.append(url)
        if len(calls) == 1:
            return R(503)  # first model busy -> fallback
        return R(200, {"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "audio/L16;rate=24000",
                                                                              "data": base64.b64encode(pcm).decode()}}]}}]})

    monkeypatch.setattr(httpx, "post", fake_post)
    tts._cache.clear()
    h, _ = register(client)
    r = client.post("/api/ai/speak", headers=h, json={"text": "Aaj kitne appointments hain?"})
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav" and r.content[:4] == b"RIFF"
    assert len(calls) == 2
    # cached: no new API call
    client.post("/api/ai/speak", headers=h, json={"text": "Aaj kitne appointments hain?"})
    assert len(calls) == 2


def test_speak_without_key_is_503(client, monkeypatch):
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "")
    h, _ = register(client)
    assert client.post("/api/ai/speak", headers=h, json={"text": "hi"}).status_code == 503
