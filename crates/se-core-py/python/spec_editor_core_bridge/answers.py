"""Generic small-answer snapshots. No domain rules or decoded-event cache."""
import json
import threading
import weakref
from pathlib import Path
from . import journal

_LOCK = threading.RLock()
_VIEWS = {}

def snapshot(project_path, kinds):
    """Mirror cold/tail eligibility without populating Python event lists.

    Existing Python-cache watermarks take precedence when another reader used
    the same kind. A targeted memo invalidation leaves these watermarks alone;
    project/global invalidation changes the native generation and clears them.
    """
    from src.journal import seq_cache, store
    from src.journal.reader import hot_window_since
    from src.tracing import drain_op_events
    root = str(Path(project_path).resolve())
    native = journal.index(project_path, _resolved=root)
    last = native.last_seq()  # Sample before copying pending, as in the source.
    wanted = tuple(dict.fromkeys(kinds))
    with _LOCK:
        state = _VIEWS.get(root)
        if state is None or state[0]() is not native:
            state = (weakref.ref(native), {})
            _VIEWS[root] = state
        seen = state[1]
        with seq_cache._LOCK:
            source = seq_cache._STORES.get(root)
            previous = {}
            for kind in wanted:
                marks = [seen.get(kind)]
                if source is not None:
                    marks.append(source.read_seq.get(kind))
                previous[kind] = max((n for n in marks if n is not None), default=None)
        cutoff = hot_window_since()
        reading = {k for k in wanted if previous[k] is None or previous[k] < last}
        # A warm Python kind read does not drain telemetry. A cold/tail read
        # can commit rows while draining, after sampling its cache watermark.
        if reading:
            drain_op_events()
        read_last = native.last_seq() if reading else last
        pending = []
        for offset, event in enumerate(list(store._pending.get(root, ())), 1):
            old = previous.get(event.kind)
            if event.kind in wanted and (old is None or old < last) and (old is not None or event.ts >= cutoff):
                pending.append(event.model_copy(update={'seq': read_last+offset}).model_dump(mode='json'))
        marks = {k:max(last, previous[k] if previous[k] is not None else last) for k in wanted}
        seen.update(marks)
        with journal._LOCK:
            # last/read_last already loaded this bounded membership. A second
            # refresh could only add rows beyond the snapshot's upper bounds.
            query = {'kinds':wanted,'hot':True}
            query['max_seq'] = max([read_last, *marks.values()])
            query['kind_max_seq'] = {k:read_last if k in reading else marks[k] for k in wanted}
    return Snapshot(project_path, native, query, pending)

class Snapshot:
    def __init__(self, root, native, query, pending):
        self.root, self.native, self.query, self.pending = root, native, query, pending

    def answer(self, *, op='rows', keys=(), values=(), filter=None, order=None, select=None, select_many=None, include_first=False, having=None, finish=None):
        recipe = dict(op=op, keys=list(keys), values=list(values), filter=filter, order=order, select=select, select_many=select_many, include_first=include_first, having=having, finish=finish)
        return self.native.answer(json.dumps(self.query), json.dumps(recipe), json.dumps(self.pending), refresh=False)

    def events(self, rows):
        """Box only the selected answer, preserving public JournalEvent types."""
        from src.journal.models import JournalEvent
        ids = {r['seq'] for r in rows}
        query = dict(self.query, seqs=sorted(ids))
        values = self.native.query(json.dumps(query)) if ids else []
        values.extend(e for e in self.pending if e['seq'] in ids)
        return [JournalEvent.model_construct(**e) for e in sorted(values, key=lambda e:e['seq'])]
