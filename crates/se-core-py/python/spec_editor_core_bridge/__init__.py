"""Explicit, staged installation; import alone never patches the application."""
import os
from .install import install_core
from .activation import live_install_allowed

LEGACY_COMPONENTS = frozenset({'model', 'journal-reads', 'policies', 'folds'})
COMPONENTS = LEGACY_COMPONENTS
SUPPORTED_COMPONENTS = COMPONENTS | {'tracestorage', 'model-history'}

def components(value=None):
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
