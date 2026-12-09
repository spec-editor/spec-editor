"""ContentStore method ports. Source retains its class, signatures and kill switch.

Existing instances work after installation. No file is written or materialized
by reads; namespace/suffix aliases preserve the original public addressing.
"""
import os
import re
import threading
from pathlib import Path
from .paths import resolve

_STORES = {}
_LOCK = threading.RLock()
_HASH = re.compile(r'^[0-9a-f]{64}$')


def bindings():
    """Source facade methods are critical even though their identities stay put."""
    from src.storage.content_store import ContentStore
    return [(ContentStore,name,getattr(ContentStore,name)) for name in ('put','get','get_ext','exists')]


def enabled():
    from .install import _INSTALLED
    # Storage cut-over survives disabling the optional history projection.
    return 'content-store' in _INSTALLED


def _store(owner, readonly=True):
    import spec_editor_core
    key = (os.getpid(), resolve(owner._project_path), readonly)
    with _LOCK:
        native = _STORES.get(key)
        if native is None:
            native = spec_editor_core.ContentStore(key[1], readonly=readonly)
            _STORES[key] = native
    return native


def _namespace(owner):
    return str(Path(owner._dir).relative_to(Path(owner._project_path) / 'journal'))


def _aliases(owner, sha):
    if not isinstance(sha, str) or not _HASH.fullmatch(sha):
        return []
    return _store(owner).aliases(_namespace(owner), sha)


def put(owner, data, *, suffix='.md', ext='bin'):
    if not owner.enabled:
        return None
    if isinstance(data, str):
        raw = data.encode('utf-8')
        alias = suffix
    else:
        raw = bytes(data)
        sha = owner.hash_of(raw)
        if any(value.startswith('.') for value in _aliases(owner, sha)):
            return sha
        # Same extension rules as Source's public bytes-mode API.
        ext = (ext or '').lstrip('.').lower()
        alias = '.' + (ext if re.fullmatch(r'[a-z0-9]{1,8}', ext) else 'bin')
    return _store(owner, readonly=False).put(_namespace(owner), alias, raw)


def get(owner, sha, *, mode='text', suffix='.md'):
    aliases = _aliases(owner, sha)
    if not (suffix in aliases if mode == 'text' else any(a.startswith('.') for a in aliases)):
        return None
    raw = _store(owner).get(sha)
    if raw is None or mode != 'text':
        return raw
    return raw.decode('utf-8').replace('\r\n', '\n').replace('\r', '\n')


def put_many(owner, texts, *, suffix='.md'):
    """One authorized batch for the explicit owner rebase, preserving SHA keys."""
    if not owner.enabled:
        raise RuntimeError('Journal is disabled; refusing content batch')
    return _store(owner, readonly=False).put_many(_namespace(owner), suffix,
        [text.encode('utf-8') for text in texts])


def get_ext(owner, sha):
    aliases = [a for a in _aliases(owner, sha) if a.startswith('.')]
    # Path.suffix matches the old glob's selected filename, including .tar.gz.
    return Path('digest' + aliases[0]).suffix.lstrip('.') if aliases else None


def exists(owner, sha, *, mode='text', suffix='.md'):
    aliases = _aliases(owner, sha)
    return suffix in aliases if mode == 'text' else any(a.startswith('.') for a in aliases)
