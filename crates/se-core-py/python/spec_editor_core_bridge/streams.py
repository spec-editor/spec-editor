"""Bounded event consumption over immutable native snapshots; no event cache."""
import json
from collections.abc import Sequence
from . import journal
import spec_editor_core

# Full public records can contain large residual payloads. Keep the Python
# boxing page smaller than the native relational maximum to bound both heaps.
PAGE = 512


class EventSequence(Sequence):
    """List operations over native membership, boxing at most one page at a time."""
    def __init__(self, cursor, pending=()):
        self.cursor = cursor
        self.pending = tuple(pending)

    def __len__(self):
        return len(self.cursor) + len(self.pending)

    def __iter__(self):
        from src.journal.models import JournalEvent
        for start in range(0, len(self.cursor), PAGE):
            for value in self.cursor.read(start, min(start + PAGE, len(self.cursor))):
                yield JournalEvent.model_construct(**value)
        for value in self.pending:
            yield JournalEvent.model_construct(**value)

    def __reversed__(self):
        from src.journal.models import JournalEvent
        for value in reversed(self.pending):
            yield JournalEvent.model_construct(**value)
        stop = len(self.cursor)
        while stop:
            start = max(0, stop - PAGE)
            for value in reversed(self.cursor.read(start, stop)):
                yield JournalEvent.model_construct(**value)
            stop = start

    def __getitem__(self, item):
        from src.journal.models import JournalEvent
        if isinstance(item, slice):
            return [self[i] for i in range(*item.indices(len(self)))]
        if item < 0:
            item += len(self)
        if not 0 <= item < len(self):
            raise IndexError(item)
        value = (self.cursor.read(item, item + 1)[0] if item < len(self.cursor)
                 else self.pending[item - len(self.cursor)])
        return JournalEvent.model_construct(**value)


def events(project_path, kinds, **filters):
    from .answers import snapshot
    view = snapshot(project_path, kinds)
    query=dict(view.query,**{key:value for key,value in filters.items() if value is not None})
    pending=[v for v in view.pending if
        (filters.get('run_id') is None or v.get('run_id')==filters['run_id']) and
        (filters.get('agent') is None or v.get('agent')==filters['agent']) and
        (filters.get('element') is None or filters['element'] in v.get('elements',())) and
        (filters.get('until_ts') is None or v['ts']<=filters['until_ts'])]
    return EventSequence(view.native.cursor(json.dumps(query)), pending)


class SqlEvents:
    """One pass over a pinned SQLite snapshot with one decoded page held."""
    def __init__(self, cursor, pending):
        self.cursor, self.pending = cursor, pending
        self.first = cursor.read(PAGE)

    def __iter__(self):
        from src.journal.models import JournalEvent
        page, self.first = self.first, None
        while page:
            for value in page:
                yield JournalEvent.model_construct(**value)
            page = self.cursor.read(PAGE)
        for value in self.pending:
            yield JournalEvent.model_construct(**value)


def ordered(project_path, **filters):
    """Keep archive/live concatenation and the source's deferred-row filters."""
    from src.tracing import drain_op_events
    from src.journal import store
    drain_op_events()
    cursor = spec_editor_core.JournalIndex.stream(str(project_path),json.dumps(dict(filters,archive=True,sequence_order=True)))
    last = cursor.last_seq
    pending = []
    for offset, event in enumerate(list(store._pending.get(store._pending_key(project_path), ())), 1):
        event = event.model_copy(update={'seq': last + offset})
        if ((filters.get('kinds') is None or event.kind in filters['kinds'])
                and (filters.get('min_seq') is None or event.seq >= filters['min_seq'])
                and (filters.get('since_ts') is None or event.ts >= filters['since_ts'])
                and (filters.get('until_ts') is None or event.ts <= filters['until_ts'])):
            pending.append(event.model_dump(mode='json'))
    return SqlEvents(cursor, pending)


def iter_events(self, *, kinds=None, run_id=None, agent=None, element=None,
                since_ts=None, until_ts=None, min_seq=None):
    if not self._use_store():
        yield from journal._FILE_ITER(self, kinds=kinds, run_id=run_id, agent=agent,
                                     element=element, since_ts=since_ts, until_ts=until_ts, min_seq=min_seq)
        return
    kinds = sorted(set(kinds)) if kinds is not None else None
    values = (events(self._project_path, kinds,run_id=run_id,agent=agent,element=element,until_ts=until_ts) if kinds and min_seq is None and since_ts is None
              else ordered(self._project_path, kinds=kinds, min_seq=min_seq, since_ts=since_ts, until_ts=until_ts,
                           run_id=run_id,agent=agent,element=element))
    for event in values:
        if ((run_id is None or event.run_id == run_id) and (agent is None or event.agent == agent)
                and (element is None or element in event.elements)
                and (until_ts is None or event.ts <= until_ts)):
            yield event


class Reader:
    """A caller-local reader; other batches retain their original read path."""
    def __init__(self, *args, **kwargs):
        from src.journal.reader import JournalReader
        self._reader = JournalReader(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._reader, name)

    iter_events = iter_events


class AtomicSequence:
    """Validate an SSE batch before publishing, with bounded temporary storage."""
    def __init__(self, events):
        import pickle
        import tempfile
        self.file = tempfile.SpooledTemporaryFile(max_size=1024 * 1024, mode='w+b')
        self.count = 0
        try:
            for event in events:
                pickle.dump(event, self.file, protocol=pickle.HIGHEST_PROTOCOL)
                self.count += 1
            self.file.seek(0)
        except BaseException:
            self.file.close()
            raise

    def __bool__(self):
        return bool(self.count)

    def __iter__(self):
        import pickle
        try:
            for _ in range(self.count):
                yield pickle.load(self.file)
        finally:
            self.file.close()


def sequence(reader, **kwargs):
    """SSE publishes only after the complete bounded read succeeds."""
    from src.journal.reader import JournalReader
    if isinstance(reader,JournalReader) and reader._use_store():
        kinds=kwargs.get('kinds')
        values = (events(reader._project_path,kinds,**{k:kwargs[k] for k in ('run_id','agent','element','until_ts') if k in kwargs})
                  if kinds and kwargs.get('min_seq') is None and kwargs.get('since_ts') is None
                  else ordered(reader._project_path,**kwargs))
        return AtomicSequence(values)
    return list(reader.iter_events(**kwargs))
