import { expect,test } from 'vitest';
import type { ElementSummary, Relationship, Snapshot, UmlDocument } from '../contracts';
import { indexGraph } from './index';
import { allConnections, connectionsFor, filterConnections } from './connections';

const element=(id:string,aspect:string):ElementSummary=>({id,aspect,elementType:'item',title:id,status:'draft',parent:null,children:[],tags:[],sourcePath:id+'.md'});
const edge=(id:string,source:string,target:string,type='interacts_with',role='relates_to'):Relationship=>({id,source,target,relationshipType:type,role,origin:'relationship',sourceRef:id,metadata:{role},unresolved:target==='missing'});
const relationships=[...Array.from({length:125},(_,i)=>edge('r'+i,'S','M','interacts_with','role'+i)),edge('incoming','C','S','implements'),edge('self','S','S','references'),edge('unresolved','S','missing'),edge('hierarchy','S','M','parent')];
const snapshot:Snapshot={schemaVersion:1,projectName:'test',sourcePath:'',revision:'r',methodologyName:'software',methodology:{domain:'software'},
  aspects:['scenarios','modules','implementation'].map(id=>({id,title:id,elementTypes:[],defaultDiagram:'class',elementCount:1,kernelAdded:false})),elements:[element('S','scenarios'),element('M','modules'),element('C','implementation')],relationships,diagnostics:[],
  capture:{durationMs:0,files:3,parallelWorkers:1,consistency:'fixture',operationReferences:'not_loaded',sourceKind:'fixture'}};
const uml:UmlDocument={profileId:'test',standard:'UML',sourceRevision:'r',diagnostics:[],relationships:relationships.map(r=>({sourceRecordId:r.id,source:r.source,target:r.target,label:r.relationshipType,kind:'dependency'})),
  elements:[{id:'C',name:'Code',aspect:'implementation',kind:'artifact',parent:null,stereotype:null,properties:[],operations:[],codeLocations:[{path:'src/main.ts',startLine:2,endLine:4,origin:'declared',inferred:false,availability:'unverified'}]}]};

test('all incident records remain discoverable including parallel roles, self, hierarchy, and unresolved endpoints',()=>{
  const model=connectionsFor(snapshot,indexGraph(snapshot),uml,'S');
  expect(model.rows).toHaveLength(129);expect(model.incoming).toBe(1);expect(model.outgoing).toBe(127);expect(model.self).toBe(1);
  expect(new Set(model.rows.map(row=>row.record.id))).toEqual(new Set(relationships.map(r=>r.id)));
  expect(model.groups.find(g=>g.type==='interacts_with'&&g.aspectId==='modules')?.rows).toHaveLength(125);
  expect(model.groups.find(g=>g.aspectId==='@unresolved')?.rows[0].other).toBeNull();
  expect(filterConnections(model.rows,{...allConnections,query:'role124'})[0].record.id).toBe('r124');
  expect(filterConnections(model.rows,{...allConnections,direction:'incoming',type:'implements',aspect:'implementation'}).map(r=>r.otherId)).toEqual(['C']);
  expect(filterConnections(model.rows,{...allConnections,query:'src/main.ts'}).map(r=>r.record.id)).toEqual(['incoming']);
});
