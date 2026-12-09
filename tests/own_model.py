"""Shared check for tests that read the project's own model."""

from pathlib import Path

import pytest

from src.tracing import implements_module, verifies

implements_module("COM-1890")


ROOT = Path(__file__).resolve().parent.parent
MISSING_MODEL_REASON = (
    "this tree carries no project model: aspects/ has no element files"
)


@verifies("COM-1890", note="check for element files, without loading the model.")
def tree_has_model(root: Path = ROOT) -> bool:
    """"""
    return any(path.is_file() for path in (root / "aspects").rglob("*.md"))


# The project's own model (aspects/) is not tracked by Git, so a Git-selected
# copy (the verify copy, public CI) has none to check.
skip_without_own_model = pytest.mark.skipif(
    not tree_has_model(),
    reason=MISSING_MODEL_REASON,
)


@verifies(
    "COM-1890", note="skip only cases targeting the own tree without element files."
)
def skip_if_no_own_model(project: Path | None) -> None:
    """"""
    if project is not None and Path(project).resolve() == ROOT and not tree_has_model():
        pytest.skip(MISSING_MODEL_REASON)
