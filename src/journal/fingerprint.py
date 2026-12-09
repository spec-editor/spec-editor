"""The plugin-set fingerprint — ``plugins/loaded``.

Projections are deterministic reducers over the journal, and some of them
come from plugins (``SpecEditorPlugin.register_projections``), as do some of
the event kinds themselves (``register_event_kinds``). That makes "replay
this journal" an underspecified instruction: the answer depends on which
plugins are installed at replay time, and nothing in the journal said which
ones wrote it.

One ``plugins/loaded`` event per process per project closes that. A reader
resolving any event looks back for the most recent ``plugins/loaded`` at or
before it to know what produced it, and a replay under a different plugin
set can say so instead of quietly reducing to something else.

This has to be recorded as the journal is written. It cannot be added
afterwards — an existing journal has no way to say what wrote it, which is
why the event is worth its one line now rather than when something first
depends on it.
"""

from __future__ import annotations

from typing import Any

#: The kind this module writes. Also in :data:`src.journal.models.KNOWN_KINDS`.
PLUGIN_SET_KIND = "plugins/loaded"


def plugin_fingerprint() -> dict[str, Any]:
    """Describe the plugin set and profile this process is running.

    Shape::

        {
          "profile": "oss",              # "" when no profile is selected
          "core_version": "1.4.0",
          "plugins": [
            {"id": "reviews", "source": "directory",
             "name": "reviews", "version": "1.0.0",
             "features": ["reviews", ...]},
          ],
        }

    Deliberately *not* included: each plugin's location on disk. It would
    be the most tempting field to add and the one that would age worst —
    an absolute path from whichever machine happened to write the event,
    in a file that gets copied between machines and attached to bug
    reports. Id and version identify a plugin; the path only identifies a
    laptop.

    Calling this triggers plugin discovery if it has not happened yet.
    Every process that writes a journal discovers plugins anyway, so in
    practice this reads an already-warm cache.
    """
    from src.hooks import active_profile, get_plugin_origins, get_plugins

    profile = active_profile()
    plugins: list[dict[str, Any]] = []

    for origin, plugin in zip(get_plugin_origins(), get_plugins(), strict=False):
        entry: dict[str, Any] = {"id": origin.plugin_id, "source": origin.source}
        try:
            declared = plugin.capabilities() or {}
        except Exception:
            declared = {}
        # A plugin that declares nothing still gets an entry — that it was
        # loaded at all is the fact worth recording.
        if declared.get("name"):
            entry["name"] = declared["name"]
        if declared.get("version"):
            entry["version"] = declared["version"]
        if declared.get("features"):
            entry["features"] = list(declared["features"])
        plugins.append(entry)

    fingerprint: dict[str, Any] = {
        "profile": profile.name,
        "core_version": _core_version(),
        "plugins": plugins,
    }
    from src.extensions.registry import refused_extensions

    refused = refused_extensions()
    if refused:
        # COM-1495: a plugin refused for a signature mismatch is reported with
        # the method name and the difference, not silently missing.
        fingerprint["refused_extensions"] = refused
    return fingerprint


def _core_version() -> str:
    """The core package version, or ``""`` if it cannot be determined."""
    try:
        from importlib.metadata import version

        return version("spec-editor")
    except Exception:
        return ""


def record_plugin_set(writer: Any) -> None:
    """Append one :data:`PLUGIN_SET_KIND` event via ``writer``.

    Best-effort in the same sense as the rest of the journal: a failure
    here must never break the caller that was merely trying to write an
    ordinary event. A journal missing its fingerprint is a smaller problem
    than a command that crashed while recording one.
    """
    try:
        writer.append(PLUGIN_SET_KIND, plugin_fingerprint())
    except Exception:
        import logging

        logging.getLogger(__name__).debug(
            "Could not record the plugin set in the journal", exc_info=True
        )
