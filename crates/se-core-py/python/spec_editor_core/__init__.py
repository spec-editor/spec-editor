"""ABI-stable native data layer for Spec Editor (CPython 3.12+)."""
from ._native import ABI_MINIMUM, Tracestorage, JournalIndex, ModelIndex, KeySet, parse_file, classify_frontmatter_keys, fold_projection
from ._native import _existing_canonical_path
from ._native import ContentStore, ModelHistory, JournalReceiver, FifoJournal
from ._native import ProjectWatcher, watch_project_changes_native
from ._native import (
    scan_markers_native,
    resolve_marker_symbol_native,
    parse_file_bindings_native,
    build_code_index_native,
    held_index_native,
    clear_code_index_native,
)
__all__ = [
    "ABI_MINIMUM",
    "Tracestorage",
    "ContentStore",
    "ModelHistory",
    "JournalReceiver",
    "FifoJournal",
    "JournalIndex",
    "ModelIndex",
    "KeySet",
    "ProjectWatcher",
    "watch_project_changes_native",
    "scan_markers_native",
    "resolve_marker_symbol_native",
    "parse_file_bindings_native",
    "build_code_index_native",
    "held_index_native",
    "clear_code_index_native",
    "parse_file",
    "classify_frontmatter_keys",
    "fold_projection",
]
