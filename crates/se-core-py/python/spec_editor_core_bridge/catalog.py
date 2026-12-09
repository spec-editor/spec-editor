"""Read-only, non-executable integration declarations shipped with the wheel."""
import json
from pathlib import Path, PurePosixPath
import re
from .definitions import definitions

_REGISTERED=[]
FIELDS=frozenset({'module','qualname','file','expected_hash','baseline_hash','signature','critical','component','captured'})


def valid_catalog(value,*,open_only=False):
    if not isinstance(value,dict) or set(value)!={'schemaVersion','declarations'} or value['schemaVersion']!=1 or not isinstance(value['declarations'],list):return False
    seen=set()
    for row in value['declarations']:
        if not isinstance(row,dict) or set(row)!=FIELDS:return False
        if any(not isinstance(row[key],str) or not re.fullmatch(r'[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*',row[key]) for key in ('module','qualname')):return False
        if open_only and not row['module'].startswith('src.'):return False
        file=row['file']
        if not isinstance(file,str) or PurePosixPath(file).is_absolute() or '..' in PurePosixPath(file).parts or not file.endswith('.py'):return False
        if any(not isinstance(row[key],str) or not re.fullmatch('[0-9a-f]{64}',row[key]) for key in ('expected_hash','baseline_hash')):return False
        if type(row['critical']) is not bool or type(row['captured']) is not bool or row['component'] not in {'tracestorage','model','policies','folds'}:return False
        if not isinstance(row['signature'],dict) or set(row['signature'])!={'arguments','returns','async','decorators'}:return False
        key=row['module'],row['qualname']
        if key in seen:return False
        seen.add(key)
    return bool(seen)


def register_catalog(path):
    """Add a plugin-owned catalogue to every later check and install gate."""
    path=Path(path).resolve()
    if path not in _REGISTERED:_REGISTERED.append(path)


def catalogs(extra_catalogs=()):
    """Yield validated catalogues once, retaining their origin for diagnostics."""
    packaged=Path(__file__).with_name('integration-contracts.json').resolve()
    paths=dict.fromkeys([packaged,*_REGISTERED,*(Path(p).resolve() for p in extra_catalogs)])
    for path in paths:
        value=json.loads(path.read_text())
        if not valid_catalog(value,open_only=path==packaged):
            raise ValueError('Invalid integration contract declarations: '+str(path))
        yield path,value['declarations']


def load(extra_catalogs=(), *, include_catalog=False):
    """Open `src.*` declarations plus registered and explicit extra catalogues."""
    rows=[];seen=set()
    for path, declarations in catalogs(extra_catalogs):
        for row in declarations:
            key=row['module'],row['qualname']
            if key in seen:raise ValueError('Conflicting integration contract: '+'.'.join(key))
            seen.add(key);rows.append(dict(row,catalog=str(path)) if include_catalog else row)
    return rows


def check(source_root,extra_catalogs=()):
    """Never import Source, instantiate storage, install hooks, or write files.

    The expected ported body is pinned in the wheel. Editing a Source proof
    marker alongside a changed body cannot approve its own contract change.
    """
    root=Path(source_root).resolve();files={};mismatches=[];rows=load(extra_catalogs,include_catalog=True)
    for row in rows:
        path=(root/row['file']).resolve()
        if path not in files:
            try:
                if not path.is_relative_to(root):raise ValueError('Contract source escapes source_root')
                files[path]=(definitions(path),None)
            except (OSError,SyntaxError,UnicodeError,ValueError) as error:files[path]=({},str(error))
        entries,error=files[path];actual=entries.get(row['qualname'])
        if actual is None or actual['sha256']!=row['expected_hash'] or actual['signature']!=row['signature']:
            mismatch=dict(function=row['module']+'.'+row['qualname'],expected_hash=row['expected_hash'],actual_hash=actual['sha256'] if actual else None,critical=row['critical'],component=row['component'])
            if 'catalog' in row:mismatch['catalog']=row['catalog']
            if error:mismatch['reason']=error
            elif actual is None:mismatch['reason']='Function declaration missing'
            elif actual['signature']!=row['signature']:mismatch['reason']='Function signature or decorators changed'
            else:mismatch['reason']='Function body changed'
            mismatches.append(mismatch)
    return dict(checked=len(rows),mismatches=mismatches)
