"""COM-1033: code_bindings answers from the open-core marker scanner, no plugin."""

from pathlib import Path

from src.code_index.bindings import element_bindings, held_index, refresh_held_index
from src.tracing import implements_module

implements_module("COM-1033", "COM-1950")


def test_bindings_without_plugin(tmp_path) -> None:
    (tmp_path / "a.py").write_text('@implements("REQ-1")\ndef f():\n    pass\n')
    (tmp_path / "b.tsx").write_text(
        'export const B = () => <div data-spec-id="REQ-1" />;\n'
    )
    (tmp_path / "c.py").write_text('implements_module("GHOST-9")\nx = 1\n')
    index = held_index(tmp_path)
    out = element_bindings("REQ-1", index, {"REQ-1"})
    assert [(r["path"], r["symbol"]) for r in out["bindings"]] == [
        ("a.py", "f"),
        ("b.tsx", "B"),
    ]
    assert (
        element_bindings("GHOST-9", index, {"REQ-1"})["bindings"][0]["drift"]
        == "dangling"
    )
    (tmp_path / "a.py").write_text("x = 1\n")
    assert (
        len(
            element_bindings("REQ-1", refresh_held_index(tmp_path), {"REQ-1"})[
                "bindings"
            ]
        )
        == 1
    )


def test_file_parsed_once_and_only_changed_reparsed(tmp_path, monkeypatch) -> None:
    """COM-2587, COM-2590: one parse per file; unchanged files are not re-read."""
    from src.code_index import bindings

    calls: list[str] = []
    real = bindings.parse_tree
    monkeypatch.setattr(bindings, "parse_tree", lambda t: (calls.append(t), real(t))[1])
    (tmp_path / "a.py").write_text(
        '@implements("REQ-1")\ndef f(): ...\n\n@implements("REQ-2")\ndef g(): ...\n'
    )
    (tmp_path / "b.py").write_text('@implements("REQ-3")\ndef h(): ...\n')
    held_index(tmp_path)
    assert len(calls) == 2
    (tmp_path / "b.py").write_text('@implements("REQ-3")\ndef hh(): ...\n\n\n')
    from src.code_index.bindings import refresh_held_index

    index = refresh_held_index(tmp_path)
    assert len(calls) == 3
    assert index["REQ-3"][0].symbol == "hh"


def test_held_index_in_sweep_loads_no_settings_and_stats_no_file(
    tmp_path, monkeypatch
) -> None:
    """COM-2590: repeated calls within one sweep touch neither settings nor files."""
    from src.code_index import bindings, markers

    (tmp_path / "a.py").write_text('@implements("REQ-1")\ndef f(): ...\n')
    loads: list[Path] = []
    real_cfg = markers._code_config
    monkeypatch.setattr(
        markers, "_code_config", lambda root: (loads.append(root), real_cfg(root))[1]
    )
    stats: list[Path] = []
    real_stat = Path.stat
    monkeypatch.setattr(
        Path,
        "stat",
        lambda self, *a, **k: (stats.append(self), real_stat(self, *a, **k))[1],
    )
    with bindings.held_sweep(tmp_path):
        loads.clear()
        stats.clear()
        first = bindings.held_index(tmp_path)
        second = bindings.held_index(tmp_path)
        assert first is second
        assert loads == []
        assert not [p for p in stats if p.name == "a.py"]
    (tmp_path / "a.py").write_text('@implements("REQ-9")\ndef f(): ...\n')
    assert "REQ-9" in bindings.refresh_held_index(tmp_path)
