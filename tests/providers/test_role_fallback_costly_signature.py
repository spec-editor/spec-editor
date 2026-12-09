"""A fallback to a costlier-than-cheapest record is an error event with a stable signature (COM-277)."""

from src.providers import role_llm
from tests.providers.test_role_without_profile_cheapest import _load


def test_role_fallback_costly_signature(monkeypatch, tmp_path):
    cfg = _load(
        tmp_path,
        local={
            "llm": {"default_provider": {"provider": "claude-code", "model": "opus"}}
        },
    )
    events = []
    monkeypatch.setattr(role_llm, "emit_op_event", lambda *a, **k: events.append(a))
    cfg.resolve("qa")
    costly = [e for e in events if e[0] == role_llm.COSTLY_FALLBACK_KIND]
    assert len(costly) == 1
    _, level, signature, payload = costly[0][:4]
    assert level == "error" and signature == role_llm.COSTLY_FALLBACK_SIGNATURE
    assert payload["role_fallback_strong_calls"] == 1 and payload["norm"] == 0


def test_role_fallback_cheapest_emits_no_costly_signature(monkeypatch, tmp_path):
    events = []
    monkeypatch.setattr(role_llm, "emit_op_event", lambda *a, **k: events.append(a))
    _load(tmp_path).resolve("qa")
    assert not [e for e in events if e[0] == role_llm.COSTLY_FALLBACK_KIND]
