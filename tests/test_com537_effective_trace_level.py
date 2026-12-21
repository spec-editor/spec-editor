"""COM-537 AC-2: MOD-005.get_trace resolves the effective trace level —
a host config record for the element or an ancestor overrides the file
default; absent that, the level is inherited down the tree.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from src.config.project_runtime_paths import project_runtime_dir
from src.storage import trace_config as tc
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus
from src.tracing import verifies

_WATERFALL_YAML = (
    Path(__file__).resolve().parents[1] / "data" / "methodologies" / "waterfall.yaml"
)


@pytest.fixture
def store(tmp_path: Path) -> FilesystemStorage:
    """A project whose methodology.yaml declares the `trace` attribute
    (COM-537), so `trace:` frontmatter parses as an attribute, not a
    relationship shorthand.
    """
    shutil.copy(_WATERFALL_YAML, tmp_path / "methodology.yaml")
    return FilesystemStorage(tmp_path)


def _write(
    store: FilesystemStorage, element_id: str, parent: str | None, trace: str | None
) -> None:
    store.write_element(
        Element(
            id=element_id,
            aspect="modules",
            element_type="component",
            title=element_id,
            status=ElementStatus.REVIEWED,
            parent=parent,
            attributes={"trace": trace} if trace else {},
        )
    )


def test_element_default_trace_used_when_no_host_config(
    tmp_path: Path, store: FilesystemStorage
) -> None:
    _write(store, "COM-1", None, "warn")

    result = tc.resolve_trace_level(tmp_path, store, element="COM-1", host="dev")
    assert result["level"] == "warn"
    assert result["source"] == "default"
    assert result["from_element"] == "COM-1"


def test_host_config_on_element_overrides_default(
    tmp_path: Path, store: FilesystemStorage
) -> None:
    _write(store, "COM-1", None, "warn")
    tc.set_trace(tmp_path, element="COM-1", host="dev", level="error")

    result = tc.resolve_trace_level(tmp_path, store, element="COM-1", host="dev")
    assert result["level"] == "error"
    assert result["source"] == "host"
    assert result["from_element"] == "COM-1"


def test_host_config_on_ancestor_overrides_default(
    tmp_path: Path, store: FilesystemStorage
) -> None:
    _write(store, "MOD-1", None, "warn")
    _write(store, "COM-1", "MOD-1", "warn")
    tc.set_trace(tmp_path, element="MOD-1", host="dev", level="debug", ttl=60)

    result = tc.resolve_trace_level(tmp_path, store, element="COM-1", host="dev")
    assert result["level"] == "debug"
    assert result["source"] == "host"
    assert result["from_element"] == "MOD-1"


def test_default_inherited_down_tree_when_element_declares_none(
    tmp_path: Path, store: FilesystemStorage
) -> None:
    _write(store, "MOD-1", None, "warn")
    _write(store, "COM-1", "MOD-1", None)

    result = tc.resolve_trace_level(tmp_path, store, element="COM-1", host="dev")
    assert result["level"] == "warn"
    assert result["source"] == "default"
    assert result["from_element"] == "MOD-1"


def test_no_default_and_no_host_config_returns_warn(
    tmp_path: Path, store: FilesystemStorage
) -> None:
    _write(store, "COM-1", None, None)

    result = tc.resolve_trace_level(tmp_path, store, element="COM-1", host="dev")
    assert result["level"] == "warn"


@verifies("REQ-376", note="close the live WAL before corrupting its database.")
def test_unavailable_storage_returns_file_default_flagged(
    tmp_path: Path, store: FilesystemStorage
) -> None:
    _write(store, "COM-1", None, "info")

    from src import tracing
    from src.journal.store import close_all_journal_connections

    tracing.drain_op_events()
    close_all_journal_connections()
    rt = project_runtime_dir(tmp_path)
    rt.mkdir(parents=True, exist_ok=True)
    (rt / "events.db").write_text("not a database")

    result = tc.resolve_trace_level(tmp_path, store, element="COM-1", host="dev")
    assert result["level"] == "info"
    assert result["configless"] is True
