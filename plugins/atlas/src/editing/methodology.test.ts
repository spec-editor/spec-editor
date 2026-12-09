import {expect,test} from 'vitest';
import {allowedRelationships,createTypes} from './methodology';
import example from '../../docs/embedding/snapshot.example.json';
import type {Snapshot} from '../contracts';
const snapshot=example.snapshot as Snapshot;
test('creation respects explicit roots, declared parents and the legacy hierarchy',()=>{
  const base={...snapshot,methodology:{name:'test',aspects:[{name:'a',title:'A',element_types:[{name:'root',title:'Root',parent:null},{name:'child',title:'Child',parent:'root'},{name:'peer',title:'Peer'}]}]}} as Snapshot;
  expect(createTypes(base,'a',null).map(t=>t.name)).toEqual(['root','peer']);
  expect(createTypes(base,'a',{...snapshot.elements[0],aspect:'a',elementType:'root'}).map(t=>t.name)).toEqual(['child']);
});
test('connection rules reject forbidden endpoints and occupied cardinalities without deduplicating records',()=>{
  const source=snapshot.elements.find(e=>e.id==='ENT-001')!,target=snapshot.elements.find(e=>e.id==='ENT-002')!,other=snapshot.elements.find(e=>e.id==='CA-030')!;
  expect(allowedRelationships(snapshot,source,target).types.some(t=>t.name==='references')).toBe(true);
  expect(allowedRelationships(snapshot,source,other).types.some(t=>t.name==='references')).toBe(false);
  const strict={...snapshot,methodology:{name:'strict',aspects:[{name:'data_entities',title:'Data',element_types:[],relationship_types:[{name:'references',title:'Ref',source_aspects:['data_entities'],target_aspects:['data_entities'],cardinality:'1-to-1'}]}]}} as Snapshot;
  const before=snapshot.relationships.length;expect(allowedRelationships(strict,source,target).refusal).toContain('cardinality');expect(snapshot.relationships).toHaveLength(before);
});

for(const cardinality of ['1-to-1','1-to-many','many-to-many'])test(`scenario branch and join editing follows declared ${cardinality} cardinality`,()=>{
  const step=(id:string)=>({...snapshot.elements[0],id,aspect:'user_scenarios',elementType:'step'});
  const source=step('S'),main=step('M'),alternative=step('A'),join=step('J');
  const state={...snapshot,elements:[source,main,alternative,join],methodology:{name:'test',aspects:[{name:'user_scenarios',title:'Scenarios',element_types:[],relationship_types:[{name:'next_step',title:'Next',source_aspects:['user_scenarios'],target_aspects:['user_scenarios'],source_types:['step'],target_types:['step'],cardinality}]}]},relationships:[{id:'s-m',source:'S',target:'M',relationshipType:'next_step',origin:'relationship'},{id:'m-j',source:'M',target:'J',relationshipType:'next_step',origin:'relationship'}]} as Snapshot;
  const branch=allowedRelationships(state,source,alternative,'next_step'),merge=allowedRelationships(state,alternative,join,'next_step');
  expect(branch.types.length>0).toBe(cardinality!=='1-to-1');expect(merge.types.length>0).toBe(cardinality==='many-to-many');
  if(cardinality==='1-to-1'){expect(branch.refusal).toContain('1-to-1 cardinality already occupied');expect(merge.refusal).toContain('1-to-1 cardinality already occupied');}
  if(cardinality==='1-to-many')expect(merge.refusal).toContain('target already has an incoming link');
});
