import {expect,test} from 'vitest';
import {readFileSync} from 'node:fs';
import type {PreparedView,Snapshot,UmlDocument} from '../contracts';
import {coverageSelection,coverageTree,indexCoverage,visibleTree} from './coverage';
import {preparedContext} from './prepared-context';
import {initialNavigation} from '../navigation/state';
const view:PreparedView=JSON.parse(readFileSync(new URL('../../fixtures/prepared-views/coverage-sample.json',import.meta.url),'utf8'));
const coverage=view.coverage!;

test('parallel mappings retain identities and an empty cell retains both endpoints without inferring a gap',()=>{
  const index=indexCoverage(coverage);
  expect(index.pairs.get('REQ-001')?.get('CA-001')?.map(m=>m.id)).toEqual(['demo-m1','demo-m2']);
  const empty=coverageSelection({kind:'coveragePair',sourceId:'REQ-004',targetId:'CA-001',mappingIds:[]},index);
  expect([...empty.source]).toEqual(['REQ-004']);expect([...empty.target]).toEqual(['CA-001']);expect(empty.mappings).toHaveLength(0);
  expect(index.assessments.get('REQ-004')?.status).toBe('unknown');
  const code=coverageSelection({kind:'element',id:'CA-001'},index);
  expect([...code.source]).toEqual(['REQ-001']);expect(code.mappings).toHaveLength(2);
  const context=preparedContext({sourcePath:'/project',revision:'r'},{...initialNavigation.current,preparedView:view,representation:'coverage',selection:{kind:'coveragePair',sourceId:'REQ-001',targetId:'CA-001',mappingIds:['demo-m1','demo-m2']}});
  expect(context.selectedElementIds).toEqual(['REQ-001','CA-001']);expect(context.selectedMappingIds).toEqual(['demo-m1','demo-m2']);expect(context.selectedRelationshipIds).toEqual([]);
});

test('source hierarchy and all declared file occurrences are retained without making context eligible',()=>{
  const snapshot={aspects:[{id:'requirements',title:'Requirements'},{id:'implementation',title:'Code'}],elements:[
    {id:'R',title:'Parent',aspect:'requirements',parent:null},{id:'R1',title:'Child',aspect:'requirements',parent:'R'},
    {id:'C',title:'Code',aspect:'implementation',parent:null},
  ]} as Snapshot;
  const uml={elements:[{id:'R',kind:'class',codeLocations:[]},{id:'R1',kind:'class',codeLocations:[]},{id:'C',kind:'class',codeLocations:[{path:'src/a.ts'},{path:'packages/b.ts'}]}]} as UmlDocument;
  const tree=coverageTree(['R1','C'],snapshot,uml),rows=visibleTree(tree,new Set(['R1','C']),new Set());
  expect(rows.filter(r=>r.node.id==='R')[0].node.eligible).toBe(false);
  expect(rows.filter(r=>r.node.id==='C')).toHaveLength(2);
  expect(rows.some(r=>r.node.label==='src/')).toBe(true);expect(rows.some(r=>r.node.label==='a.ts')).toBe(true);
  const filtered=visibleTree(tree,new Set(['R1']),new Set());expect(filtered.some(r=>r.node.id==='C')).toBe(false);expect(filtered.some(r=>r.node.id==='R')).toBe(true);
});
