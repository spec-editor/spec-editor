"""Opt-in query/fold ports called by Source-owned policies.

Recipes and state adapters belong to the caller. This module contains no
delivery rules, projection keys or function-body captures.
"""
import json
from .install import _INSTALLED


def available():
    return bool(_INSTALLED & {'policies','folds'})


def guarded_recipe(projection, build, expected_fold):
    """Use a Source-owned recipe only while its reference fold still matches.

    The builder and all recipe decisions belong to Source. Its declared fold
    hash needs no catalog of copied policies or plugin installation order.
    """
    if not available():
        return None
    import inspect
    from .contracts import original, _live, _identity, report, flush_diagnostics
    cls=type(projection)
    try:
        actual=_live(original(inspect.getattr_static(cls,'fold')))
    except (AttributeError,OSError,TypeError,ValueError,SyntaxError):
        actual=None
    if actual is None or actual['sha256']!=expected_fold:
        report(_identity(cls,'fold'),{'sha256':expected_fold},actual,'Source-owned recipe reference fold changed')
        flush_diagnostics()
        return None
    return build()

def guarded_read(function, build):
    """Source supplies the read recipe; a changed reference stays on full reads."""
    if not available():return None
    from .contracts import original,_live,_CONTRACTS,report,flush_diagnostics
    function=original(function);key=(function.__module__,function.__qualname__)
    expected=_CONTRACTS.get(key)
    proof=getattr(function,'__native_source_reads__',None)
    try:actual=_live(function)
    except (AttributeError,OSError,TypeError,ValueError,SyntaxError):actual=None
    if not expected or not isinstance(proof,dict) or proof.get('baseline')!=expected['sha256'] or not actual or actual['sha256']!=proof.get('ported') or actual['signature']!=expected['signature']:
        report(key,expected,actual,'Source-owned selected read reference changed')
        flush_diagnostics()
        return None
    return build()


def small_answer(project_path, kinds, **recipe):
    """None means inactive; any active answer (including zero) is preserved."""
    if not available():
        return None
    from .answers import snapshot
    return snapshot(project_path, kinds).answer(**recipe)


def project(project_path, recipe, state, query):
    """Return (folded state, stored count, eligible pending) at one watermark.

    The caller owns cache validity, persistence, progress and pending folding.
    Python pending rows are deliberately left to its live reducer.
    """
    if not available():
        return None
    from src.tracing import drain_op_events
    from src.journal import store
    from .journal import index
    drain_op_events()
    native = index(project_path)
    head = native.last_seq()
    query = dict(query, sequence_order=True, max_seq=min(query.get('max_seq', head), head))
    lower = max(query.get('min_seq') or 0, state.get('last_seq', 0) + 1)
    pending = []
    for offset, event in enumerate(tuple(store._pending.get(store._pending_key(project_path), ())), 1):
        event = event.model_copy(update={'seq': head + offset})
        if event.seq < lower or event.ts < (query.get('since_ts') or '') or event.ts > (query.get('until_ts') or '\U0010ffff'):
            continue
        if query.get('kinds') is not None and event.kind not in query['kinds']:
            continue
        pending.append(event)
    result = native.project(json.dumps(recipe), json.dumps(state), json.dumps(query))
    count = native.stats()['projection_profile']['rows']
    return result, count, pending
