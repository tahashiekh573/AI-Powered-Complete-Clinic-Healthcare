"""Provider adapters are tested with a fake HTTP/SMTP layer: no real messages are sent."""
import smtplib

import httpx

from app.core.config import settings
from app.services import messaging


class FakeResp:
    def __init__(self, status, data):
        self.status_code, self._d = status, data
        self.headers = {"content-type": "application/json"}
        self.text = str(data)

    def json(self):
        return self._d


def _meta(monkeypatch, template=""):
    monkeypatch.setattr(settings, "WHATSAPP_PROVIDER", "meta")
    monkeypatch.setattr(settings, "META_WA_ACCESS_TOKEN", "test-token")
    monkeypatch.setattr(settings, "META_WA_PHONE_NUMBER_ID", "1234567890")
    monkeypatch.setattr(settings, "META_WA_TEMPLATE_NAME", template)


def test_meta_whatsapp_text_and_number_normalisation(monkeypatch):
    _meta(monkeypatch)
    seen = {}

    def fake_post(url, json=None, headers=None, timeout=None):
        seen.update(url=url, json=json, headers=headers)
        return FakeResp(200, {"messages": [{"id": "wamid.TEST"}]})

    monkeypatch.setattr(httpx, "post", fake_post)
    r = messaging.send_whatsapp("0300 1234567", "Hello\nworld")
    assert r.ok and r.provider_id == "wamid.TEST"
    assert seen["json"]["to"] == "923001234567" and seen["json"]["type"] == "text"
    assert "graph.facebook.com" in seen["url"] and seen["headers"]["Authorization"] == "Bearer test-token"


def test_meta_whatsapp_template_strips_newlines(monkeypatch):
    _meta(monkeypatch, template="clinic_update")
    seen = {}
    monkeypatch.setattr(httpx, "post", lambda url, json=None, headers=None, timeout=None: seen.update(json=json) or FakeResp(200, {"messages": [{"id": "x"}]}))
    assert messaging.send_whatsapp("+92 321 7654321", "Line one\n\nLine   two").ok
    tpl = seen["json"]["template"]
    assert tpl["name"] == "clinic_update" and "\n" not in tpl["components"][0]["parameters"][0]["text"]


def test_meta_whatsapp_error_is_reported_not_faked(monkeypatch):
    _meta(monkeypatch)
    monkeypatch.setattr(httpx, "post", lambda *a, **k: FakeResp(400, {"error": {"code": 131047, "message": "Re-engagement message"}}))
    r = messaging.send_whatsapp("03001234567", "hi")
    assert not r.ok and "131047" in r.error and "META_WA_TEMPLATE_NAME" in r.error


def test_whatsapp_not_configured(monkeypatch):
    monkeypatch.setattr(settings, "WHATSAPP_PROVIDER", "meta")
    monkeypatch.setattr(settings, "META_WA_ACCESS_TOKEN", "")
    r = messaging.send_whatsapp("03001234567", "hi")
    assert r.not_configured and "META_WA_ACCESS_TOKEN" in r.error


def test_gmail_bad_password_gives_clear_message(monkeypatch):
    monkeypatch.setattr(settings, "SMTP_HOST", "smtp.gmail.com")
    monkeypatch.setattr(settings, "SMTP_FROM", "clinic@gmail.com")
    monkeypatch.setattr(settings, "SMTP_USER", "clinic@gmail.com")
    monkeypatch.setattr(settings, "SMTP_PASSWORD", "abcd efgh ijkl mnop")

    class FakeSMTP:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def ehlo(self): pass
        def starttls(self, **k): pass
        def auth_login(self, challenge=None): return ""
        def auth(self, mech, fn, initial_response_ok=True):
            assert self.password == "abcdefghijklmnop"  # spaces removed
            raise smtplib.SMTPAuthenticationError(535, b"Username and Password not accepted")

    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    r = messaging.send_email("x@y.com", "s", "b")
    assert not r.ok and "535" in r.error and "App Password" in r.error
