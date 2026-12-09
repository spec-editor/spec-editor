"""Compact answer recipes for core observability readers."""
from pathlib import Path
from .answers import snapshot
f=lambda path:{'field':path}
def prompt_cost(reader,*,kinds,context):
    from types import SimpleNamespace
    view=snapshot(reader._project_path,kinds)
    paths=('payload.role','agent','payload.prompt_tokens','payload.cost_usd','run_id')
    role={'lower':{'str':{'or':[f('payload.role'),f('agent'),'']}}}
    tokens=f('payload.prompt_tokens')
    # Preserve Source's conversion/abort order. A non-planner with an integer
    # or falsey token value is provably inert; every other value still reaches
    # Source's int(), including malformed values preceding later warnings.
    candidates={'or':[{'contains':[role,'planner']},{'and':[tokens,{'not':{'integer':tokens}}]}]}
    rows=view.answer(values=[f(path) for path in paths],filter=candidates)
    return [SimpleNamespace(agent=r['value'][1],run_id=r['value'][4],payload={'role':r['value'][0],'prompt_tokens':r['value'][2],'cost_usd':r['value'][3]}) for r in rows]

def dropped(field):
    def read(root,kinds,*,context):
        view=snapshot(root,kinds)
        rows=view.answer(op='latest',keys=[f('payload.pid')],filter={'and':[{'ge':[f('ts'),context['cutoff']]},{'has':[f('payload'),field]}]})
        return view.events(rows)
    return read

def pipeline(root,kinds,*,context):
    view=snapshot(root,kinds);time={'timestamp':f('ts')}
    valid={'not':{'eq':[time,None]}}
    recipe=dict(op='latest',filter=valid)
    if tuple(kinds)==('agent/heartbeat',):recipe.update(op='max',keys=[f('payload.role')],filter={'and':[f('payload.role'),valid]},order=time)
    return view.events(view.answer(**recipe))

def permits(root,kinds,*,context):
    view=snapshot(root,kinds)
    return view.events(view.answer(filter={'and':[{'ge':[f('ts'),context['cutoff']]},{'not':f('payload.held')}]}))

def install():
    from .refine import install
    install(Path(__file__).with_name('policies.json'),{
        'dropped_log_kinds_by_process':dropped('dropped_kinds_last_hour'),
        '_dropped_log_records_by_process':dropped('dropped_log_records_last_hour'),
        'pipeline_status':pipeline,'_worker_permits_view':permits,
        '_check_planner_prompt_cost':prompt_cost,
    },('src.',))
