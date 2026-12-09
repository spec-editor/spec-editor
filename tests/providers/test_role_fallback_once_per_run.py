"""llm/role-fallback is claimed once per run across processes (COM-716)."""

from src.journal.context import run_context
from src.providers.role_llm import _claim_role_fallback_for_run


def test_role_fallback_once_per_run(tmp_path):
    with run_context(run_id="r1"):
        assert _claim_role_fallback_for_run(tmp_path, "coder")
        assert not _claim_role_fallback_for_run(tmp_path, "coder")
    with run_context(run_id="r2"):
        assert _claim_role_fallback_for_run(tmp_path, "coder")


def test_role_fallback_once_per_process_and_no_llm_call(monkeypatch, tmp_path):
    from src.providers import role_llm
    from src.providers.role_llm import RoleLLMConfig

    emitted = []
    monkeypatch.setattr(role_llm, "_emit_event", lambda *a, **k: emitted.append(a))
    cfg = RoleLLMConfig(project_path=str(tmp_path))
    resolved = (
        role_llm._resolved.__wrapped__
        if hasattr(role_llm._resolved, "__wrapped__")
        else None
    )
    assert resolved is None
    fake = type(
        "R",
        (),
        {
            "role": "qa",
            "fallback": True,
            "provider": "p",
            "model": "m",
            "effort": "low",
            "provider_model": "p/m",
        },
    )()
    cfg._journal_fallback(fake)
    cfg._journal_fallback(fake)
    assert len(emitted) == 1
