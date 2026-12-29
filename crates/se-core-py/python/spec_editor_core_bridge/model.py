"""FilesystemStorage adapters; the existing Python instance stays assignable."""
import json
import os
import threading
import time
from collections.abc import Mapping
from pathlib import Path

import spec_editor_core

_LOCK = threading.RLock()
_INDEXES = {}
_WATCHERS = {}

def element_statuses():
    from src.storage.models import ElementStatus
    return sorted(status.value for status in ElementStatus)

def schema_json(schema):
    # @implements COM-2469
    statuses = element_statuses()
    if schema is None:
        return json.dumps({'statuses': statuses})
    return json.dumps({'relationship_types': sorted(schema.relationship_types),
                       'common_attribute_names': sorted(schema.common_attribute_names),
                       'statuses': statuses,
                       'attributes_by_type': [{'aspect': a, 'element_type': t, 'names': sorted(names)}
                                              for (a, t), names in sorted(schema.attributes_by_type.items())]}, sort_keys=True)

def check_status_parity():
    """Compare native and Python status for one fixture per ElementStatus value.

    @implements COM-2469
    """
    import tempfile

    from src.storage.models import ElementStatus
    from src.storage.parser import parse_md_file
    errors = []
    with tempfile.TemporaryDirectory() as tmp:
        for status in ElementStatus:
            path = Path(tmp) / f'{status.value}.md'
            path.write_text(f'---\nid: PARITY-{status.value}\nstatus: {status.value}\n---\nbody\n')
            try:
                native = spec_editor_core.parse_file(str(path), schema_json(None))
            except Exception as exc:
                errors.append(f'status {status.value!r}: native index refused it: {exc}')
                continue
            got = native['summary']['status'] if native else None
            expected = ElementStatus(parse_md_file(path).status).value
            if got != expected:
                errors.append(f'status {status.value!r}: native index gave {got!r}, Python gave {expected!r}')
    if errors:
        raise ValueError('; '.join(errors))
    return [status.value for status in ElementStatus]

def classify_frontmatter_keys(fm, schema=None):
    return spec_editor_core.classify_frontmatter_keys(fm, schema_json(schema))

def _index(storage):
    from src.storage import filesystem
    bound = filesystem.get_bound_native_model(storage)
    if bound is not None:
        return bound
    key = str(storage._project_path.resolve())
    schema = schema_json(storage._schema)
    with _LOCK:
        entry = _INDEXES.get(key)
        if entry is None:
            native = spec_editor_core.ModelIndex(key, schema)
        else:
            previous, native = entry
            if previous != schema:
                native.set_schema(schema)
        _INDEXES[key] = (schema, native)
    return native

def summary_from_values(values):
    from src.storage.models import ElementStatus, ElementSummary, RelationshipEntry
    values = dict(values)
    values['status'] = ElementStatus(values['status'])
    values['relationships'] = {kind: [RelationshipEntry.model_construct(**entry) for entry in entries]
                               for kind, entries in values['relationships'].items()}
    return ElementSummary.model_construct(**values)

def _fast_parse_file(md_file: Path, schema=None):
    try:
        result = spec_editor_core.parse_file(str(md_file), schema_json(schema))
    except (OSError, ValueError):
        # The Python fast parser skips a file that cannot be read or parsed.
        return None
    if result is None:
        return None
    summary = summary_from_values(result['summary'])
    return summary.id, md_file.relative_to(md_file.parent.parent), summary.aspect, summary.title, summary, result['search_text']

def _fast_parse_file_with_base(args, schema=None):
    path, base = args
    result = _fast_parse_file(path, schema)
    if result is None:
        return None
    return result[0], path.relative_to(base), *result[2:]

class StoreView(Mapping):
    """A query port with no retained Python elements, keys or lookup tables."""
    __slots__ = ('native', 'kind')

    def __init__(self, native, kind):
        self.native, self.kind = native, kind

    def __getitem__(self, key):
        if self.kind == 'search':
            raise KeyError(key)
        return self._convert(self.native.store_get(self.kind, key))

    def _convert(self, value):
        if self.kind == 'summaries':
            return summary_from_values(value)
        if self.kind == 'paths':
            return Path(value)
        if self.kind == 'duplicates':
            return [Path(path) for path in value]
        if self.kind == 'aspects':
            return frozenset(value)
        return value

    def __iter__(self):
        if self.kind == 'search':
            return iter(())
        return iter(self.native.store_keys(self.kind))

    def __len__(self):
        if self.kind == 'search':
            return 0
        if self.kind in ('paths', 'summaries'):
            return self.native.store_len()
        return len(self.native.store_keys(self.kind))

    def values(self):
        if self.kind == 'search':
            return iter(())
        if self.kind in ('paths', 'summaries'):
            return (self._convert(value) for value in self.native.store_values(self.kind))
        return super().values()


def select_single_element_store(storage):
    """@implements COM-1999.select_single_element_store"""
    from src.storage import filesystem
    native = _index(storage)
    views = {
        attr: StoreView(native, kind)
        for attr, kind in (
            ('_index', 'paths'),
            ('_summary_cache', 'summaries'),
            ('_search_cache', 'search'),
            ('_title_cache', 'titles'),
            ('_aspect_index', 'aspects'),
            ('_duplicate_paths', 'duplicates'),
        )
    }
    filesystem.bind_native_model_store(storage, native, views)


def _publish(storage, delta):
    from src.storage import filesystem
    native = _index(storage)
    if filesystem.get_bound_native_model(storage) is not native:
        select_single_element_store(storage)
    if 'stamps' not in delta:
        delta = {**native.refresh(include_records=False),
                 **{key: delta[key] for key in ('parsed', 'deleted', 'generation')}}
    if 'stamps' in delta:
        storage._stamps = delta['stamps']
        storage._last_fingerprint = delta['fingerprint']
        key = str(storage._project_path.resolve())
        with _LOCK:
            entry = _WATCHERS.get(key)
            if entry is not None:
                entry[1] = dict(delta['stamps'])
    storage._files_parsed = delta['parsed']
    storage._native_generation = delta['generation']
    from .history import observe
    observe(storage, delta)
    from .install import _INSTALLED
    if 'tracestorage' in _INSTALLED:
        from .tracestorage import request
        request(storage._project_path, 'sync_model', nodes=native.hierarchy_nodes())

def _rebuild_index(self) -> None:
    with self._rebuild_lock:
        _ensure_watcher(self)
        key = str(self._project_path.resolve())
        with _LOCK:
            entry = _WATCHERS.get(key)
            if entry is not None:
                entry[3].clear()
        delta = _index(self).refresh(include_records=False)
        _publish(self, delta)

def _ensure_watcher(storage):
    from src.storage import filesystem
    key = str(storage._project_path.resolve())
    with _LOCK:
        entry = _WATCHERS.get(key)
        if entry is not None and entry[0].is_active():
            return entry
        factory = getattr(spec_editor_core, 'watch_project_changes_native', None)
        roots = filesystem.list_watchable_storage_roots(storage) if factory is not None else []
        if not roots:
            return None
        try:
            resolved = roots[0]
            watcher = factory(roots)
        except Exception:
            return None
        entry = [watcher, None, resolved, set()]
        _WATCHERS[key] = entry
        return entry


def close_watcher(project_path) -> None:
    key = str(Path(project_path).resolve())
    with _LOCK:
        entry = _WATCHERS.pop(key, None)
    if entry is not None:
        try:
            entry[0].close()
        except Exception:
            pass


def _drain_watcher_paths(entry):
    events = entry[0].drain()
    with _LOCK:
        if events.get('overflow'):
            entry[1] = None
            entry[3].clear()
            return None
        resolved = entry[2]
        deleted = []
        changed = []
        for raw in events.get('deleted') or ():
            norm = os.path.realpath(raw) if resolved and not raw.startswith(resolved) else raw
            deleted.append(norm)
        for raw in events.get('changed') or ():
            norm = os.path.realpath(raw) if resolved and not raw.startswith(resolved) else raw
            name = os.path.basename(norm)
            if name.endswith('.md') and not name.startswith('spec-'):
                changed.append(norm)
        cached = entry[1]
        if cached is not None:
            for path in deleted:
                cached.pop(path, None)
            for path in changed:
                try:
                    st = os.stat(path, follow_symlinks=False)
                    if os.path.isfile(path):
                        cached[path] = (st.st_mtime_ns, st.st_size)
                    else:
                        cached.pop(path, None)
                except OSError:
                    cached.pop(path, None)
        entry[3].update(changed)
        entry[3].update(deleted)
        return changed, deleted


def _fingerprint_aspects(self, stamps=None):
    entry = _ensure_watcher(self)
    if entry is not None:
        with _LOCK:
            primed = entry[1] is not None
        if primed:
            drained = _drain_watcher_paths(entry)
            if drained is not None:
                with _LOCK:
                    cached = dict(entry[1]) if entry[1] is not None else None
                if cached is not None:
                    if stamps is not None:
                        stamps.update(cached)
                    return (len(cached), max((m for m, _ in cached.values()), default=0))
    result = _index(self).fingerprint()
    if entry is not None:
        with _LOCK:
            entry[1] = dict(result['stamps'])
    if stamps is not None:
        stamps.update(result['stamps'])
    return result['fingerprint']

def refresh_if_changed(self) -> bool:
    with self._rebuild_lock:
        native = _index(self)
        entry = _ensure_watcher(self)
        if entry is not None:
            with _LOCK:
                primed = entry[1] is not None
            if primed:
                drained = _drain_watcher_paths(entry)
                if drained is not None:
                    with _LOCK:
                        touched = list(dict.fromkeys(entry[3]))
                        entry[3].clear()
                    if not touched and getattr(self, '_native_generation', None) is not None:
                        return False
                    delta = native.refresh(touched, include_records=False)
                    changed = bool(delta['parsed'] or delta['deleted'] or getattr(self, '_native_generation', None) != delta['generation'])
                    if changed:
                        _publish_refresh_delta(self, delta)
                    return changed
        delta = native.poll(include_records=False)
        changed = bool(delta['parsed'] or delta['deleted'] or getattr(self, '_native_generation', None) != delta['generation'])
        if changed:
            _publish_refresh_delta(self, delta)
        return changed


def _publish_refresh_delta(self, delta):
    from src.storage import filesystem
    start = time.monotonic()
    self._files_parsed = 0
    try:
        _publish(self, delta)
    finally:
        now = time.monotonic()
        last_emit = self._last_index_rebuilt_emit
        if last_emit is None or now - last_emit >= filesystem._INDEX_REBUILT_JOURNAL_INTERVAL_S:
            self._last_index_rebuilt_emit = now
            filesystem._emit_event('index_rebuilt', {
                'duration_ms': round((now - start) * 1000, 2),
                'files_parsed': self._files_parsed,
                'entry': filesystem._caller_entry_path(),
            }, element_id='COM-1715')

def apply_changed_files(self, paths: list[Path], fingerprint=None) -> int:
    with self._rebuild_lock:
        delta = _index(self).refresh([str(path) for path in paths], include_records=False)
        _publish(self, delta)
        if fingerprint is not None:
            self._last_fingerprint = fingerprint
        return delta['parsed']

def read_element(self, element_id: str):
    from src.storage.filesystem import (
        _default_needs_vision,
        resolve_active_element_file,
    )
    from src.storage.parser import frontmatter_to_element
    try:
        path = resolve_active_element_file(self, element_id)
    except KeyError:
        from src.storage.archive import read_archived
        return _default_needs_vision(read_archived(self._project_path, element_id, schema=self._schema))
    fm, body = _index(self).raw_read(str(path))
    return _default_needs_vision(frontmatter_to_element(fm, body, schema=self._schema))
