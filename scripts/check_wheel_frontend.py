"""Release check: every built core wheel carries the frontend index and runtime data files."""

from __future__ import annotations

import sys
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_T = TypeVar("_T")

try:
    from src.tracing import implements, implements_module
except ImportError:

    def implements(*_args: object, **_kwargs: object) -> Callable[[_T], _T]:
        return lambda obj: obj

    def implements_module(*_args: object, **_kwargs: object) -> None:
        return None


implements_module("COM-1341", "REQ-514")

INDEX = "spec_editor/ui/frontend_dist/index.html"

REQUIRED_DATA_FILES: tuple[str, ...] = (
    INDEX,
    "spec_editor/mcp/snapshot.schema.json",
    "data/methodologies/_kernel.yaml",
    "data/methodologies/software.yaml",
    "data/methodologies/lean.yaml",
    "data/calibration_rules.yaml",
    "data/prompts/en.yaml",
    "data/srs_template.yaml",
    "data/srs_style.j2",
)


@implements("COM-1341")
def missing_data_files(wheel: Path) -> list[str]:
    with zipfile.ZipFile(wheel) as archive:
        names = set(archive.namelist())
    return [required for required in REQUIRED_DATA_FILES if required not in names]


@implements("COM-1341")
def main(argv: list[str]) -> int:
    wheels = [Path(a) for a in argv] or sorted(Path("dist").glob("*.whl"))
    if not wheels:
        print("no wheel to check", file=sys.stderr)
        return 1
    failed = False
    for wheel in wheels:
        missing = missing_data_files(wheel)
        if missing:
            failed = True
            for rel in missing:
                print(f"{wheel}: {rel} is missing from the wheel", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
