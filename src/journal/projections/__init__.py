"""Read-model projections over the journal event stream, plus a keyed registry."""

from __future__ import annotations

from pathlib import Path

from src.journal.projections.base import Projection, apply
from src.journal.projections.cache import ProjectionCache
from src.journal.projections.element_versions import ElementVersionsProjection
from src.journal.reader import JournalReader

# ── Registry ──
#
# ``agent_stats``, ``pipeline_state`` and ``run_tree`` are plugin-owned:
# they read event kinds outside the core event set, and a plugin
# registers them via ``SpecEditorPlugin.register_projections()`` (see
# ``get_merged_projections()`` below), merged back in when such a
# plugin is installed. ``element_versions`` stays: it is a pure
# function of ``element/changed``, which core still emits.

PROJECTIONS: dict[str, Projection] = {
    "element_versions": ElementVersionsProjection(),
}


def get_merged_projections() -> dict[str, Projection]:
    """:data:`PROJECTIONS` plus every plugin-registered projection
    (``SpecEditorPlugin.register_projections``).

    Never mutates :data:`PROJECTIONS` itself — built fresh on every call
    (plugin discovery is itself cached, so this is cheap). A plugin key
    that collides with a core key, or with another plugin's key, is
    logged and skipped: core wins, then first-registered plugin wins.
    """
    import logging

    from src.hooks import get_plugins

    merged: dict[str, Projection] = dict(PROJECTIONS)
    for plugin in get_plugins():
        try:
            plugin_projections = plugin.register_projections()
        except Exception:
            logging.getLogger(__name__).warning(
                "Plugin %s.register_projections() raised; skipping.",
                type(plugin).__name__,
                exc_info=True,
            )
            continue
        for key, projection in (plugin_projections or {}).items():
            if key in PROJECTIONS:
                logging.getLogger(__name__).warning(
                    "Plugin %s registered projection key %r, which shadows a "
                    "core projection; skipping.",
                    type(plugin).__name__,
                    key,
                )
                continue
            if key in merged:
                logging.getLogger(__name__).warning(
                    "Plugin %s registered projection key %r, already "
                    "registered by another plugin; skipping.",
                    type(plugin).__name__,
                    key,
                )
                continue
            merged[key] = projection
    return merged


def get_projection(project_path: str | Path, key: str) -> dict:
    """Load (creating/updating its cache as needed) a registered projection's state.

    ``key`` may be a core key (:data:`PROJECTIONS`) or a plugin-registered
    one (see :func:`get_merged_projections`).

    Raises:
        KeyError: ``key`` is not a known projection key.
    """
    try:
        projection = get_merged_projections()[key]
    except KeyError:
        raise KeyError(f"Unknown projection key: {key!r}") from None

    cache = ProjectionCache(project_path)
    reader = JournalReader(project_path)
    return cache.get(projection, reader)


__all__ = [
    "PROJECTIONS",
    "Projection",
    "apply",
    "ProjectionCache",
    "get_merged_projections",
    "get_projection",
    "ElementVersionsProjection",
]
