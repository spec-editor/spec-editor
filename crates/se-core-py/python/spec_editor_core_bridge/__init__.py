"""Explicit, staged installation; import alone never patches the application."""
import importlib.util
import os
from datetime import date, datetime, timedelta, timezone
from .install import install_core
from .activation import live_install_allowed

LEGACY_COMPONENTS = frozenset({'model', 'journal-reads', 'policies', 'folds'})
COMPONENTS = LEGACY_COMPONENTS
SUPPORTED_COMPONENTS = COMPONENTS | {'tracestorage', 'model-history', 'code-index'}
CODE_INDEX_CUTOVER_MAX_DAYS = 3
CODE_INDEX_SWITCHED_AT_ENV = 'SPEC_EDITOR_CODE_INDEX_SWITCHED_AT'


def _parse_cutover_timestamp(value):
    if isinstance(value, datetime):
        return (
            value.replace(tzinfo=timezone.utc)
            if value.tzinfo is None
            else value.astimezone(timezone.utc)
        )
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=timezone.utc)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError('code-index switch date must not be empty')
        if text.endswith('Z'):
            text = text[:-1] + '+00:00'
        parsed = datetime.fromisoformat(text)
        return (
            parsed.replace(tzinfo=timezone.utc)
            if parsed.tzinfo is None
            else parsed.astimezone(timezone.utc)
        )
    raise ValueError(f'invalid code-index switch date: {value!r}')


def _python_code_index_present():
    try:
        return importlib.util.find_spec('src.code_index.bindings') is not None
    except (ModuleNotFoundError, ValueError):
        return False


def enforce_code_index_cutover_window(
    switched_at,
    *,
    now=None,
    python_present=None,
    rust_active=True,
    max_days=CODE_INDEX_CUTOVER_MAX_DAYS,
    strict=True,
):
    """Enforce the 3-day Python/Rust code-index coexistence limit after switch."""
    if max_days < 0:
        raise ValueError('max_days must be non-negative')
    py_present = (
        _python_code_index_present()
        if python_present is None
        else bool(python_present)
    )
    switched_dt = _parse_cutover_timestamp(switched_at) if switched_at is not None else None
    switched_iso = switched_dt.isoformat() if switched_dt is not None else None
    if not rust_active:
        return {
            'allowed': True,
            'coexisting': False,
            'expired': False,
            'retired': not py_present,
            'switched_at': switched_iso,
            'elapsed_days': 0.0,
            'remaining_days': float(max_days),
            'max_days': max_days,
            'reason': None,
        }
    now_dt = _parse_cutover_timestamp(now) if now is not None else datetime.now(timezone.utc)
    elapsed = now_dt - switched_dt if switched_dt is not None else timedelta(0)
    elapsed_days = elapsed.total_seconds() / 86400.0
    if not py_present:
        return {
            'allowed': True,
            'coexisting': False,
            'expired': False,
            'retired': True,
            'switched_at': switched_iso,
            'elapsed_days': elapsed_days,
            'remaining_days': 0.0,
            'max_days': max_days,
            'reason': None,
        }
    if switched_dt is None:
        return {
            'allowed': True,
            'coexisting': True,
            'expired': False,
            'retired': False,
            'switched_at': None,
            'elapsed_days': 0.0,
            'remaining_days': float(max_days),
            'max_days': max_days,
            'reason': None,
        }
    limit = timedelta(days=max_days)
    expired = elapsed > limit
    remaining_days = max(0.0, (limit - elapsed).total_seconds() / 86400.0)
    if expired:
        reason = (
            f'code-index cutover window expired ({elapsed_days:.2f}d > {max_days}d '
            f'since {switched_iso}): retire Python code-index implementation'
        )
        if strict:
            raise RuntimeError(reason)
        return {
            'allowed': False,
            'coexisting': True,
            'expired': True,
            'retired': False,
            'switched_at': switched_iso,
            'elapsed_days': elapsed_days,
            'remaining_days': 0.0,
            'max_days': max_days,
            'reason': reason,
        }
    return {
        'allowed': True,
        'coexisting': True,
        'expired': False,
        'retired': False,
        'switched_at': switched_iso,
        'elapsed_days': elapsed_days,
        'remaining_days': remaining_days,
        'max_days': max_days,
        'reason': None,
    }


def components(value=None, *, switched_at=None, now=None, python_present=None):
    value = os.environ.get('SPEC_EDITOR_NATIVE_CORE', '') if value is None else value
    value = value.strip().lower()
    if value in {'', '0', 'false', 'no', 'off'}:
        return frozenset()
    if value in {'1', 'true', 'yes', 'all'}:
        return LEGACY_COMPONENTS
    selected = frozenset(part.strip() for part in value.split(','))
    if 'journal-cache' in selected:
        raise ValueError('journal-cache was retired; select model,journal-reads,folds')
    unknown = selected - SUPPORTED_COMPONENTS
    if unknown:
        raise ValueError('Unknown SPEC_EDITOR_NATIVE_CORE component(s): ' + ', '.join(repr(name) for name in sorted(unknown)))
    if 'code-index' in selected:
        effective_switched_at = (
            os.environ.get(CODE_INDEX_SWITCHED_AT_ENV)
            if switched_at is None
            else switched_at
        )
        if effective_switched_at is not None and str(effective_switched_at).strip():
            enforce_code_index_cutover_window(
                effective_switched_at,
                now=now,
                python_present=python_present,
                rust_active=True,
                strict=True,
            )
    if 'model-history' in selected:
        selected |= {'tracestorage'}
    if selected & {'policies','folds'} and not selected & {'journal-reads','tracestorage'}:
        raise ValueError('SPEC_EDITOR_NATIVE_CORE: policies/folds requires journal-reads or tracestorage')
    return selected

def install(*, confirm_live=False, build_receipt=None, extra_catalogs=()) -> bool:
    selected = components()
    if not selected:
        return False
    install_core(selected, confirm_live=confirm_live, build_receipt=build_receipt, extra_catalogs=extra_catalogs)
    return True

def element_history(project_path, element_id, limit=100):
    from .history import element_history as read
    return read(project_path, element_id, limit)

def element_version(project_path, element_id, version):
    from .history import element_version as read
    return read(project_path, element_id, version)

def model_state_at(project_path, *, seq=None, ts=None, schema=None):
    from .history import model_state_at as read
    return read(project_path, seq=seq, ts=ts, schema=schema)

def model_history_status(project_path):
    from .history import model_history_status as read
    return read(project_path)
