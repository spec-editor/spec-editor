"""Read declared function contracts without importing or executing host code."""
import ast
import hashlib
import json
from pathlib import Path


def declaration(node):
    """Canonical AST independent of ast.dump's Python-version defaults."""
    def value(item):
        if isinstance(item, ast.AST):
            return {'node': type(item).__name__, **{k: value(v) for k, v in ast.iter_fields(item)
                                                    if v is not None and v != []}}
        if isinstance(item, list):
            return [value(v) for v in item]
        if item is Ellipsis:
            return {'literal': 'ellipsis'}
        if isinstance(item, bytes):
            return {'bytes': item.hex()}
        if isinstance(item, complex):
            return {'complex': repr(item)}
        return item
    return json.dumps(value(node), sort_keys=True, separators=(',', ':'), ensure_ascii=True)


_MEMO = {}
_LOADING = set()


def definitions(path):
    """Declared functions of one file, reached the way the interpreter reaches them.

    Imported names carry their declaring module's definitions under the bound
    name, and every class gains the members its named bases contribute, even
    across module boundaries. Resolving follows those imports statically and
    caches per file -- invalidated whenever the file's bytes change, so a
    captured receipt never outlives the body it pins.
    """
    return dict(_definitions(Path(path).resolve(), {})[0])


def _read_stamped(path, seen):
    entry = seen.get(path)
    if entry is None:
        text = path.read_text()
        raw = text.encode('utf-8')
        entry = (hashlib.sha256(raw).digest(), text, raw)
        seen[path] = entry
    return entry


def _definitions(path, seen):
    stamp, text, raw = _read_stamped(path, seen)
    cached = _MEMO.get(path)
    if cached is not None and cached[0] == stamp:
        ok = True
        for dep, dep_stamp in cached[1]:
            try:
                if _read_stamped(dep, seen)[0] != dep_stamp:
                    ok = False
                    break
            except (OSError, UnicodeError):
                ok = False
                break
        if ok:
            return cached[2], cached[1], False
    if path in _LOADING:
        return {}, (), True
    _LOADING.add(path)
    try:
        result, deps, cycled = _own_definitions(path, text, raw, seen)
    finally:
        _LOADING.discard(path)
    dep_tuple = tuple(deps.items())
    _MEMO[path] = (stamp, dep_tuple, result)
    return result, dep_tuple, cycled


def _own_definitions(path, text, raw, seen):
    offsets = [0]
    for line in raw.splitlines(keepends=True):
        offsets.append(offsets[-1] + len(line))
    result = {}

    def visit(nodes, prefix=()):
        for node in nodes:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = '.'.join((*prefix, node.name))
                segment = raw[offsets[node.lineno - 1] + node.col_offset:
                              offsets[node.end_lineno - 1] + node.end_col_offset]
                result[name] = {
                    'sha256': hashlib.sha256(segment).hexdigest(),
                    'signature': {
                        'arguments': declaration(node.args),
                        'returns': declaration(node.returns) if node.returns else None,
                        'async': isinstance(node, ast.AsyncFunctionDef),
                        'decorators': [declaration(v) for v in node.decorator_list],
                    },
                    'declared_signature': ast.unparse(node.args),
                }
            elif isinstance(node, ast.ClassDef):
                visit(node.body, (*prefix, node.name))
            elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Name):
                source = result.get('.'.join((*prefix, node.value.id)))
                if source:
                    for target in node.targets:
                        if isinstance(target, ast.Name):
                            result['.'.join((*prefix, target.id))] = source
    tree = ast.parse(text)
    visit(tree.body)
    deps = {}
    cycled = _graft_imports(result, tree, path, seen, deps)
    _graft_bases(result, tree)
    return result, deps, cycled


def _import_table(tree):
    table = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                table.setdefault(alias.asname or alias.name, (node.module, node.level, alias.name))
    return table


def _resolved_base(entry, origin):
    module, level, name = entry
    if level:
        base = origin.parent
        for _ in range(level - 1):
            base = base.parent
        stems = [base] if module else [base]
        tails = module.split('.') if module else []
    else:
        stems = [origin.parent, *origin.parents]
        tails = module.split('.')
    for stem in stems:
        candidate = stem.joinpath(*tails)
        for probe in (candidate.with_suffix('.py'), candidate/'__init__.py'):
            if probe.is_file():
                return probe.resolve()
    return None


def _graft_imports(result, tree, path, seen, deps):
    """Rebind imported names to the definitions carried by their home module.

    A re-export, an alias, or a helper pulled in from a sibling module is the
    very declaration the importer refers to, so it appears here under whatever
    name this module binds it. Locally defined or rebound names win.
    """
    cycled = False
    for bound, entry in _import_table(tree).items():
        if bound in result or entry[2] == '*':
            continue
        owner = _resolved_base(entry, path)
        if owner is None:
            continue
        owner_defs, owner_deps, owner_cycled = _definitions(owner, seen)
        if owner_cycled:
            cycled = True
        if owner != path:
            deps[owner] = seen[owner][0]
        for dep, dep_stamp in owner_deps:
            if dep != path:
                deps[dep] = dep_stamp
        origin_prefix = entry[2] + '.'
        for key, value in owner_defs.items():
            if key == entry[2]:
                result.setdefault(bound, value)
            elif key.startswith(origin_prefix):
                result.setdefault(bound + '.' + key[len(origin_prefix):], value)
    return cycled


def _graft_bases(result, tree):
    """Give every class the members its named bases contribute.

    Instances resolve inherited attributes regardless of where the owning
    class was written, so a contract addressed through the composing class
    sees the same declarations the interpreter would. Own members win; the
    pass repeats to a fixed point so composition chains settle in order.
    """
    classes = [node for node in tree.body if isinstance(node, ast.ClassDef)]
    settled = False
    while not settled:
        settled = True
        for node in classes:
            for base in node.bases:
                if not isinstance(base, ast.Name):
                    continue
                prefix = base.id + '.'
                for key, value in list(result.items()):
                    if not key.startswith(prefix):
                        continue
                    target = node.name + '.' + key[len(prefix):]
                    if target not in result:
                        result[target] = value
                        settled = False


def source_policies(path):
    """Read reviewed Source port markers without importing its module."""
    result={}
    for node in ast.parse(Path(path).read_text()).body:
        if not isinstance(node,ast.Expr) or not isinstance(node.value,ast.Call):
            continue
        call=node.value
        if not isinstance(call.func,ast.Name) or call.func.id!='_native_source_policy' or len(call.args)!=3 or call.keywords:
            continue
        name,baseline,ported=call.args
        if not isinstance(name,(ast.Name,ast.Attribute)) or not all(isinstance(v,ast.Constant) and isinstance(v.value,str) for v in (baseline,ported)):
            continue
        result[ast.unparse(name)]={'baseline':baseline.value,'ported':ported.value}
    return result
