"""Unit tests for `spec-editor migrate markers` (COM-2554)."""

from pathlib import Path
from threading import get_ident

import pytest

from src.code_index.migrate_markers import migrate_markers, rewrite_markers
from src.tracing import drain_op_events, verifies

_SOURCE = (
    'def run():\n    """Do it.\n\n    @implements COM-546 - keeps the order\n    """\n'
)


def _tree(tmp_path: Path) -> dict[str, Path]:
    files = {
        "src/a.py": tmp_path / "src/a.py",
        "plugins/example/src/b.py": tmp_path / "plugins/example/src/b.py",
        "tests/test_c.py": tmp_path / "tests/test_c.py",
        "other/d.py": tmp_path / "other/d.py",
    }
    for path in files.values():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_SOURCE)
    return files


@pytest.mark.parametrize("with_model", [False, True])
@verifies("COM-2554.migrate_markers")
def test_dry_run_lists_rewrites_and_writes_nothing(tmp_path, with_model, monkeypatch):
    from src import tracing

    root = tmp_path / "code"
    files = _tree(root)
    if with_model:
        model = root / "aspects/modules/COM-546.md"
        model.parent.mkdir(parents=True)
        model.write_text("---\nid: COM-546\nderived_from: [SRC-1]\n---\n")

    def snapshot():
        return {
            path.relative_to(root): (path.read_bytes(), path.stat().st_mtime_ns)
            for path in root.rglob("*")
            if path.is_file()
        }

    drain_op_events()
    before = snapshot()
    caller = get_ident()
    emitted = []
    emit_event = tracing.emit_op_event

    def record_event(*args, **kwargs):
        if get_ident() == caller:
            emitted.append((args, kwargs))
        return emit_event(*args, **kwargs)

    monkeypatch.setattr(tracing, "emit_op_event", record_event)
    lines: list[str] = []
    changed = migrate_markers(root, dry_run=True, emit=lines.append)
    drain_op_events()
    assert changed == ["plugins/example/src/b.py", "src/a.py", "tests/test_c.py"]
    assert lines == [f"WOULD {rel}" for rel in changed]
    assert all(path.read_text() == _SOURCE for path in files.values())
    assert snapshot() == before
    assert emitted == []


@verifies("COM-2554.migrate_markers", "REQ-010")
def test_model_resolver_preserves_derived_ids_without_storage(tmp_path):
    from src.code_index.migrate_markers import _model_resolver

    model = tmp_path / "aspects/modules/COM-546.md"
    model.parent.mkdir(parents=True)
    model.write_text("---\nid: COM-546\nderived_from: [SRC-1]\n---\n")
    resolve = _model_resolver(tmp_path)
    assert resolve("SRC-1") == ["COM-546"]
    assert resolve("COM-546.run") == ["COM-546.run"]
    assert resolve("COM-999999") == []


@verifies("COM-2554", "REQ-010")
def test_marker_absent_from_model_becomes_prose_and_keeps_behaviour():
    source = (
        "def run():\n"
        '    """@implements COM-999999 -- original remark"""\n'
        "    return 42\n"
    )
    rewritten = rewrite_markers(source, "src/a.py", resolve=lambda _: [])
    assert "@implements" not in rewritten
    assert "not in model: COM-999999 -- original remark" in rewritten
    namespace = {}
    exec(rewritten, namespace)
    assert namespace["run"]() == 42
    assert rewrite_markers(rewritten, "src/a.py", resolve=lambda _: []) == rewritten


@verifies("COM-2554.migrate_markers")
def test_apply_rewrites_three_roots_and_second_run_finds_nothing(tmp_path):
    files = _tree(tmp_path)
    changed = migrate_markers(tmp_path, emit=lambda _: None, verify=lambda _: None)
    assert changed == ["plugins/example/src/b.py", "src/a.py", "tests/test_c.py"]
    assert "@implements COM-546" not in files["src/a.py"].read_text()
    assert "@implements(" in files["src/a.py"].read_text()
    assert "@verifies(" in files["tests/test_c.py"].read_text()
    assert files["other/d.py"].read_text() == _SOURCE
    assert migrate_markers(tmp_path, dry_run=True, emit=lambda _: None) == []
    assert migrate_markers(tmp_path, emit=lambda _: None, verify=lambda _: None) == []


@verifies("COM-2554")
def test_trailing_comment_moves_into_note():
    rewritten = rewrite_markers(_SOURCE, "src/a.py")
    assert "@implements('COM-546', note='keeps the order')" in rewritten
    assert "from src.tracing import implements" in rewritten
    assert rewrite_markers(rewritten, "src/a.py") == rewritten


@verifies("COM-2554.migrate_markers", "REQ-010")
def test_migrate_markers_open_handle_and_rerun(tmp_path, monkeypatch):
    import src.code_index.migrate_markers as migration

    path = tmp_path / "src/a.py"
    path.parent.mkdir()
    path.write_text(_SOURCE)
    events = []
    monkeypatch.setattr(migration, "emit_op_event", lambda *a, **k: events.append(k))
    with path.open() as held:
        assert migrate_markers(tmp_path, emit=lambda _: None) == ["src/a.py"]
        migrated = path.read_bytes()
        stamp = path.stat().st_mtime_ns
        assert held.read() == _SOURCE
        assert b"@implements(" in migrated
        assert len(events) == 1
        for dry_run in (True, False):
            assert migrate_markers(tmp_path, dry_run=dry_run, emit=lambda _: None) == []
        assert path.read_bytes() == migrated
        assert path.stat().st_mtime_ns == stamp
        assert len(events) == 1


@pytest.mark.parametrize("change", ["edit", "delete", "symlink"])
@verifies("COM-2554.migrate_markers")
def test_migrate_markers_preserves_concurrent_changes(tmp_path, monkeypatch, change):
    import src.code_index.migrate_markers as migration

    package = tmp_path / "src/package"
    package.mkdir(parents=True)
    first = package / "a.py"
    changed = package / "z.py"
    first.write_text(_SOURCE)
    changed.write_text(_SOURCE)
    outside = tmp_path / "outside.py"
    outside.write_text(_SOURCE)
    events = []
    monkeypatch.setattr(migration, "emit_op_event", lambda *a, **k: events.append(k))

    def verify(copy):
        assert "@implements(" in (copy / "src/package/z.py").read_text()
        if change == "edit":
            changed.write_text(_SOURCE + "value = 42\n")
        else:
            changed.unlink()
            if change == "symlink":
                changed.symlink_to(outside)

    with pytest.raises(ValueError, match="src/package/z.py changed during migration"):
        migrate_markers(tmp_path, emit=lambda _: None, verify=verify)
    assert first.read_text() == _SOURCE
    assert outside.read_text() == _SOURCE
    assert events == []
    if change == "edit":
        assert changed.read_text() == _SOURCE + "value = 42\n"
        assert migrate_markers(tmp_path, emit=lambda _: None) == [
            "src/package/a.py",
            "src/package/z.py",
        ]
        assert changed.read_text().endswith("value = 42\n")
    elif change == "delete":
        assert not changed.exists()
    else:
        assert changed.is_symlink()
