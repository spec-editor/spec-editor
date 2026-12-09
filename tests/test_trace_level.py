"""Tests for trace detail level inheritance down the model tree (COM-548)."""

from src.tracing import resolve_trace_level, verifies


def _write_element(aspects_dir, element_id, parent=None, trace=None):
    lines = ["---", f"id: {element_id}", "aspect: modules"]
    if parent is not None:
        lines.append(f"parent: {parent}")
    if trace is not None:
        lines.append(f"trace: {trace}")
    lines += ["---", ""]
    (aspects_dir / f"{element_id}.md").write_text("\n".join(lines))


def test_trace_level_inheritance(tmp_path, monkeypatch):
    aspects_dir = tmp_path / "aspects" / "modules"
    aspects_dir.mkdir(parents=True)
    _write_element(aspects_dir, "MOD-100", trace="summary")
    _write_element(aspects_dir, "COM-100", parent="MOD-100")
    _write_element(aspects_dir, "COM-101", parent="COM-100", trace="full")

    monkeypatch.chdir(tmp_path)

    assert resolve_trace_level("COM-100") == "summary"
    assert resolve_trace_level("COM-101") == "full"
    assert resolve_trace_level("MOD-100") == "summary"


@verifies("COM-548", note="(AC-2): own trace overrides, parent change propagates.")
def test_parent_trace_change_reaches_only_children_without_own_trace(
    tmp_path, monkeypatch
):
    """"""
    aspects_dir = tmp_path / "aspects" / "modules"
    aspects_dir.mkdir(parents=True)
    _write_element(aspects_dir, "MOD-300", trace="summary")
    _write_element(aspects_dir, "COM-300", parent="MOD-300")
    _write_element(aspects_dir, "COM-301", parent="MOD-300", trace="full")

    monkeypatch.chdir(tmp_path)

    assert resolve_trace_level("COM-300") == "summary"
    assert resolve_trace_level("COM-301") == "full"

    _write_element(aspects_dir, "MOD-300", trace="debug")

    assert resolve_trace_level("COM-300") == "debug"
    assert resolve_trace_level("COM-301") == "full"


def test_trace_level_none_when_undeclared(tmp_path, monkeypatch):
    aspects_dir = tmp_path / "aspects" / "modules"
    aspects_dir.mkdir(parents=True)
    _write_element(aspects_dir, "MOD-200")
    _write_element(aspects_dir, "COM-200", parent="MOD-200")

    monkeypatch.chdir(tmp_path)

    assert resolve_trace_level("COM-200") is None
