"""History reads never fold, emit, rewrite files or acquire a writer.

The owner prepares the projection explicitly and advances it after committed
appends. Current model reads continue to use model.py and the Rust file loader.
"""
import threading
from pathlib import Path
import spec_editor_core
from .paths import resolve

_READERS = {}
_LOCK = threading.RLock()
_ERRORS = {}


def enabled():
    from .install import _INSTALLED
    return 'model-history' in _INSTALLED


def reader(project_path, schema='{}'):
    key = resolve(project_path), schema
    with _LOCK:
        if key not in _READERS:
            _READERS[key] = spec_editor_core.ModelHistory(*key)
        return _READERS[key]


def element_history(project_path, element_id, limit=100):
    _require_enabled()
    return reader(project_path).element_history(element_id, limit)


def element_version(project_path, element_id, version):
    _require_enabled()
    return reader(project_path).element_version(element_id, version)


def model_state_at(project_path, *, seq=None, ts=None, schema=None):
    _require_enabled()
    from .model import schema_json, summary_from_values
    result = reader(project_path, schema_json(schema)).model_state_at(seq=seq, ts=ts)
    if result['status'] == 'ok':
        for row in result['elements']:
            row['summary'] = summary_from_values(row['summary'])
    return result


def model_history_status(project_path):
    _require_enabled()
    return {**reader(project_path).model_history_status(),
            'projection_error': _ERRORS.get(resolve(project_path))}


def compatibility_state(project_path, element_id=None):
    _require_enabled()
    return reader(project_path).compatibility_state(element_id)


def _require_enabled():
    if not enabled():
        raise RuntimeError('The model-history component is disabled')


def observe(storage, delta):
    """Incremental report only; no journal event is emitted by the drift guard."""
    if not enabled():
        return
    first = not hasattr(storage, '_history_drift')
    # A shared index can jump several generations for this Python instance.
    known = getattr(storage, '_history_generation', None)
    full = bool(first or known not in (delta['generation'], delta['generation'] - 1) or (
        delta['parsed'] and not delta['changed']))
    base = storage._aspects_path.resolve()
    if full:
        from .model import _index
        files = _index(storage).file_hashes()
    else:
        files = [(row['summary']['id'], str(Path(row['path']).relative_to(base)), row['file_hash'])
                 for row in delta['changed']]
    deleted = [str(Path(path).relative_to(base)) for path in delta['deleted']]
    found = reader(storage._project_path).drift(files, deleted, full)
    previous = {} if full else {row['element_id']: row for row in storage._history_drift}
    previous = {key: row for key, row in previous.items() if row['path'] not in deleted}
    for element_id, _, _ in files:
        previous.pop(element_id, None)
    for row in found:
        previous[row['element_id']] = row
    storage._history_drift = list(previous.values())
    storage._history_generation = delta['generation']


def advance(project_path):
    if enabled():
        try:
            status = reader(project_path).model_history_status()
            interval = ((status.get('timeline') or {}).get('value') or {}).get('interval', 4096)
            if status.get('timeline') is None:
                baseline = spec_editor_core.ModelIndex(resolve(project_path))
                baseline.refresh()
                reader(project_path)._prepare(baseline, interval)
            else:
                reader(project_path)._advance(interval)
        except Exception as exc:
            # The append already committed. Do not turn a derived-index failure
            # into an apparent failed write and cause duplicate retries.
            _ERRORS[resolve(project_path)] = str(exc)
        else:
            _ERRORS.pop(resolve(project_path), None)
