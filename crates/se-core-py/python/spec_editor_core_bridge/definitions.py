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


def definitions(path):
    text = Path(path).read_text()
    raw = text.encode('utf-8')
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
    visit(ast.parse(text).body)
    return result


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
