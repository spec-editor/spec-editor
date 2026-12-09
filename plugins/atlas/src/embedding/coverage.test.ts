import {it,expect} from 'vitest';
import {adaptHostCoverage,validateDivergence} from './coverage';
import fixture from './fixtures/coverage-divergence.json';
import type {Snapshot,ElementSummary} from '../contracts';
const element=(id:string,type='requirement',parent:string|null=null,status='confirmed'):ElementSummary=>({id,elementType:type,aspect:'requirements',parent,status,title:id,children:[],tags:[],sourcePath:id+'.md'});
function snapshot():Snapshot{
  const first=element('REQ-001'),second=element('REQ-002');first.children=['LEAF'];
  const elements=[first,second,element('LEAF','requirement','REQ-001'),element('GAUGE','gauge'),element('ALERT','alert'),element('SRC-BUG-1','source',null,'draft'),element('DELIVERY','component',null,'reviewed')];
  const records=[['m1','GAUGE','LEAF','measures'],['m2','GAUGE','LEAF','measures'],['a','ALERT','LEAF','measures'],['bug','SRC-BUG-1','REQ-001','violates'],['derived','DELIVERY','SRC-BUG-1','derived_from']].map(([id,source,target,relationshipType])=>({id,source,target,relationshipType,origin:'frontmatter',role:'',metadata:{},sourceRef:'',unresolved:false}));
  return {elements,relationships:records,aspects:[{id:'requirements',title:'Requirements'}],revision:'test-revision',sourcePath:'test-project'} as Snapshot;
}
it('matches the Spec Editor report rules for implemented, tested, acceptance passed and stale paths',()=>{
  const model=snapshot();model.elements.find(e=>e.id==='LEAF')!.status='reviewed';
  const report=adaptHostCoverage({...fixture,acceptance_counts:{'REQ-001':3,LEAF:2,'REQ-002':0},confirmed_without_implements:['REQ-002','LEAF'],dead_paths:{'REQ-001':['missing.rs'],LEAF:[]}},model);
  expect(report.rows).toHaveLength(2);
  expect(report.rows.map(row=>Object.fromEntries(['implemented','tested','acceptance passed','stale paths'].map(column=>[column,row.cells[column as keyof typeof row.cells]])))).toMatchObject([
    {implemented:{state:'known',ids:['REQ-001']},tested:{state:'known',ids:['REQ-001','LEAF']},'acceptance passed':{state:'known',ids:['REQ-001']},'stale paths':{state:'known',ids:['REQ-001','LEAF']}},
    {implemented:{state:'known',ids:[]},tested:{state:'known',ids:[]},'acceptance passed':{state:'known',ids:[]},'stale paths':{state:'known',ids:[]}},
  ]);
  expect(report.view.coverage?.assessments.map(a=>[a.elementId,a.status,a.evidenceState])).toEqual([['REQ-001','unknown','stale'],['REQ-002','gap','current']]);
  expect(report.view.coverage?.mappings).toEqual([]);expect(report.view.coverage?.metric.covered).toBe(0);
  expect(report.data.implements_share?.['src/core']).toEqual([2,5]);expect(report.data.dangling_implements).toEqual(['REMOVED-404']);
});
it('keeps absent and empty sections distinct; neither invents a gap',()=>{
  for(const data of [{},{dead_paths:{},confirmed_without_implements:[]}]){
    const report=adaptHostCoverage(data,snapshot());expect(report.view.coverage!.assessments.every(a=>a.status==='unknown')).toBe(true);
    expect(report.rows[0].cells['stale paths'].state).toBe(data.dead_paths?'known':'notLoaded');
  }
});
it('uses captured subtree facts, retains parallel record counts and excludes settled bugs',()=>{
  const model=snapshot(),row=adaptHostCoverage({},model).rows[0];
  expect(row.cells.sensors).toMatchObject({state:'known',ids:['GAUGE','GAUGE'],recordIds:['m1','m2']});
  expect(row.cells.alerts).toMatchObject({ids:['ALERT']});expect(row.cells['open defects']).toMatchObject({ids:['SRC-BUG-1']});
  model.elements.find(e=>e.id==='DELIVERY')!.status='confirmed';
  expect(adaptHostCoverage({},model).rows[0].cells['open defects']).toMatchObject({ids:[]});
  expect(adaptHostCoverage({},model,'other-aspect').rows).toEqual([]);
});
it('rejects malformed sections and host errors rather than replacing them with empty findings',()=>{
  for(const invalid of [{error:'plugin missing'},{dead_paths:null},{confirmed_without_implements:[42]},{implements_share:{src:[6,5]}},{implements_share:{src:[-1,5]}},{acceptance_counts:null},{acceptance_counts:[]},{acceptance_counts:{REQ: -1}},{acceptance_counts:{REQ: .5}},{acceptance_counts:{REQ: '1'}},{acceptance_counts:{REQ:Infinity}}])expect(()=>validateDivergence(invalid as never)).toThrow();
});
it('bounds cyclic/contradictory subtrees and never creates fake canonical ids for file paths',()=>{
  const model=snapshot();model.elements.find(e=>e.id==='LEAF')!.children=['REQ-001'];
  const report=adaptHostCoverage(fixture,model);expect(report.view.scope.elementIds).not.toContain('src/missing-handler.rs');
  expect(report.rows).toHaveLength(2);expect(report.view.coverage!.target.elementIds).toEqual([]);
});
it('excludes unresolved records from the validated coverage context without modifying the canonical graph',()=>{
  const model=snapshot();model.relationships.push({...model.relationships[0],id:'external',target:'MISSING',unresolved:true});
  const before=structuredClone(model),report=adaptHostCoverage(fixture,model);
  expect(report.view.scope.relationshipIds).not.toContain('external');expect(model).toEqual(before);
  expect(model.relationships.some(record=>record.id==='external')).toBe(true);
});

it('distinguishes absent acceptance counts from a loaded empty map and ignores unrelated elements',()=>{
  const model=snapshot();
  for(const column of ['tested','acceptance passed'] as const){
    expect(adaptHostCoverage({confirmed_without_implements:[]},model).rows[0].cells[column].state).toBe('notLoaded');
    expect(adaptHostCoverage({acceptance_counts:{}},model).rows[0].cells[column]).toMatchObject({state:'known',ids:[]});
    expect(adaptHostCoverage({acceptance_counts:{GAUGE:4,UNKNOWN:1,'REQ-001':1}},model).rows[0].cells[column]).toMatchObject({state:'known',ids:['REQ-001']});
  }
});
