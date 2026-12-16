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


def test_trace_level_works_with_remote_storage_without_resolve_path(
    tmp_path, monkeypatch
):
    aspects = tmp_path / "aspects" / "modules"
    aspects.mkdir(parents=True)
    mod_file = aspects / "MOD-901.md"
    mod_file.write_text(
        "---\nid: MOD-901\naspect: modules\ntitle: P\nelement_type: module\ntrace: debug\n---\n",
        encoding="utf-8",
    )

    class _AdapterOnly:
        def element_location(self, element_id: str) -> str | None:
            return str(mod_file) if element_id == "MOD-901" else None

    from src.storage import filesystem

    monkeypatch.setattr(
        filesystem,
        "shared_storage_if_ready",
        lambda project_path, refresh=False: _AdapterOnly(),
    )
    assert tracing.read_trace_levels_from_index(tmp_path / "aspects", "MOD-901") == {
        "parent": None,
        "trace": "debug",
    }
    assert tracing.read_trace_levels_from_index(tmp_path / "aspects", "MISSING") is None


def test_trace_level_ignores_remote_storage_error(tmp_path, monkeypatch):
    from src.storage import filesystem
    from src.storage.remote import RemoteStorageError

    class _FailingAdapter:
        def element_location(self, element_id: str) -> str | None:
            raise RemoteStorageError("server unreachable")

    monkeypatch.setattr(
        filesystem,
        "shared_storage_if_ready",
        lambda project_path, refresh=False: _FailingAdapter(),
    )
    assert tracing.read_trace_levels_from_index(tmp_path / "aspects", "MOD-901") is None
