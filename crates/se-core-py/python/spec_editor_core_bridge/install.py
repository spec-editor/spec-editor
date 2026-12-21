"""Component installation is additive and idempotent within a fresh process."""
import sys
_INSTALLED = set()
_ALIASES = {}

def install_core(selected, *, confirm_live=False, build_receipt=None, extra_catalogs=()):
    from .contracts import _INSTALL_LOCK, _REPLACED, diagnostics
    with _INSTALL_LOCK:
        _install_core_locked(selected,confirm_live=confirm_live,build_receipt=build_receipt,extra_catalogs=extra_catalogs)
        return dict(installed=sorted(_INSTALLED), replaced=sorted(_REPLACED),
                    refused_by_guard=sorted(row['function'] for row in diagnostics()))


def _install_core_locked(selected, *, confirm_live=False, build_receipt=None, extra_catalogs=()):
    # Source's config resolver calls this entry directly with explicit names.
    # It needs the same validation/dependency expansion as install().
    from . import components
    selected = components(','.join(sorted(selected)))
    if not selected:
        return
    if selected:
        from .activation import installation_project, require_access
        require_access(installation_project(), confirm_live=confirm_live, build_receipt=build_receipt)
        if 'tracestorage' in selected:
            from .activation import require_drained_legacy_spill
            require_drained_legacy_spill(installation_project())
    from .contracts import replace,flush_diagnostics,verify_declarations
    pending = set(selected) - _INSTALLED
    verify_declarations(selected, extra_catalogs)
    if not pending:
        return
    content_ready = False
    if 'tracestorage' in selected:
        import spec_editor_core
        content_status = spec_editor_core.ContentStore.migration_status(str(installation_project()))
        if content_status not in {'absent', 'complete'}:
            raise RuntimeError('Content migration is ' + content_status + '; activation refused')
        content_ready = content_status == 'complete'
        if content_ready:
            from src.storage import content_store
            if getattr(content_store, '_native_content', None) is None:
                raise RuntimeError('Migrated content requires the proposed Source ContentStore facade')
    if 'model-history' in selected:
        if not content_ready:
            raise RuntimeError('model-history requires completed content migration')
        # Fail before patching any module. Reads must never bootstrap history.
        from .history import reader
        reader(installation_project()).model_history_status()
        from src.journal.projections import element_versions
        if not callable(getattr(element_versions, 'read_element_versions', None)):
            raise RuntimeError('model-history requires the proposed Source history read ports')
    read_bindings = journal_bindings() if selected & {'journal-reads','tracestorage'} else []
    if 'tracestorage' in selected:
        from . import tracestorage
        storage_bindings = tracestorage.bindings()
    else:storage_bindings=[]
    from . import content_store as content_ports
    critical=storage_bindings+read_bindings+(content_ports.bindings() if 'tracestorage' in selected else [])
    if 'model' in pending:
        critical += model_bindings()
    if not critical:
        return _apply(selected,pending,content_ready,storage_bindings,read_bindings)
    from .contracts import atomic_storage
    from . import journal
    saved_aliases,saved_installed=dict(_ALIASES),set(_INSTALLED)
    policies=sys.modules.get(__package__+'.policies')
    saved_policies=set(policies._INSTALLED) if policies is not None else set()
    saved_journal={name:getattr(journal,name) for name in ('_FILE_ITER','_FILE_SEQS','_FILE_TAIL','_FILE_LAST','_TRACK_SOURCE_INVALIDATION')}
    saved_model = None
    if 'model' in pending:
        from src.storage import filesystem
        from . import model
        saved_model = ([(storage, dict(vars(storage))) for storage in filesystem._storage_instances],
                       dict(filesystem._PARSE_CACHE), dict(model._INDEXES))
    try:
        with atomic_storage('tracestorage' if 'tracestorage' in selected else ('model' if 'model' in pending else 'journal-reads'),critical):
            return _apply(selected,pending,content_ready,storage_bindings,read_bindings)
    except BaseException:
        _ALIASES.clear();_ALIASES.update(saved_aliases)
        _INSTALLED.clear();_INSTALLED.update(saved_installed)
        policies=sys.modules.get(__package__+'.policies')
        if policies is not None:policies._INSTALLED.clear();policies._INSTALLED.update(saved_policies)
        for name,value in saved_journal.items():setattr(journal,name,value)
        if saved_model is not None:
            instances, parsed, indexes = saved_model
            for storage, attributes in instances:
                vars(storage).clear()
                vars(storage).update(attributes)
            filesystem._PARSE_CACHE.clear()
            filesystem._PARSE_CACHE.update(parsed)
            model._INDEXES.clear()
            model._INDEXES.update(indexes)
        raise


def journal_bindings():
    from src.journal import reader,store
    from . import journal,streams
    return [(store,'load_events',journal.load_events),(store,'load_archived_events',journal.load_archived_events),(store,'last_seq',journal.store_last_seq),
            (reader.JournalReader,'iter_events',streams.iter_events),
            *((reader.JournalReader,name,getattr(journal,name)) for name in ('window','events_by_seqs','tail','last_seq'))]


def model_bindings():
    from src.storage import filesystem, parser
    from . import model
    return [(parser, 'classify_frontmatter_keys', model.classify_frontmatter_keys),
            *((filesystem, name, getattr(model, name)) for name in ('_fast_parse_file', '_fast_parse_file_with_base')),
            *((filesystem.FilesystemStorage, name, getattr(model, name)) for name in
              ('_rebuild_index', '_fingerprint_aspects', 'refresh_if_changed', 'apply_changed_files', 'read_element'))]


def _apply(selected,pending,content_ready,storage_bindings,read_bindings):
    from .contracts import replace,flush_diagnostics
    aliases = {}
    if 'journal-reads' in pending and 'tracestorage' not in selected:
        import os
        from pathlib import Path
        root=Path(os.environ.get('SPEC_EDITOR_PROJECT') or os.environ.get('SE_CORE_COPY') or Path.cwd())
        from .paths import runtime_dir

        if (runtime_dir(root) / "tracestorage" / "events.sqlite").exists():
            raise RuntimeError('A migrated store requires the tracestorage component for reads and writes together')
    if 'tracestorage' in pending:
        from . import tracestorage
        # Preflight happens before any modules are patched.
        aliases.update(tracestorage._install_bindings(storage_bindings))
    if pending & {'journal-reads','tracestorage'}:
        from src.journal import reader, store
        from . import journal, streams
        if not _INSTALLED & {'journal-reads','tracestorage'}:
            journal._FILE_ITER, journal._FILE_SEQS = reader.JournalReader.iter_events, reader.JournalReader.events_by_seqs
            journal._FILE_TAIL, journal._FILE_LAST = reader.JournalReader.tail, reader.JournalReader.last_seq
        for target,name,replacement in read_bindings:
            replace(target,name,replacement,aliases=aliases)
        journal._TRACK_SOURCE_INVALIDATION = True
    if 'model' in pending:
        from src.storage import filesystem, parser
        from . import model
        from src.tracing import implements
        replace(parser,'classify_frontmatter_keys',model.classify_frontmatter_keys,aliases=aliases)
        for name in ('_fast_parse_file', '_fast_parse_file_with_base'):
            replace(filesystem,name,getattr(model,name),aliases=aliases)
        for name in ('_rebuild_index', '_fingerprint_aspects', 'refresh_if_changed', 'apply_changed_files', 'read_element'):
            replacement = getattr(model, name)
            if name == 'read_element':
                replacement = implements('REQ-003')(implements('MOD-004.read_element', storage_level=True)(replacement))
            elif name == '_rebuild_index':
                replacement = implements('REQ-003')(replacement)
            replace(filesystem.FilesystemStorage,name,replacement)
    if 'model' in pending:
        for storage in tuple(filesystem._storage_instances):
            model._rebuild_index(storage)
        filesystem._PARSE_CACHE.clear()
    _ALIASES.update(aliases)
    rewrite_imports(('src.',))
    _INSTALLED.update(pending)
    if content_ready:
        _INSTALLED.add('content-store')
    if 'policies' in pending:
        from pathlib import Path
        from .policies import install, ACTIVE_BATCHES
        install(Path(__file__).with_name('policies.json'), ('src.',), ACTIVE_BATCHES)
        from . import latency
        latency.install()
    flush_diagnostics()


def rewrite_imports(prefixes):
    """Generic hook for extensions to refresh their own already-imported aliases."""
    from .contracts import assign_alias
    for name, module in tuple(sys.modules.items()):
        if module is None or not name.startswith(tuple(prefixes)):
            continue
        for key, value in tuple(vars(module).items()):
            try:
                replacement = _ALIASES.get(value)
            except TypeError:
                continue
            if replacement is not None:
                assign_alias(module, key, replacement)
