"""Tests for evaluate_documentation_against_code."""

from __future__ import annotations

from pathlib import Path

from src.export.doc_quality import evaluate_documentation_against_code
from src.export.formatters import Jinja2Formatter, MarkdownFormatter
from src.export.pipeline import ExportData, ExportElement, ExportSection
from src.export.publish_snapshot import export_publish_snapshot
from src.tracing import verifies


def _build_fixture_repo(repo: Path) -> Path:
    pkg = repo / "sample_pkg"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "billing.py").write_text(
        "def compute_invoice(amount: int) -> int:\n"
        "    return amount\n\n"
        "def undocumented_tax(amount: int) -> int:\n"
        "    return amount\n",
        encoding="utf-8",
    )
    (pkg / "audit.py").write_text(
        "def record_event(name: str) -> None:\n    return None\n",
        encoding="utf-8",
    )

    # Ignored directories must not appear in missing or right findings.
    for ignored_rel in (
        ".git/hooks/git_hook.py",
        ".venv/lib/site_dep.py",
        "__pycache__/cached_mod.py",
        "node_modules/external_pkg/index.js",
        "dist/bundle.js",
    ):
        target = repo / ignored_rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("def ignored_symbol():\n    pass\n", encoding="utf-8")

    return repo


@verifies("REQ-520")
def test_evaluate_generated_docs_against_code(tmp_path: Path):
    repo = _build_fixture_repo(tmp_path / "repo")
    export_data = ExportData(
        doc_title="Sample SRS",
        sections=[
            ExportSection(
                number="1",
                title="Billing",
                elements=[
                    ExportElement(
                        id="COM-100",
                        title="Invoice calculation",
                        content=(
                            "Implemented by `compute_invoice` in "
                            "`sample_pkg/billing.py:1` and module `sample_pkg.billing`. "
                            "Stale reference to `sample_pkg/removed.py`, "
                            "`ghost_function()`, and wrong_symbol (sample_pkg/billing.py:2)."
                        ),
                    )
                ],
            )
        ],
    )

    md_doc = MarkdownFormatter().format(export_data)
    md_path = tmp_path / "srs.md"
    md_path.write_text(md_doc, encoding="utf-8")

    html_template = Path(__file__).resolve().parent.parent / "data" / "srs_style.j2"
    html_doc = Jinja2Formatter().format(
        export_data, config={"template": str(html_template)}
    )
    html_path = tmp_path / "srs.html"
    html_path.write_text(html_doc, encoding="utf-8")

    report_md = evaluate_documentation_against_code(md_doc, repo)
    report_md_path = evaluate_documentation_against_code(md_path, repo)
    report_html = evaluate_documentation_against_code(html_doc, repo)
    report_html_path = evaluate_documentation_against_code(html_path, repo)

    assert report_md == report_md_path
    assert report_html == report_html_path
    assert report_md == report_html

    assert report_md["counts"] == {
        "right": len(report_md["right"]),
        "wrong": len(report_md["wrong"]),
        "missing": len(report_md["missing"]),
    }

    right_pairs = {(item["kind"], item["name"]) for item in report_md["right"]}
    wrong_pairs = {(item["kind"], item["name"]) for item in report_md["wrong"]}
    missing_pairs = {(item["kind"], item["name"]) for item in report_md["missing"]}

    assert ("file", "sample_pkg/billing.py") in right_pairs
    assert ("module", "sample_pkg.billing") in right_pairs
    assert ("symbol", "compute_invoice") in right_pairs

    assert ("file", "sample_pkg/removed.py") in wrong_pairs
    assert ("symbol", "ghost_function") in wrong_pairs
    assert ("symbol", "wrong_symbol") in wrong_pairs

    assert ("file", "sample_pkg/audit.py") in missing_pairs
    assert ("symbol", "undocumented_tax") in missing_pairs
    assert ("symbol", "record_event") in missing_pairs

    all_paths = " ".join(
        str(item.get("path") or "") + " " + item["name"]
        for bucket in ("right", "wrong", "missing")
        for item in report_md[bucket]
    )
    for ignored in (
        ".git",
        ".venv",
        "__pycache__",
        "node_modules",
        "dist",
        "ignored_symbol",
    ):
        assert ignored not in all_paths

    # Verify repeated evaluation is strictly deterministic.
    assert report_md == evaluate_documentation_against_code(md_doc, repo)


@verifies("REQ-520")
def test_evaluate_snapshot_dict_against_code(tmp_path: Path):
    repo = _build_fixture_repo(tmp_path / "repo")
    project_dir = tmp_path / "project"
    elem_dir = project_dir / "aspects" / "modules"
    elem_dir.mkdir(parents=True)
    (project_dir / "methodology.yaml").write_text(
        "name: sample\nversion: '1.0'\n", encoding="utf-8"
    )
    (elem_dir / "COM-100.md").write_text(
        "---\nid: COM-100\ntitle: Billing\nstatus: reviewed\n---\n\n"
        "See compute_invoice (sample_pkg/billing.py:1) and `sample_pkg/missing_file.py`.\n"
        "Also calls `nonexistent_helper()` and references `sample_pkg.no_such_mod`.\n",
        encoding="utf-8",
    )

    snapshot = export_publish_snapshot(
        project_dir, "https://example.com/sample-org/sample-repo"
    )
    report = evaluate_documentation_against_code(snapshot, repo)
    report_again = evaluate_documentation_against_code(snapshot, repo)

    assert report == report_again
    assert report["counts"] == {
        "right": len(report["right"]),
        "wrong": len(report["wrong"]),
        "missing": len(report["missing"]),
    }

    right_pairs = {(item["kind"], item["name"]) for item in report["right"]}
    wrong_pairs = {(item["kind"], item["name"]) for item in report["wrong"]}
    missing_pairs = {(item["kind"], item["name"]) for item in report["missing"]}

    assert ("file", "sample_pkg/billing.py") in right_pairs
    assert ("symbol", "compute_invoice") in right_pairs

    assert ("file", "sample_pkg/missing_file.py") in wrong_pairs
    assert ("symbol", "nonexistent_helper") in wrong_pairs
    assert ("module", "sample_pkg.no_such_mod") in wrong_pairs

    assert ("file", "sample_pkg/audit.py") in missing_pairs
    assert ("symbol", "undocumented_tax") in missing_pairs
    assert ("symbol", "record_event") in missing_pairs

    # Snapshot metadata paths like aspects/modules/COM-100.md must not be reported as wrong.
    wrong_names = {item["name"] for item in report["wrong"]}
    assert not any(name.startswith("aspects/") for name in wrong_names)

    # Ignored directories must never leak into findings.
    all_names = " ".join(
        item["name"]
        for bucket in ("right", "wrong", "missing")
        for item in report[bucket]
    )
    assert "site_dep.py" not in all_names
    assert "cached_mod.py" not in all_names
    assert "external_pkg" not in all_names
