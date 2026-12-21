"""Keep noncritical Source policies on drift; gate storage as an atomic component.

Contracts contain declarations and hashes, never executable host policy. All
layers compare the first host function, rather than another adapter's wrapper.
"""
import inspect
import hashlib
import json
import os
import types
import threading
from contextlib import contextmanager
from pathlib import Path
from .definitions import definitions

_CONTRACTS = {}
_DRIFTS = {}
_RECORDED = set()
_REPLACED = set()
_FILES = {}
_INSTALL_LOCK = threading.RLock()
_TRANSACTION = threading.local()


def check(source_root, extra_catalogs=()):
    """Check Source declarations and the wheel's receiver port without editing Source."""
    from .catalog import check as read
    from .receiver_contract import check_receiver_status
    result = read(source_root, extra_catalogs)
    mismatch = check_receiver_status()
    if mismatch is not None:
        result['mismatches'].append(mismatch)
    return result


def verify_declarations(selected, extra_catalogs=()):
    """Refuse critical drift of the declarations before any function is replaced."""
    import src
    result = check(Path(src.__file__).resolve().parents[1], extra_catalogs)
    relevant = set(selected)
    if relevant & {'journal-reads','policies','folds'}:
        relevant.add('tracestorage')
    critical = [m for m in result['mismatches'] if m['critical'] and m['component'] in relevant]
    if critical:
        _refuse_storage('tracestorage' if 'tracestorage' in selected else sorted(selected)[0], [m['function'] for m in critical])


class StorageInstallRefused(RuntimeError):
    """A complete storage component was refused before publication, or rolled back."""
    native_storage_refusal = True
    def __init__(self,component,drifted,migrated):
        self.component,self.drifted,self.migrated=component,sorted(set(drifted)),migrated
        super().__init__(component+' installation refused: '+', '.join(self.drifted))


def _refuse_storage(component,drifted):
    from .activation import installation_project
    from .paths import runtime_dir

    root = installation_project()
    migrated = (runtime_dir(root) / "tracestorage" / "events.sqlite").is_file()
    payload=dict(component=component,drifted=sorted(set(drifted)))
    try:
        if migrated:
            # No installed facade or descriptor is assumed at this boundary.
            # The owning process was authorized before preflight; write only
            # the normalized store, never a legacy fallback or a policy body.
            import spec_editor_core
            from src.journal.models import JournalEvent,now_ts
            event=JournalEvent(seq=1,ts=now_ts(),kind='native-core/refused',payload=payload)
            spec_editor_core.Tracestorage(str(root)).request('append_journal',json.dumps(dict(event=event.model_dump(mode='json'))))
        else:
            from src.journal.writer import JournalWriter
            JournalWriter(root).append('native-core/refused',payload)
    except Exception:
        import logging
        logging.getLogger(__name__).exception('Could not journal native storage refusal: %s',payload)
    raise StorageInstallRefused(component,drifted,migrated)


@contextmanager
def atomic_storage(component,bindings):
    """Validate the complete plan before changing a binding; roll back on failure."""
    with _INSTALL_LOCK:
        drifted=[]
        for target,name,replacement in bindings:
            if not allows(target,name):
                drifted.append('.'.join(_identity(target,name)))
                continue
            try:compatible=_accepts(original(inspect.getattr_static(target,name)),replacement)
            except (TypeError,ValueError,AttributeError):compatible=False
            if not compatible:
                report(_identity(target,name),_CONTRACTS.get(_identity(target,name)),None,'replacement binder does not accept host signature')
                drifted.append('.'.join(_identity(target,name)))
        if drifted:_refuse_storage(component,drifted)
        transaction=dict(component=component,critical={_identity(t,n) for t,n,_ in bindings},changes=[])
        replaced_before = set(_REPLACED)
        previous=getattr(_TRANSACTION,'active',None);_TRANSACTION.active=transaction
        try:yield
        except BaseException:
            _REPLACED.clear()
            _REPLACED.update(replaced_before)
            for target,name,descriptor,candidate,metadata,aliases,old_aliases in reversed(transaction['changes']):
                setattr(target,name,descriptor)
                if candidate is not None:
                    candidate.__dict__.clear();candidate.__dict__.update(metadata)
                if aliases is not None:aliases.clear();aliases.update(old_aliases)
            raise
        finally:_TRANSACTION.active=previous


def assign_alias(target,name,value):
    """Include already-imported aliases in the same rollback as definitions."""
    transaction=getattr(_TRANSACTION,'active',None)
    if transaction is not None:
        transaction['changes'].append((target,name,inspect.getattr_static(target,name),None,None,None,None))
    setattr(target,name,value)


def register(path):
    for row in json.loads(Path(path).read_text()):
        key = row['module'], row['qualname']
        if key in _CONTRACTS and _CONTRACTS[key] != row:
            raise ValueError('Conflicting native host contract: ' + '.'.join(key))
        _CONTRACTS[key] = row


def _function(value):
    if isinstance(value, (staticmethod, classmethod)):
        value = value.__func__
    if inspect.ismethod(value):
        value = value.__func__
    return value


def original(value):
    value = _function(value)
    while hasattr(value, '__native_core_original__'):
        value = value.__native_core_original__
    return inspect.unwrap(value)


def source_owned(target, name):
    """A proposed Source read port replaces captured bodies, even on drift.

    This marker alone never approves an optimized replacement. allows() still
    checks the reviewed baseline/ported hashes and full declared signature.
    """
    try:
        return isinstance(getattr(original(inspect.getattr_static(target,name)), '__native_source_reads__', None),dict)
    except (AttributeError, TypeError, ValueError):
        return False


def _identity(target, name):
    if isinstance(target, types.ModuleType):
        return target.__name__, name
    return target.__module__, target.__qualname__ + '.' + name


def _live(function):
    path = Path(inspect.getsourcefile(function))
    stat = path.stat()
    key = str(path), stat.st_mtime_ns, stat.st_size
    if key not in _FILES:
        # Keep only the most recent declaration set for each file.
        for old in tuple(_FILES):
            if old[0] == str(path):
                del _FILES[old]
        # A reviewed whole-file digest proves the accompanying declaration
        # metadata without reparsing a large Source module on its first read.
        # Any file change returns to the full AST checker; this is never a
        # permission to trust only the loaded function's old line numbers.
        row = _CONTRACTS.get((function.__module__, function.__qualname__))
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        verified = {}
        if row and row.get('file_sha256') == digest:
            for declaration in _CONTRACTS.values():
                if declaration.get('file') == row['file'] and declaration.get('file_sha256') == digest:
                    verified[declaration['qualname']] = declaration.get('live') or {
                        name: declaration[name] for name in ('sha256','signature','declared_signature')
                    }
        _FILES[key] = verified if function.__qualname__ in verified else definitions(path)
    elif function.__qualname__ not in _FILES[key]:
        # A recipe can refer to a Source fold not listed as a replacement.
        _FILES[key] = definitions(path)
    return _FILES[key].get(function.__qualname__)


def report(key, expected, actual, reason):
    value = dict(function='.'.join(key), reason=reason,
                 expected_hash=expected.get('sha256') if expected else None,
                 actual_hash=actual.get('sha256') if actual else None,
                 expected_signature=expected.get('signature') if expected else None,
                 actual_signature=actual.get('signature') if actual else None)
    _DRIFTS[key] = value
    return False


def allows(target, name, *, captured_hash=None):
    key = _identity(target, name)
    expected = _CONTRACTS.get(key)
    try:
        host = original(inspect.getattr_static(target, name))
        actual = _live(host)
    except (OSError, TypeError, ValueError, AttributeError, SyntaxError):
        actual = None
    if expected is None or actual is None:
        return report(key, expected, actual, 'missing host contract')
    if captured_hash is not None and captured_hash != expected['sha256']:
        return report(key, expected, actual, 'captured policy and contract disagree')
    proof=getattr(host,'__native_source_reads__',None)
    if proof is not None:
        if not isinstance(proof,dict) or proof.get('baseline')!=expected['sha256'] or proof.get('ported')!=actual['sha256'] or actual['signature']!=expected['signature']:
            return report(key,expected,actual,'Source-owned read port changed after review')
        return True
    if actual['sha256'] != expected['sha256'] or actual['signature'] != expected['signature']:
        return report(key, expected, actual, 'host declaration changed')
    return True


def _accepts(host, replacement):
    """Check real binders, ignoring copied __signature__ / annotation metadata."""
    candidate = inspect.unwrap(_function(replacement))
    if isinstance(candidate, types.FunctionType):
        candidate = types.FunctionType(candidate.__code__, candidate.__globals__,
                                       argdefs=candidate.__defaults__, closure=candidate.__closure__)
        candidate.__kwdefaults__ = _function(inspect.unwrap(replacement)).__kwdefaults__
    h = inspect.signature(host)
    r = inspect.signature(candidate, follow_wrapped=False)
    args, kwargs = [], {}
    for p in h.parameters.values():
        if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD):
            args.append(object())
        elif p.kind == p.KEYWORD_ONLY:
            kwargs[p.name] = object()
    try:
        r.bind(*args, **kwargs)
        # Host keyword callers must be accepted as well as positional callers.
        args, kwargs = [], {}
        for p in h.parameters.values():
            if p.kind == p.POSITIONAL_ONLY:
                args.append(object())
            elif p.kind in (p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY):
                kwargs[p.name] = object()
        r.bind(*args, **kwargs)
        minimal_args, minimal_kwargs = [], {}
        for p in h.parameters.values():
            if p.default is not p.empty:
                continue
            if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD):
                minimal_args.append(object())
            elif p.kind == p.KEYWORD_ONLY:
                minimal_kwargs[p.name] = object()
        r.bind(*minimal_args, **minimal_kwargs)
    except TypeError:
        return False
    for kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
        if any(p.kind == kind for p in h.parameters.values()) and not any(p.kind == kind for p in r.parameters.values()):
            return False
    return True


def replace(target, name, replacement, *, aliases=None, captured_hash=None):
    if not allows(target, name, captured_hash=captured_hash):
        transaction=getattr(_TRANSACTION,'active',None)
        if transaction is not None and _identity(target,name) in transaction['critical']:
            _refuse_storage(transaction['component'],['.'.join(_identity(target,name))])
        return False
    key = _identity(target, name)
    descriptor = inspect.getattr_static(target, name)
    previous = getattr(target, name)
    host = original(descriptor)
    candidate = _function(replacement)
    try:
        compatible = _accepts(host, candidate)
    except (TypeError, ValueError, AttributeError):
        compatible = False
    if not compatible:
        transaction=getattr(_TRANSACTION,'active',None)
        if transaction is not None and key in transaction['critical']:
            report(key,_CONTRACTS[key],_live(host),'replacement binder does not accept host signature')
            _refuse_storage(transaction['component'],['.'.join(key)])
        return report(key, _CONTRACTS[key], _live(host), 'replacement binder does not accept host signature')
    if hasattr(candidate, '__native_core_original__') and candidate.__native_core_original__ is not host:
        # A facade may implement two distinct host entry points. Each binding
        # needs its own host anchor (append_event and _append_event, for example).
        old = candidate
        candidate = types.FunctionType(old.__code__, old.__globals__, old.__name__, old.__defaults__, old.__closure__)
        candidate.__kwdefaults__ = old.__kwdefaults__
        candidate.__annotations__ = old.__annotations__
        candidate.__dict__.update(old.__dict__)
        candidate.__module__, candidate.__qualname__ = old.__module__, old.__qualname__
    transaction=getattr(_TRANSACTION,'active',None)
    if transaction is not None:
        transaction['changes'].append((target,name,descriptor,candidate,dict(candidate.__dict__),aliases,dict(aliases) if aliases is not None else None))
    candidate.__native_core_original__ = host
    if isinstance(descriptor, staticmethod):
        replacement = staticmethod(candidate)
    elif isinstance(descriptor, classmethod):
        replacement = classmethod(candidate)
    else:
        replacement = candidate
    setattr(target, name, replacement)
    if aliases is not None:
        aliases[previous] = getattr(target, name)
    _REPLACED.add('.'.join(key))
    return True


def flush_diagnostics():
    """Journal after installation, once per distinct drift; retain failed writes."""
    root = os.environ.get('SE_CORE_COPY') or os.environ.get('SPEC_EDITOR_PROJECT')
    if not root:
        return
    for row in tuple(_DRIFTS.values()):
        token = json.dumps(row, sort_keys=True)
        if token in _RECORDED:
            continue
        try:
            from src.journal.models import JournalEvent, now_ts
            event = JournalEvent(seq=1, ts=now_ts(), kind='native-core/policy-drift', payload=row)
            from .paths import runtime_dir

            if (runtime_dir(root) / "tracestorage" / "events.sqlite").is_file():
                # The diagnostic does not depend on a potentially stale writer facade.
                from .tracestorage import request
                request(root, 'append_journal', event=event.model_dump(mode='json'))
            else:
                from src.journal.writer import JournalWriter
                JournalWriter(Path(root)).append(event.kind, event.payload)
        except Exception:
            # Installation continues. The receiving checker remains an activation gate.
            continue
        _RECORDED.add(token)
    _FILES.clear()


def diagnostics():
    return list(_DRIFTS.values())


register(Path(__file__).with_name('contracts.json'))
