"""Optional storage read ports. Business decisions remain in their Source callers."""


def _port():
    try:
        from spec_editor_core_bridge import primitives
    except ModuleNotFoundError as error:
        if error.name != "spec_editor_core_bridge":
            raise
        return None
    if not primitives.available():
        return None
    from spec_editor_core_bridge import streams

    return streams


def events(project_path, kinds, **filters):
    port = _port()
    if port is not None:
        return port.events(project_path, kinds, **filters)
    from src.journal.seq_cache import cached_events

    return cached_events(project_path, kinds, **filters)


def iter_events(reader, **filters):
    port = _port()
    if (
        port is not None
        and hasattr(reader, "_project_path")
        and hasattr(reader, "_use_store")
    ):
        return port.iter_events(reader, **filters)
    return reader.iter_events(**filters)


def sequence(reader, **filters):
    port = _port()
    if (
        port is not None
        and hasattr(reader, "_project_path")
        and hasattr(reader, "_use_store")
    ):
        return port.sequence(reader, **filters)
    return list(reader.iter_events(**filters))


def selected_read(function, adapter, mode, receiver, *args, **filters):
    port = _port()
    if port is not None and (
        mode == "events"
        or hasattr(receiver, "_project_path")
        and hasattr(receiver, "_use_store")
    ):
        from spec_editor_core_bridge import primitives

        result = primitives.guarded_read(
            function, lambda: adapter(receiver, *args, **filters)
        )
        if result is not None:
            return result
    filters.pop("context", None)
    return (events if mode == "events" else iter_events)(receiver, *args, **filters)


def answer_snapshot(project_path, kinds):
    """Called only by an active, reference-checked Source selection recipe."""
    from spec_editor_core_bridge.answers import snapshot

    return snapshot(project_path, kinds)


def selected_events(project_path, kinds, **recipe):
    view = answer_snapshot(project_path, kinds)
    return view.events(view.answer(**recipe))


from src.native_policy import source_policy  # noqa: F401 — re-exported canonical helper
