"""Install captured policies with bounded read seams and original signatures."""
import inspect
import json
from pathlib import Path
from .streams import events, iter_events, sequence

_INSTALLED = set()
ACTIVE_BATCHES = frozenset({1, 2, 3, 4, 5, 6})

def entries(path):
    """Retired packages keep declaration proofs, never executable captures."""
    path=Path(path)
    if not path.is_file():path=path.with_suffix('.declarations.json')
    return json.loads(path.read_text())


def _read(reader, **kwargs):
    if hasattr(reader, '_project_path') and hasattr(reader, '_use_store'):
        return iter_events(reader, **kwargs)
    return reader.iter_events(**kwargs)


def install(path, prefixes, batches=None):
    import importlib
    from .install import _ALIASES, rewrite_imports
    from .contracts import allows, replace, source_owned
    for entry in entries(path):
        key = (str(path), entry['module'], entry['qualname'])
        if key in _INSTALLED or (batches is not None and entry['batch'] not in batches):
            continue
        module = importlib.import_module(entry['module'])
        target = module
        parts = entry['qualname'].split('.')
        for part in parts[:-1]:
            target = getattr(target, part)
        if source_owned(target,parts[-1]):
            # Keep the current Source function. Validate for drift diagnostics,
            # but never restore a captured body over its owned read port.
            allows(target,parts[-1],captured_hash=entry['sha256'])
            _INSTALLED.add(key)
            continue
        if not allows(target, parts[-1], captured_hash=entry['sha256']):
            continue
        if 'source' not in entry:
            # A retired package can only run the live Source policy.
            continue
        descriptor = inspect.getattr_static(target, parts[-1])
        original = getattr(target, parts[-1])
        if isinstance(descriptor, classmethod):
            original = descriptor.__func__
        namespace = {}
        module.__dict__.update(_native_events=events, _native_iter=_read, _native_sequence=sequence)
        exec(compile('from __future__ import annotations\n' + entry['source'], str(path), 'exec'), vars(module), namespace)
        replacement = namespace[parts[-1]]
        replacement.__annotations__ = original.__annotations__
        replacement.__defaults__ = original.__defaults__
        replacement.__kwdefaults__ = original.__kwdefaults__
        replacement.__module__ = original.__module__
        replacement.__qualname__ = original.__qualname__
        replacement.__dict__.update({k:v for k,v in original.__dict__.items() if k!='__wrapped__'})
        requirement=getattr(original,'__implements__',None)
        if requirement:
            from src.tracing import implements
            replacement=implements(requirement)(replacement)
        if replace(target, parts[-1], replacement, aliases=_ALIASES, captured_hash=entry['sha256']):
            _INSTALLED.add(key)
    rewrite_imports(prefixes)
