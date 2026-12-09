import {expect,test} from 'vitest';
import type {BpmnProcess,BpmnDocument,UmlElement} from '../contracts';
import {buildAtlas} from '../atlas/model';
import {routeQuality,segments} from '../layout/route-quality';
import {crossesInterior} from '../layout/orthogonal';
import {visibleAtlas} from '../atlas/visibility';
const process:BpmnProcess={id:'DSC',name:'Branches',diagnostics:[],tasks:['S','M','A','J','E'].map(id=>({id,name:id,status:'confirmed'})),flows:[['s-m','S','M'],['s-a','S','A'],['s-a-parallel','S','A'],['m-j','M','J'],['a-j','A','J'],['j-e','J','E']].map(([sourceRecordId,source,target])=>({sourceRecordId,source,target,role:sourceRecordId}))};
const document=(p=process):BpmnDocument=>({profileId:'test',standard:'BPMN subset',sourceRevision:'fixture',diagnostics:[],processes:[p]});
const element=(id:string,parent:string|null):UmlElement=>({id,name:id,parent,kind:parent?'action':'activity',aspect:'user_scenarios',stereotype:null,properties:[],operations:[],codeLocations:[]});
const elements=[element('DSC',null),...process.tasks.map(t=>element(t.id,'DSC'))];
const request=(p=process)=>({jobId:1,aspects:[{id:'user_scenarios',title:'Scenarios',defaultDiagram:'flow',elementTypes:[],elementCount:6,kernelAdded:false}],elements,bpmn:document(p),viewport:{width:1000,height:800}});
function audit(atlas:ReturnType<typeof buildAtlas>,p=process){
  expect(atlas.bpmnRouteFailures).toBe(0);expect(Object.keys(atlas.bpmnRoutes!).sort()).toEqual(p.flows.map(f=>f.sourceRecordId).sort());
  const frame=atlas.tiles.DSC.bounds;
  for(const route of Object.values(atlas.bpmnRoutes!))for(const [i,point] of route.entries()){
    expect(point.x).toBeGreaterThanOrEqual(frame.x-.000001);expect(point.x).toBeLessThanOrEqual(frame.x+frame.width+.000001);expect(point.y).toBeGreaterThanOrEqual(frame.y-.000001);expect(point.y).toBeLessThanOrEqual(frame.y+frame.height+.000001);
    if(i)for(const task of p.tasks)expect(crossesInterior(route[i-1],point,atlas.tiles[task.id].bounds)).toBe(false);
  }
  expect(routeQuality(atlas.bpmnRoutes!).overlapLength).toBeLessThan(.000001);
}
test('branches sit side by side and rejoin below, with separate unobstructed paths and shared record aliases',()=>{
  const atlas=buildAtlas(request());expect(atlas.tiles.M.bounds.y).toBe(atlas.tiles.A.bounds.y);expect(atlas.tiles.M.bounds.x).not.toBe(atlas.tiles.A.bounds.x);expect(atlas.tiles.J.bounds.y).toBeGreaterThan(atlas.tiles.M.bounds.y);audit(atlas);
  expect(atlas.bpmnRoutes!['s-a']).toEqual(atlas.bpmnRoutes!['s-a-parallel']);
});
test('feedback and self-loop connectors avoid tasks and other connector lanes',()=>{
  const p=structuredClone(process);p.flows.push({sourceRecordId:'feedback',source:'E',target:'S',role:'retry'},{sourceRecordId:'self',source:'J',target:'J',role:'self'});audit(buildAtlas(request(p)),p);
});
test('new branches route around reconciled positions and pins without moving unchanged tasks',()=>{
  const initial=structuredClone(process);initial.flows=initial.flows.filter(f=>!['s-a','s-a-parallel','a-j'].includes(f.sourceRecordId));const before=buildAtlas(request(initial)),after=buildAtlas({...request(),previous:before});
  for(const id of ['DSC','S','M','A','J','E'])expect(after.tiles[id].bounds).toEqual(before.tiles[id].bounds);audit(after);
  const point={x:after.tiles.A.bounds.x+after.tiles.A.bounds.width*.15,y:after.tiles.A.bounds.y},pinned=buildAtlas({...request(),previous:after,pins:{A:point}});expect(pinned.tiles.A.bounds.x).toBe(point.x);audit(pinned);
  const route=pinned.bpmnRoutes!['s-a'];expect(route[route.length-1].x).toBeGreaterThanOrEqual(point.x);expect(route[route.length-1].x).toBeLessThanOrEqual(point.x+pinned.tiles.A.bounds.width);
});
test('branch flow labels retain only explicit conditions and preserve all alias ids during zoom and selection',()=>{
  const p=structuredClone(process);p.flows[1].condition='Retry requested';const bpmn=document(p),atlas=buildAtlas(request(p)),bounds=atlas.tiles.DSC.bounds,viewport={width:1000,height:800},zoom=Math.min(viewport.width/bounds.width,viewport.height/bounds.height)*.9;
  const camera={x:viewport.width/2-(bounds.x+bounds.width/2)*zoom,y:viewport.height/2-(bounds.y+bounds.height/2)*zoom,zoom};
  const visible=visibleAtlas(atlas,{profileId:'test',standard:'UML',sourceRevision:'fixture',elements,relationships:[],diagnostics:[]},camera,viewport,{expanded:new Set(),detailed:new Set()},'S',bpmn);
  expect(visible.links.filter(l=>l.notation==='bpmn')).toHaveLength(5);expect(visible.links.find(l=>l.target==='A')?.label).toBe('Sequence flow · Retry requested');expect(visible.links.find(l=>l.target==='M')?.label).toBe('Sequence flow');expect(visible.links.flatMap(l=>l.recordIds).sort()).toEqual(p.flows.map(f=>f.sourceRecordId).sort());
  expect(segments(atlas.bpmnRoutes!['s-a']).length).toBeGreaterThan(0);
});


test('a single-path sequence uses centered ports and straight connectors',()=>{
  const p=structuredClone(process);p.tasks=p.tasks.filter(t=>t.id!=='A');p.flows=p.flows.filter(f=>f.source!=='A'&&f.target!=='A');
  const atlas=buildAtlas({...request(p),elements:elements.filter(e=>e.id!=='A')});
  for(const flow of p.flows){const route=atlas.bpmnRoutes![flow.sourceRecordId];expect(new Set(route.map(point=>point.x)).size).toBe(1);expect(route).toHaveLength(2);}
});
