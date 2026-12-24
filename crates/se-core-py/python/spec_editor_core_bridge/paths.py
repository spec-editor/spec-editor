"""Resolve identity keys without caching paths or bypassing alias changes."""

import os
from pathlib import Path


def resolve(value):
    path = Path(value)
    lexical = os.path.abspath(path)
    try:
        import spec_editor_core
    except ImportError:
        native = None
    else:
        native = getattr(spec_editor_core, "_existing_canonical_path", None)
    if native is not None:
        try:
            # Only a matching spelling is a proof that pathlib would leave it
            # unchanged. Case/alias changes and missing paths keep its exact
            # non-strict semantics. Revalidate on every call; never cache an
            # inode or ignore a retargeted symlink.
            if native(str(path)) == lexical:
                return lexical
        except (UnicodeError, ValueError):
            pass
    return str(path.resolve())


def runtime_dir(project):
    """Resolve consolidated ``.spec-editor/runtime`` with legacy ``runtime/`` fallback."""
    root = Path(project)
    consolidated = root / ".spec-editor" / "runtime"
    if consolidated.exists():
        return consolidated
    legacy = root / "runtime"
    if legacy.exists():
        return legacy
    return consolidated
