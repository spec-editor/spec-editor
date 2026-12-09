from pathlib import Path

from src.code_index.markers import resolve_code_repos


def test_resolve_code_repos_declared(tmp_path: Path):
    (tmp_path / "svc").mkdir()
    (tmp_path / "local.yaml").write_text(
        "code:\n  repos:\n    - root: svc\n", encoding="utf-8"
    )
    assert resolve_code_repos(tmp_path) == [(tmp_path / "svc").resolve()]


def test_resolve_code_repos_default_project_root(tmp_path: Path):
    assert resolve_code_repos(tmp_path) == [tmp_path.resolve()]
