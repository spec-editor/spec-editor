"""Data path resolver — works regardless of CWD.

All paths to bundled data/ files should use :func:`data_path`
instead of ``importlib.resources.files("data")`` so that the CLI
can be run from any project directory, not just spec-editor2.
"""

from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent.parent  # src/config → project root
_EXTRA_DATA_DIRS: list[Path] = []


def register_data_dir(directory: str | Path) -> None:
    """Register an additional data directory (e.g. from a plugin) as fallback."""
    resolved = Path(directory).resolve()
    if resolved not in _EXTRA_DATA_DIRS:
        _EXTRA_DATA_DIRS.append(resolved)


def data_path(relative: str = "") -> Path:
    """Resolve a path inside the spec-editor ``data/`` directory.

    Args:
        relative: Path relative to ``data/`` (e.g. ``"prompts/en.yaml"``).

    Returns:
        Absolute path to the bundled resource.
    """
    primary = _ROOT / "data" / relative
    if not relative or primary.exists():
        return primary
    for extra in _EXTRA_DATA_DIRS:
        candidate = extra / relative
        if candidate.exists():
            return candidate
    return primary
