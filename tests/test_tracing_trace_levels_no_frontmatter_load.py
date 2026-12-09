"""COM-1540.read_trace_levels_from_index: trace lookup uses the shared index."""

import frontmatter

from src import tracing


def test_trace_level_without_frontmatter_load(tmp_path, monkeypatch):
    aspects = tmp_path / "aspects" / "modules"
    aspects.mkdir(parents=True)
    (aspects / "MOD-900.md").write_text(
        "---\nid: MOD-900\naspect: modules\ntitle: P\nelement_type: module\ntrace: debug\n---\n",
        encoding="utf-8",
    )
    (aspects / "COM-900.md").write_text(
        "---\nid: COM-900\naspect: modules\ntitle: C\nelement_type: component\nparent: MOD-900\n---\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(tracing, "_process_project", tmp_path)

    def boom(*a, **k):
        raise AssertionError("frontmatter.load called")

    monkeypatch.setattr(frontmatter, "load", boom)
    assert tracing.resolve_trace_level("COM-900") == "debug"
    assert tracing.resolve_trace_level("NOPE-1") is None
