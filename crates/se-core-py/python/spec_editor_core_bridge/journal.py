"""Signature-compatible journal adapters. Deferred events remain process-local Python."""
import json
import threading
from pathlib import Path
import spec_editor_core
from .paths import resolve

_LOCK = threading.RLock()
_INDEXES = {}
_INIT_LOCKS = {}
_TRACK_SOURCE_INVALIDATION = False
_EPOCH_KEY = object()
_SOURCE_EPOCHS = {}

def _source_epoch(key):
    from src.journal import seq_cache
    with seq_cache._LOCK:
        entry = seq_cache._ENTRIES.get((key, _EPOCH_KEY))
        if entry is None:
            entry = (0, None, object(), 0.0, 0.0)
            seq_cache._ENTRIES[(key, _EPOCH_KEY)] = entry
        return entry[2]

def index(project_path, *, _resolved=None):
    key = _resolved if _resolved is not None else resolve(project_path)
    epoch = _source_epoch(key) if _TRACK_SOURCE_INVALIDATION else None
    with _LOCK:
        if epoch is not None and _SOURCE_EPOCHS.get(key) is not epoch:
            # Python project/global invalidation removes the tiny epoch entry.
            # No event or cache object is retained here, and the public Python
            # functions keep their identities in the staged configuration.
            reset_indexes(project_path)
            _SOURCE_EPOCHS[key] = epoch
        native = _INDEXES.get(key)
        initialize = _INIT_LOCKS.setdefault(key, threading.Lock())
    if native is not None:
        return native
    # Serialize cold loads per project; different projects stay independent.
    # Waiting on this Python lock releases the GIL, as does the native load.
    with initialize:
        with _LOCK:
            native = _INDEXES.get(key)
        if native is None:
            native = spec_editor_core.JournalIndex(key)
            with _LOCK:
                _INDEXES[key] = native
        return native

def _query(project_path, **filters):
    return index(project_path).query(json.dumps(dict(filters,sequence_order=True)))

def _pending_merge(project_path, stored, *, min_seq=None, since_ts=None, until_ts=None,
                   kinds=None, seqs=None, tail=None, as_dicts=False):
    from src.journal import store
    from src.journal.models import JournalEvent
    pending = list(store._pending.get(store._pending_key(project_path), ()))
    result = stored if as_dicts else [JournalEvent.model_construct(**value) for value in stored]
    if not pending:
        return result
    last = index(project_path).last_seq()
    kind_set, seq_set = set(kinds) if kinds is not None else None, set(seqs) if seqs is not None else None
    for offset, event in enumerate(pending, start=1):
        event = event.model_copy(update={'seq': last + offset})
        if ((min_seq is None or event.seq >= min_seq)
                and (since_ts is None or event.ts >= since_ts)
                and (until_ts is None or event.ts <= until_ts)
                and (kind_set is None or event.kind in kind_set)
                and (seq_set is None or event.seq in seq_set)):
            # The existing store intentionally leaves run/agent pending filters
            # to JournalReader, and applies head only to stored rows.
            result.append(event.model_dump(mode='json') if as_dicts else event)
    return result[-tail:] if tail is not None else result

def load_events(project_path, *, min_seq=None, since_ts=None, until_ts=None, kinds=None,
                seqs=None, tail=None, head=None, run_id=None, agent=None, element=None, as_dicts=False):
    """@implements COM-2689: native reads use the calling thread's journal barrier."""
    from src.journal.store import wait_for_own_events
    wait_for_own_events(project_path)
    kinds, seqs = list(kinds) if kinds is not None else None, list(seqs) if seqs is not None else None
    stored = _query(project_path, min_seq=min_seq, since_ts=since_ts, until_ts=until_ts,
                    kinds=kinds, seqs=seqs, tail=tail, head=head, run_id=run_id, agent=agent, element=element)
    return _pending_merge(project_path, stored, min_seq=min_seq, since_ts=since_ts, until_ts=until_ts,
                          kinds=kinds, seqs=seqs, tail=tail, as_dicts=as_dicts)

def load_archived_events(project_path, *, min_seq=None, since_ts=None, until_ts=None, kinds=None):
    from src.journal.models import JournalEvent
    values = _query(project_path, min_seq=min_seq, since_ts=since_ts, until_ts=until_ts,
                    kinds=list(kinds) if kinds is not None else None, archive_only=True)
    return [JournalEvent.model_construct(**value) for value in values]

def store_last_seq(project_path):
    return index(project_path).last_seq()

def hot_query(project_path, kinds):
    # Archive eligibility follows the requested range, independent of MIN(ts)
    # in live rows. The native hot index already deduplicates archived overlap.
    index(project_path).refresh()
    return {'kinds': tuple(dict.fromkeys(kinds)), 'hot': True}


def reset_indexes(project_path=None):
    """Discard native read state; aggregate memo invalidation stays source-owned."""
    resolved = str(Path(project_path).resolve()) if project_path is not None else None
    with _LOCK:
        for registry in (_INDEXES, _SOURCE_EPOCHS):
            for project in [p for p in registry if resolved is None or p == resolved]:
                registry.pop(project, None)


def window(self, *, kinds=None, run_id=None, agent=None, since_ts=None, until_ts=None, min_seq=None, head=None, tail=None):
    return load_events(self._project_path, kinds=kinds, run_id=run_id, agent=agent, since_ts=since_ts,
                       until_ts=until_ts, min_seq=min_seq, head=head, tail=tail)

def events_by_seqs(self, seqs):
    if self._files_only or not self._use_store():
        return _FILE_SEQS(self, seqs)
    return load_events(self._project_path, seqs=sorted({int(seq) for seq in seqs})) if seqs else []

def tail(self, n: int):
    if self._files_only or not self._use_store():
        return _FILE_TAIL(self, n)
    return load_events(self._project_path, tail=n) if n > 0 else []

def last_seq(self):
    if self._files_only or not self._use_store():
        return _FILE_LAST(self)
    return index(self._project_path).last_seq()

_FILE_ITER = _FILE_SEQS = _FILE_TAIL = _FILE_LAST = None
