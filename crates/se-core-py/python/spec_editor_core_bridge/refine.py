"""Refine captured read seams without changing policy ownership or metadata."""
import ast,importlib,inspect,json
from .install import _ALIASES,rewrite_imports

def install(path,adapters,prefixes):
    from .contracts import allows,replace,source_owned
    from .policies import entries
    for row in entries(path):
        adapter=adapters.get(row['qualname'])
        if adapter is None:continue
        module=importlib.import_module(row['module']);target=module
        for name in row['qualname'].split('.')[:-1]:target=getattr(target,name)
        if source_owned(target,row['qualname'].split('.')[-1]):
            allows(target,row['qualname'].split('.')[-1],captured_hash=row['sha256'])
            continue
        if not allows(target,row['qualname'].split('.')[-1],captured_hash=row['sha256']):continue
        if 'source' not in row:continue
        name=row['qualname'].split('.')[-1];descriptor=inspect.getattr_static(target,name);original=getattr(target,name)
        symbol='_native_refined_'+row['qualname'].replace('.','_')
        module.__dict__[symbol]=adapter
        class Reads(ast.NodeTransformer):
            def visit_Call(self,node):
                node=self.generic_visit(node)
                if isinstance(node.func,ast.Name) and node.func.id in ('_native_events','_native_iter'):
                    node.func.id=symbol;node.keywords.append(ast.keyword(arg='context',value=ast.Call(func=ast.Name(id='locals',ctx=ast.Load()),args=[],keywords=[])))
                return node
        tree=ast.fix_missing_locations(Reads().visit(ast.parse('from __future__ import annotations\n'+row['source'])))
        local={};exec(compile(tree,str(path),'exec'),module.__dict__,local);replacement=local[name]
        for attr in ('__annotations__','__defaults__','__kwdefaults__','__module__','__qualname__'):setattr(replacement,attr,getattr(original,attr))
        replacement.__dict__.update({k:v for k,v in original.__dict__.items() if k!='__wrapped__'})
        if getattr(original,'__implements__',None):
            from src.tracing import implements
            replacement=implements(original.__implements__)(replacement)
        replace(target,name,replacement,aliases=_ALIASES,captured_hash=row['sha256'])
    rewrite_imports(prefixes)
