import {expect,test} from 'vitest';
import {readFileSync} from 'node:fs';
import type {PreparedView,Snapshot} from '../contracts';
import {indexTraces,indexWork,selectionReferences,traceWindow} from './investigations';
import {preparedContext} from './prepared-context';
import {initialNavigation,navigate} from '../navigation/state';
const view:PreparedView=JSON.parse(readFileSync(new URL('../../fixtures/prepared-views/scenario-investigation.json',import.meta.url),'utf8'));

test('selection exports exact trace occurrences and work identities independently of canonical lifecycle',()=>{
  const trace=view.traces!.paths[0];
  const references=selectionReferences({kind:'trace',pathId:trace.id,hop:0},view);
  expect(references.elementIds).toEqual(trace.elementIds.slice(0,2));expect(references.relationshipIds).toEqual(trace.relationshipIds.slice(0,1));
  const item=view.work!.items[0];
  expect(selectionReferences({kind:'workItem',id:item.id},view).elementIds).toEqual(item.elementIds);
  const context=preparedContext({sourcePath:'/p',revision:'r'},{...initialNavigation.current,preparedView:view,representation:'traces',selection:{kind:'trace',pathId:trace.id,hop:null}});
  expect(context.selectedTraceIds).toEqual([trace.id]);expect(context.selectedRelationshipIds).toEqual(trace.relationshipIds);expect(context.selectedMappingIds).toEqual([]);
  expect(context.selectedTraceHop).toBeNull();
  expect(preparedContext({sourcePath:'/p',revision:'r'},{...initialNavigation.current,preparedView:view,selection:{kind:'trace',pathId:trace.id,hop:1}}).selectedTraceHop).toBe(1);
  const work=indexWork(view.work!);expect(work.ordered.map(i=>i.id)).toEqual(view.work!.priorityOrder);expect(work.ranks.get('demo-provider-review')).toBe(3);
});

test('trace indexing retains reverse records, repeated cycles, and bounded diagram windows',()=>{
  const paths={...view.traces!,anchorIds:['A'],paths:[{...view.traces!.paths[0],id:'cycle',elementIds:['A','B','A'],relationshipIds:['r1','r2']}]};
  const snapshot={relationships:[{id:'r1',source:'A',target:'B'},{id:'r2',source:'A',target:'B'}]} as Snapshot;
  const index=indexTraces(paths,snapshot);
  expect(index.hops('cycle').map(h=>h.reverse)).toEqual([false,true]);expect([...index.byElement.get('A')!]).toEqual(['cycle']);
  expect(traceWindow(paths,['cycle']).relationshipIds).toEqual(['r1','r2']);
  const bounded=traceWindow(paths,['cycle'],0,2,1);expect(bounded.relationshipIds).toEqual(['r1']);expect(bounded.omitted).toBe(1);
  const repeated={...paths,paths:[{...paths.paths[0],elementIds:Array.from({length:10001},(_,i)=>i%2?'B':'A'),relationshipIds:Array(10000).fill('r1')}]};
  expect(traceWindow(repeated,['cycle']).constraints).toHaveLength(1);
});

test('work → trace → record and map jumps keep context and Back restores exact selection and camera',()=>{
  const camera={x:14,y:-230,zoom:2};
  let state=navigate(initialNavigation,{type:'prepare',view,previousCamera:camera,frame:{location:{aspect:null,parent:null},selection:null,camera,limit:60}});
  expect(state.current.representation).toBe('traces');
  state=navigate(state,{type:'investigate',representation:'work',selection:{kind:'workItem',id:'demo-gap'},previousCamera:camera});
  const workState=state.current;
  state=navigate(state,{type:'investigate',representation:'traces',selection:{kind:'trace',pathId:'analysis-step',hop:2},previousCamera:camera});
  const traceState=state.current;
  state=navigate(state,{type:'go',previousCamera:camera,frame:{location:{aspect:'implementation',parent:null},selection:{kind:'element',id:'CA-032'},camera:null,limit:60}});
  expect(navigate(state,{type:'back'}).current).toEqual(traceState);
  state=navigate(navigate(state,{type:'back'}),{type:'back'});expect(state.current).toEqual(workState);
  const closed=navigate(state,{type:'closeView',previousCamera:camera});expect(closed.current.selection).toBeNull();
  expect(navigate(closed,{type:'back'}).current).toEqual(workState);
});
