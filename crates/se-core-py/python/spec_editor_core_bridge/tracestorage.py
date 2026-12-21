"""Signature-preserving facades; normalized persistence lives entirely in Rust."""
import contextvars
import json
import os
import threading
import time
from pathlib import Path
import spec_editor_core

_STORES = {}
_LOCK = threading.RLock()
_OBSERVATION = contextvars.ContextVar('tracestorage_observation', default=None)

def storage(project_path):
    key = str(Path(project_path).resolve())
    with _LOCK:
        if key not in _STORES:
            from .activation import require_access
            require_access(project_path)
            _STORES[key] = spec_editor_core.Tracestorage(key)
        return _STORES[key]

def request(project_path, command, **arguments):
    return storage(project_path).request(command, json.dumps(arguments, ensure_ascii=False, default=str))

def append_event(project_path, event):
    from src.journal import store
    from src.journal.models import JournalEvent
    store.append_stored.set(False)
    # Writer identity/foreign-version decisions belong to the current Source.
    # Refusal must happen before any native open, continuity check or append.
    stamped = store.guard_journal_owner(project_path, event)
    if stamped is None:
        return event
    value = stamped.model_dump(mode='json')
    observation = _OBSERVATION.get() or getattr(event,'_tracestorage_observation',None)
    if observation and observation['event'] == stamped.kind:
        value['observation'] = observation
    from . import receiver
    if receiver.enabled(project_path):
        try:
            result = receiver.append_guarded(project_path,stamped,observation=value.get('observation'))
        except Exception as exc:
            if value.get('observation') is not None and 'operation owner must be a known model leaf' in str(exc):
                result = receiver.append_guarded(project_path,stamped,observation=None)
            else:
                raise
        if stamped.kind in {'element/changed','status/transition'} or stamped.kind.startswith('relationship/'):
            from .history import advance
            advance(project_path)
        return result
    try:
        import time
        deadline = store.busy_deadline.get()
        timeout_ms = max(1,int((deadline-time.monotonic())*1000)) if deadline is not None else 5000
        try:
            result = request(project_path, 'append_journal', event=value, busy_timeout_ms=timeout_ms)
        except Exception as exc:
            if value.get('observation') is not None and 'operation owner must be a known model leaf' in str(exc):
                plain = {k: v for k, v in value.items() if k != 'observation'}
                result = request(project_path, 'append_journal', event=plain, busy_timeout_ms=timeout_ms)
            else:
                raise
    except Exception as exc:
        if 'continuity' in str(exc):
            from src.journal.writer import report_journal_write_refused, JournalContinuityError
            store.record_refused_write()
            report_journal_write_refused(project_path, exc)
            raise JournalContinuityError(str(exc)) from exc
        if 'locked' in str(exc):
            store.record_lock_wait()
        raise
    store.append_stored.set(True)
    if stamped.kind in {'element/changed', 'status/transition'} or stamped.kind.startswith('relationship/'):
        from .history import advance
        advance(project_path)
    return JournalEvent.model_construct(**result)

def append_op_events(project_path, records):
    from src.journal import store
    if any(not r.get('element_id') or not r.get('operation') for r in records):
        raise ValueError('op event needs a non-empty element_id and operation')
    from . import receiver
    if receiver.enabled(project_path):
        try:
            store.send_op_events_with_leaf_isolation(
                lambda batch: receiver.append_operations(project_path, batch),
                records,
            )
        except Exception as exc:
            store.report_error_once('append_op_event',exc)
            from src.tracing import _count_telemetry_drop
            for row in records:_count_telemetry_drop(project_path,str(row['event']),exc)
        return
    # Batch validation precedes all writes; the native batch command is atomic.
    rows = [{**{k:r.get(k) for k in store.OP_EVENT_FIELDS},**{k:r[k] for k in ('trace_id','actor_user','source') if k in r}} for r in records]
    for row in rows:
        from src.journal.models import now_ts
        row['ts'] = row['ts'] or now_ts()
        row['host'] = row['host'] or store.default_host(project_path)
    try:
        store.send_op_events_with_leaf_isolation(
            lambda batch: request(project_path, 'append_operations', events=batch),
            rows,
        )
    except Exception as exc:
        store.report_error_once('append_op_event', exc)
        from src.tracing import _count_telemetry_drop
        for row in rows:
            _count_telemetry_drop(project_path, str(row['event']), exc)

def append_op_event(project_path, record):
    return append_op_events(project_path, [record])

def journal_size(project_path):
    v = request(project_path, 'continuity')
    return v['count'], v['last_seq']

def _ensure_continuity(self):
    if not self._check_continuity:
        return
    from src.journal.writer import JournalContinuityError, report_journal_write_refused
    try:
        request(self._project_path, 'continuity')
    except Exception as exc:
        error = JournalContinuityError(str(exc))
        report_journal_write_refused(self._project_path, error)
        raise error from exc

def drain_journal_spill(project_path):
    storage(project_path)
    return 0

def archive_hot_events(project_path, hours=24):
    # Delivery uses three days; operation retention is severity based.
    result = request(project_path, 'retain')
    return result['archived'] + result['removed']

def migrate_journal_store(project_path):
    # A runtime activation command may verify, never implicitly migrate live data.
    v = request(project_path, 'stats')
    return {'events':v['counts']['journal_live'], 'enabled':True}

def migrate_op_events(project_path):
    storage(project_path)
    return {'columns':0,'populated':0,'archived':0}

def index_new(self):
    # Migration and each committed append update FTS in the same transaction.
    # There is no deferred indexing work and sequence gaps are not row counts.
    self._last_indexed_seq = request(self._project_path, 'continuity')['last_seq']
    return 0

def search(self, query, k=5):
    keys = ('seq','ts','kind','agent','elements','payload')
    return [{key:v.get(key) for key in keys} for v in request(self._project_path, 'search', query=(query or '').strip(), k=max(0,k))]

def seqs_for_elements(self, elements):
    return set(request(self._project_path, 'subject_sequences', elements=sorted({e for e in elements if e})))

def emit_op_event(event, level, message, payload=None, *, element_id=None, operation=None, element_in_model=False, **fields):
    from src import tracing as t
    from src.journal import store
    from src.journal.models import _KIND_PATTERN
    project = t._bound_project(element_id or operation)
    if not element_id:
        current = t._current_element.get()
        if current is None:
            raise ValueError('emit_op_event: element id required')
        element_id, marker_op = current
        operation = marker_op or operation
    elif '.' in element_id:
        element_id, _, address_op = element_id.partition('.')
        operation = address_op or operation
    if not operation:
        raise ValueError('emit_op_event: operation name required')
    if not element_in_model and t._model_has_element(element_id) is False and t._implements_mode() == 'strict':
        raise ValueError(f"emit_op_event: element '{element_id}' is not in the model")
    if not _KIND_PATTERN.match(str(event)):
        store.record_dropped_event(str(event), ValueError('Invalid event kind: expected namespace/name'))
        return None
    fields['project_path'] = str(project)
    journaled = bool(fields.get('delivery') or fields.get('telemetry'))
    effective = fields['trace_level'] if 'trace_level' in fields else t.get_trace(element_id)
    admitted = t._level_index(level) <= t._level_index(effective)
    if not journaled and not admitted:
        return None
    record = dict(element_id=element_id, operation=operation, event=event, level=level, message=message,
                  run_id=fields.get('run_id') or t._run_id.get(), span_id=fields.get('span_id') or t._span_id.get(),
                  parent_span_id=fields.get('parent_span_id'), trace_id=fields.get('trace_id'),
                  outcome=fields.get('outcome'), duration_ms=fields.get('duration_ms'), payload=payload,
                  host=fields.get('host') or os.environ.get('SPEC_EDITOR_HOST') or store.default_host(project), actor_user=fields.get('actor_user'))
    from src.utils.log_signature import SIGNATURE_KEY, log_signature
    signature = log_signature(element_id, event, message, level)
    if signature is not None:
        record[SIGNATURE_KEY] = signature
    record['runtime_visible'] = admitted
    if journaled:
        # One physical observation supplies delivery and runtime views.
        observation = {k:v for k,v in record.items() if k != 'payload'}
        observation['delivery'] = bool(fields.get('delivery'))
        observation['payload_shape'] = 'mapping' if isinstance(payload,dict) else 'other'
        if isinstance(payload,dict):
            observation['payload_keys'] = list(payload)
            observation['payload_overrides'] = {k:payload[k] for k in ('project','copy') if k in payload}
        else:
            observation['other_payload'] = payload
        token = _OBSERVATION.set(observation)
        try:
            t._write_delivery_event(event, payload, fields)
        finally:
            _OBSERVATION.reset(token)
        return None
    if t._admit_op_event(project):
        append_op_event(project, record)
    return None

def bindings():
    """One installation plan used by both preflight and publication."""
    from src.journal import store, writer, continuity
    from src.memory.episodic import EpisodicProvider
    from src import tracing
    from src.mcp import runtime_tools
    from src.storage import trace_config
    result=[]
    for module,names in [(store,('append_event','_append_event','append_op_event','append_op_events','drain_journal_spill','spill_event','archive_hot_events','migrate_journal_store','migrate_op_events','migrate_schema')),
                         (tracing,('emit_op_event',)),(runtime_tools,('query_runtime','summarize_runtime','_fetch')),(trace_config,('set_trace','get_trace','list_trace')),(continuity,('journal_size','check_journal_continuity'))]:
        for name in names:
            result.append((module,name,append_event if name=='_append_event' else globals()[name]))
    result.extend([
        (writer.JournalWriter,'_ensure_continuity',_ensure_continuity),
        (continuity,'record_write',lambda project_path,seq: None),
        (continuity,'save_marker',lambda project_path: request(project_path,'continuity')),
        (continuity,'journal_matches_marker',lambda project_path: bool(request(project_path,'continuity'))),
        (store,'add_pending',add_pending),
        (store,'is_enabled',lambda project_path: bool(storage(project_path))),
        (store,'journal_owner_pid',lambda project_path: None),
        (store,'take_store_ownership',lambda project_path: None),
        (store,'claim_journal_writer',lambda project_path: True)])
    previous_outcome=tracing._log_writer_outcome
    def writer_outcome(item,outcome,exc):
        return previous_outcome(item,'written after retry' if outcome=='spilled' else outcome,exc)
    result.append((tracing,'_log_writer_outcome',writer_outcome))
    result.extend((EpisodicProvider,name,globals()[name]) for name in ('index_new','search','seqs_for_elements'))
    return result


def install(*, extra_catalogs=()):
    # Even a direct internal entry must use the complete component gate.
    from .install import install_core,_ALIASES
    install_core({'tracestorage'},extra_catalogs=extra_catalogs)
    return dict(_ALIASES)


def _install_bindings(plan):
    """Apply the plan inside install_core's validated transaction."""
    from .contracts import replace
    from .activation import installation_project
    storage(installation_project())
    from src.journal import store
    global _ADD_PENDING
    _ADD_PENDING=store.add_pending
    aliases={}
    for module,name,replacement in plan:
        replace(module,name,replacement,aliases=aliases)
    return aliases

def query_runtime(project_path, *, element=None, operation=None, outcome=None, run_id=None, level=None, since=None, until=None, exclude_events=None, event=None, signature=None, limit=200, cursor=None):
    try:
        limit = int(limit) if limit else 200
    except (TypeError,ValueError):
        limit=200
    limit=max(1,min(limit,2000))
    return request(project_path, 'op_query', element=element, operation=operation, outcome=outcome, run_id=run_id, level=level, since=since, until=until, exclude_events=exclude_events, event=event, signature=signature, limit=limit, cursor=cursor)

def summarize_runtime(project_path, *, element=None, run_id=None, since=None, until=None, bin_seconds=60):
    try:
        bin_seconds = int(bin_seconds) if bin_seconds else 60
    except (TypeError,ValueError):
        bin_seconds=60
    bin_seconds=max(1,bin_seconds)
    result = request(project_path, 'runtime_summary', element=element, run_id=run_id, since=since, until=until, bin_seconds=bin_seconds)
    result['outcomes'] = dict(result.pop('outcome_pairs'))
    return result

def _fetch(project_path, clauses, params, *, limit, before=None):
    # The remaining runtime_trace caller requests one run. Other public reads
    # use query_runtime's named native filters.
    if clauses != ['run_id = ?'] or len(params) != 1:
        raise ValueError('Unsupported runtime caller shape; use native named filters')
    result = query_runtime(project_path, run_id=params[0], limit=limit, cursor=before)
    return result['events'], result['next_cursor'] is not None

def _trace_request(project_path, command, **arguments):
    try:
        return request(project_path, command, **arguments)
    except Exception as exc:
        from src.storage.trace_config import TraceStorageUnavailableError
        raise TraceStorageUnavailableError(f'tracestorage unavailable: {exc}') from exc


def set_trace(project_path, *, element, host, level, flag=True, ttl=None):
    if level not in ('error','warn','info','debug','trace'):
        return {'error':f'unknown trace level: {level}'}
    if ttl is not None and ttl<=0:
        return {'error':'ttl must be positive'}
    if level in ('debug','trace') and not ttl:
        return {'error':'ttl is required for trace levels below info'}
    _trace_request(project_path,'set_trace',element=element,host=host,level=level,flag=flag,ttl_ms=int(ttl*1000) if ttl else None,now_ms=int(time.time()*1000))
    return dict(element=element,host=host,level=level,flag=bool(flag),ttl=ttl)

def get_trace(project_path, *, element, host):
    rows=_trace_request(project_path,'trace_settings',element=element,host=host,now_ms=int(time.time()*1000))
    if not rows:
        return dict(element=element,host=host,level=None,flag=None)
    value=rows[0]
    if value['ttl_expires_ms'] is None:
        value.pop('ttl_expires_ms')
    return value

def list_trace(project_path,host=None):
    return _trace_request(project_path,'trace_settings',host=host,now_ms=int(time.time()*1000))

def check_journal_continuity(project_path):
    try:
        request(project_path,'continuity')
        return True
    except Exception as exc:
        from src.journal.writer import report_journal_write_refused
        report_journal_write_refused(project_path,exc)
        return False


def spill_event(project_path,event):
    # Compatibility drain boundary: only report success after a direct durable
    # Rust append. A failure keeps the original queue item and pending overlay.
    append_event(project_path,event)


def add_pending(project_path,event):
    observation=_OBSERVATION.get()
    if observation is not None:
        object.__setattr__(event,'_tracestorage_observation',observation)
    return _ADD_PENDING(project_path,event)


def migrate_schema(project_path,conn):
    storage(project_path)
    return False
