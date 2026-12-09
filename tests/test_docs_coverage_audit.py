"""Public docs audit passes and docs/ holds only English user documentation."""

from src.docs_coverage_audit import audit, docs_layout_violations, failing
from src.tracing import implements_module

implements_module("COM-1775")


def test_docs_coverage_audit():
    tables = audit()
    assert "README.md" in tables and "docs/QUICKSTART.md" in tables
    assert failing(tables) == []


def test_docs_dir_user_docs_only_english():
    assert docs_layout_violations() == []


def test_docs_layout_rejects_working_note(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "x-audit.md").write_text("notes")
    (tmp_path / "docs" / "ru.md").write_text("\u041f\u0440\u0438\u0432\u0435\u0442")
    assert len(docs_layout_violations(tmp_path)) == 2
