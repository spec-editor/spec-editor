"""The Planka iframe-proxy token must never be hardcoded (a JWT used to live
in ``src/mcp/server.py`` and was published). It is resolved from the
environment or the project's ``local.yaml`` — regression tests."""

from pathlib import Path

from src.mcp.server import _planka_token


def test_env_wins(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("SPEC_EDITOR_PLANKA_TOKEN", "env-token")
    (tmp_path / "local.yaml").write_text(
        "channels:\n  - type: plankanban\n    config:\n      token: file-token\n",
        encoding="utf-8",
    )
    assert _planka_token(tmp_path) == "env-token"


def test_local_yaml_fallback(monkeypatch, tmp_path: Path):
    monkeypatch.delenv("SPEC_EDITOR_PLANKA_TOKEN", raising=False)
    (tmp_path / "local.yaml").write_text(
        "channels:\n  - type: trello\n    config:\n      token: other\n  - type: plankanban\n    config:\n      token: file-token\n",
        encoding="utf-8",
    )
    assert _planka_token(tmp_path) == "file-token"


def test_none_when_unconfigured(monkeypatch, tmp_path: Path):
    monkeypatch.delenv("SPEC_EDITOR_PLANKA_TOKEN", raising=False)
    assert _planka_token(tmp_path) is None
    assert _planka_token(None) is None


def test_no_hardcoded_jwt_in_source():
    src = Path(__file__).resolve().parent.parent / "src" / "mcp" / "server.py"
    assert 'PLANKA_TOKEN = "' not in src.read_text(encoding="utf-8")
    assert "eyJhbGciOi" not in src.read_text(encoding="utf-8")
