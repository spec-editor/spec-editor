"""ABI-stable native data layer for Spec Editor (CPython 3.12+)."""
from ._native import ABI_MINIMUM, Tracestorage, JournalIndex, ModelIndex, KeySet, parse_file, classify_frontmatter_keys, fold_projection
from ._native import _existing_canonical_path
from ._native import ContentStore, ModelHistory, JournalReceiver, FifoJournal
__all__ = ["ABI_MINIMUM", "Tracestorage", "ContentStore", "ModelHistory", "JournalReceiver", "FifoJournal", "JournalIndex", "ModelIndex", "KeySet", "parse_file", "classify_frontmatter_keys", "fold_projection"]
