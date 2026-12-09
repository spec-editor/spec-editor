""""""

import sys
from pathlib import Path

from src.tracing import implements_module

implements_module("COM-691")


sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import retarget_stale_criteria as s  # noqa: E402


def _element(root: Path, eid: str, status: str, command: str) -> None:
    d = root / "aspects" / "modules"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{eid}.md").write_text(
        f"---\nacceptance:\n- command: {command}\n  id: AC-1\n  kind: deterministic\n"
        f"id: {eid}\nstatus: {status}\n---\nbody\n"
    )


def test_find_stale_maps_moved_and_suffixless_paths(tmp_path):
    (tmp_path / "plugins/example/tests/providers").mkdir(parents=True)
    (tmp_path / "plugins/example/tests/providers/test_model_pool.py").write_text("")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_loader.py").write_text("")
    (tmp_path / "tests/unit").mkdir()
    (tmp_path / "tests/unit/test_dry_run_storage.py").write_text("")
    _element(
        tmp_path,
        "COM-1",
        "reviewed",
        "pytest -q tests/providers/test_model_pool.py::T::t",
    )
    _element(tmp_path, "COM-2", "draft", "pytest tests/test_loader")
    _element(tmp_path, "COM-3", "draft", "pytest tests/test_to_write.py")
    _element(tmp_path, "COM-4", "confirmed", "pytest tests/gone.py")
    _element(tmp_path, "DSC-5", "draft", "pytest tests/test_dry_run_storage.py")
    path_map, unresolved = s.find_stale(tmp_path)
    assert path_map == {
        "tests/providers/test_model_pool.py": "plugins/example/tests/providers/test_model_pool.py",
        "tests/test_loader": "tests/test_loader.py",
        "tests/test_dry_run_storage.py": "tests/unit/test_dry_run_storage.py",
    }
    assert unresolved == ["COM-3#AC-1: tests/test_to_write.py"]
