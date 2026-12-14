""""""

import importlib.util
import zipfile
from pathlib import Path

from src.tracing import implements_module, verifies

implements_module("COM-1341")


_ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "check_wheel_frontend",
    _ROOT / "scripts" / "check_wheel_frontend.py",
)
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)


def _wheel(path: Path, names: list[str]) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        for name in names:
            archive.writestr(name, "x")
    return path


def test_wheel_with_index_passes(tmp_path):
    wheel = _wheel(tmp_path / "a.whl", list(check.REQUIRED_DATA_FILES))
    assert check.main([str(wheel)]) == 0


def test_wheel_without_index_fails(tmp_path):
    wheel = _wheel(tmp_path / "b.whl", ["spec_editor/ui/scan.py"])
    assert check.main([str(wheel)]) == 1


@verifies("COM-1341")
def test_wheel_missing_data_file_fails(tmp_path, capsys):
    assert "spec_editor/mcp/snapshot.schema.json" in check.REQUIRED_DATA_FILES
    for rel in check.REQUIRED_DATA_FILES:
        if rel != check.INDEX:
            repo_rel = (
                f"src/{rel.removeprefix('spec_editor/')}"
                if rel.startswith("spec_editor/")
                else rel
            )
            assert (_ROOT / repo_rel).is_file(), (
                f"required data file missing in repo: {rel}"
            )

    complete = _wheel(tmp_path / "complete.whl", list(check.REQUIRED_DATA_FILES))
    assert check.main([str(complete)]) == 0
    capsys.readouterr()

    for idx, missing in enumerate(check.REQUIRED_DATA_FILES):
        entries = [name for name in check.REQUIRED_DATA_FILES if name != missing]
        incomplete = _wheel(tmp_path / f"missing_{idx}.whl", entries)
        assert check.main([str(incomplete)]) == 1
        assert missing in capsys.readouterr().err
