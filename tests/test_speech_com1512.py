"""COM-1512 speech recognizer selection and 503 route answer."""

from src.speech import resolve_speech_recognizer, serve_speech, speech_ui_state
from src.tracing import implements_module

implements_module("COM-1512")


def test_speech_recognizer_off(tmp_path):
    (tmp_path / "local.yaml").write_text("speech:\n  recognizer: off\n")
    rec = resolve_speech_recognizer(tmp_path)
    assert rec == "off"
    assert speech_ui_state(rec)["microphone"] is False
    assert speech_ui_state(rec)["text_input"] is True


def test_speech_503_no_model(tmp_path):
    (tmp_path / "local.yaml").write_text("speech:\n  recognizer: local\n")
    rec = resolve_speech_recognizer(tmp_path)
    assert rec == "local"
    status, body = serve_speech(b"x", rec, model_installed=False, service_running=False)
    assert status == 503 and "model" in body["reason"]
    ui = speech_ui_state(rec, status, body)
    assert ui["notice"] == body["reason"] and ui["text_input"] is True
    status, body = serve_speech(b"x", rec, model_installed=True, service_running=False)
    assert status == 503 and "not running" in body["reason"]


def test_speech_service_lifecycle(tmp_path):
    import sys

    from src.speech import SpeechService

    model = tmp_path / "m.bin"
    svc = SpeechService(
        [sys.executable, "-c", "import time; time.sleep(30)"], model, "local"
    )
    assert svc.start() is False and not svc.running
    model.write_text("x")
    assert svc.start() and svc.running
    svc.stop()
    assert not svc.running


def test_speech_cloud_key():
    from src.speech import proxy_cloud_speech

    class S:
        def __init__(self, v):
            self.v = v

        def get_secret(self, k):
            return self.v

    cfg = {"provider": "p", "endpoint": "http://x", "key_secret": "K"}
    assert proxy_cloud_speech(b"a", cfg, S(None))[0] == 503
    seen = {}

    def post(url, audio, key):
        seen["key"] = key
        return "hi"

    st, body = proxy_cloud_speech(b"a", cfg, S("sekret"), post=post)
    assert st == 200 and body == {"text": "hi"} and seen["key"] == "sekret"
    assert "sekret" not in str(
        proxy_cloud_speech(b"a", cfg, S("sekret"), post=lambda *a: 1 / 0)
    )


def test_speech_http_paid_only_gate(monkeypatch):
    from src.mcp.server_http import _has_plugin_feature

    class _OssPlugin:
        def capabilities(self):
            return {"name": "atlas", "features": ["atlas"]}

    class _PaidPlugin:
        def capabilities(self):
            return {"name": "paid", "features": ["tablet-ui", "voice-input"]}

    monkeypatch.setattr("src.hooks.get_plugins", lambda: [_OssPlugin()])
    assert _has_plugin_feature("voice-input") is False
    assert _has_plugin_feature("tablet-ui") is False

    monkeypatch.setattr("src.hooks.get_plugins", lambda: [_OssPlugin(), _PaidPlugin()])
    assert _has_plugin_feature("voice-input") is True
    assert _has_plugin_feature("tablet-ui") is True
