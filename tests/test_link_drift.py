"""Tests for validate_links --strict drift detection (COM-561)."""

import json
from pathlib import Path

from src.link_drift import validate_links
from src.tracing import verifies


def _setup_project(tmp_path: Path, *, with_element: bool, with_function: bool) -> Path:
    aspects_dir = tmp_path / "aspects" / "modules"
    aspects_dir.mkdir(parents=True)
    if with_element:
        (aspects_dir / "COM-900.md").write_text(
            "---\nid: COM-900\n---\ncontent\n", encoding="utf-8"
        )

    src_dir = tmp_path / "src"
    src_dir.mkdir()
    if with_function:
        (src_dir / "thing.py").write_text(
            '@implements("COM-900.do_thing")\ndef do_thing():\n    pass\n',
            encoding="utf-8",
        )
    else:
        (src_dir / "thing.py").write_text("x = 1\n", encoding="utf-8")

    return tmp_path


def test_validate_links_strict_drift_missing_function(tmp_path: Path):
    project = _setup_project(tmp_path, with_element=True, with_function=True)

    # First run: records the snapshot, no drift yet.
    first = validate_links(repo_root=project, strict=True)
    assert first.cases == []
    assert first.exit_code == 0

    # The tagged function disappears from the code.
    (project / "src" / "thing.py").write_text("x = 1\n", encoding="utf-8")

    strict_report = validate_links(repo_root=project, strict=True)
    assert any(c.reason == "missing_function" for c in strict_report.cases)
    assert strict_report.exit_code != 0

    # Restore the snapshot state to re-check soft mode with the same drift.
    (project / ".spec-editor" / "implements_snapshot.json").write_text(
        json.dumps({"COM-900.do_thing": "do_thing"}), encoding="utf-8"
    )
    soft_report = validate_links(repo_root=project, strict=False)
    assert any(c.reason == "missing_function" for c in soft_report.cases)
    assert soft_report.exit_code == 0


def test_validate_links_strict_drift_deleted_element(tmp_path: Path):
    project = _setup_project(tmp_path, with_element=True, with_function=True)
    validate_links(repo_root=project, strict=True)

    (project / "aspects" / "modules" / "COM-900.md").unlink()

    strict_report = validate_links(repo_root=project, strict=True)
    assert any(c.reason == "deleted_element" for c in strict_report.cases)
    assert strict_report.exit_code != 0

    soft_report = validate_links(repo_root=project, strict=False)
    assert any(c.reason == "deleted_element" for c in soft_report.cases)
    assert soft_report.exit_code == 0


def test_validate_links_code_roots_app_scripts(tmp_path: Path):
    for d in ("app", "scripts", "node_modules/x"):
        (tmp_path / d).mkdir(parents=True)
    (tmp_path / "app" / "a.py").write_text(
        '@implements("COM-900.a")\ndef a():\n    pass\n'
    )
    (tmp_path / "scripts" / "b.py").write_text(
        "# @implements COM-900.b\ndef b():\n    pass\n"
    )
    (tmp_path / "node_modules/x/c.py").write_text(
        '@implements("COM-900.c")\ndef c():\n    pass\n'
    )
    validate_links(repo_root=tmp_path)
    snap = json.loads(
        (tmp_path / ".spec-editor" / "implements_snapshot.json").read_text()
    )
    assert snap == {"COM-900.a": "a", "COM-900.b": "b"}


def test_validate_links_no_markers_found(tmp_path: Path):
    report = validate_links(repo_root=tmp_path, strict=True)
    assert [c.reason for c in report.cases] == ["no_markers_found"]
    assert str(tmp_path.resolve()) in report.cases[0].detail
    assert report.exit_code == 1


@verifies(
    "COM-2245.scan_implements_markers",
    note="a marker binds only from a comment or docstring.",
)
def test_marker_in_string_or_data_value(tmp_path: Path):
    """"""
    from src.link_drift import scan_implements_markers

    mark = "@impl" + "ements"
    (tmp_path / "caption.ts").write_text(
        f'await present("Code panel: files that {mark} REQ-003", code);\n'
        f"function shot() {{}}\n",
        encoding="utf-8",
    )
    (tmp_path / "caption.yaml").write_text(
        f'steps:\n  - caption: "Code panel: the files that {mark} REQ-003"\n'
        f"  - note: plain {mark} REQ-003\n",
        encoding="utf-8",
    )
    assert scan_implements_markers(tmp_path, project_root=tmp_path) == {}

    (tmp_path / "caption.ts").write_text(
        f"// {mark} REQ-003\nfunction shot() {{}}\n", encoding="utf-8"
    )
    (tmp_path / "caption.yaml").write_text(
        f"# {mark} REQ-004\nsteps: []\n", encoding="utf-8"
    )
    (tmp_path / "doc.py").write_text(
        f'def f():\n    """Doc.\n\n    {mark} REQ-005\n    """\n', encoding="utf-8"
    )
    found = scan_implements_markers(tmp_path, project_root=tmp_path)
    assert found["REQ-003"] == "shot"
    assert found["REQ-005"] == "f"


@verifies(
    "COM-2245.scan_implements_markers",
    note="the caption is the same in the spec and the narration, and neither file binds.",
)
def test_screencast_caption_identical(tmp_path: Path):
    """"""
    import re
    import shutil

    from src.link_drift import scan_implements_markers

    root = Path(__file__).resolve().parent.parent / "packages" / "e2e"
    spec = root / "demos" / "main-path.spec.ts"
    narration = root / "narration" / "main-path.yaml"
    caption = "Code panel: the files that @impl" + "ements REQ-003"

    spec_caps = re.findall(r'present\(\s*"([^"]*)"', spec.read_text(encoding="utf-8"))
    yaml_caps = re.findall(
        r'caption:\s*"([^"]*)"', narration.read_text(encoding="utf-8")
    )
    assert caption in spec_caps
    assert caption in yaml_caps

    for src in (spec, narration):
        shutil.copy(src, tmp_path / src.name)
    assert "REQ-003" not in scan_implements_markers(tmp_path, project_root=tmp_path)
