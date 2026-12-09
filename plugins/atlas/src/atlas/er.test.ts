import {expect,test} from 'vitest';
import type {ErDocument,ErRelationship,UmlDocument} from '../contracts';
import {buildAtlas} from './model';
import {visibleAtlas} from './visibility';
import {crossesInterior,orthogonalRoute} from '../layout/orthogonal';
import {initialNavigation,navigate} from '../navigation/state';
import {preparedContext} from '../graph/prepared-context';
import {crowFootBound} from '../renderers/ErEdge';
import {placeErLabels} from '../layout/er-labels';
import capture from '../../fixtures/er-layout-capture.json';
import {routeQuality} from '../layout/route-quality';

const relation=(id:string,source:string,target:string,extra:Partial<ErRelationship>={}):ErRelationship=>({sourceRecordId:id,source,target,sourceEndpointId:source,targetEndpointId:target,relationshipType:'references',role:'related',kind:'association',sourceMultiplicity:null,targetMultiplicity:null,sourceRole:null,targetRole:null,sourceNavigable:null,targetNavigable:null,methodologyCardinality:'many-to-many',...extra});
const er:ErDocument={profileId:'test',sourceRevision:'r',entities:Array.from({length:14},(_,i)=>({id:'E'+i,name:'Entity '+i,tableName:null,status:'confirmed',fields:i===0?[{id:'F',name:'owner',dataType:'uuid',required:true,unique:true,primaryKey:true,foreignKey:null,status:'confirmed'}]:[]})),relationships:[relation('r1','E0','E1'),relation('r2','E0','E1',{role:'another'}),relation('r3','E1','E0'),relation('r4','E0','E2'),relation('r5','E2','E3'),relation('r6','E3','E0')],omittedRecords:[],diagnostics:[]};
const uml:UmlDocument={profileId:'test',standard:'UML 2.5.1',sourceRevision:'r',diagnostics:[],elements:[...er.entities.map(e=>({id:e.id,aspect:'data_entities',name:e.name,kind:'class' as const,stereotype:null,parent:null,properties:e.fields.map(f=>({id:f.id,sourceElementId:f.id,name:f.name,typeName:f.dataType,constraints:[]})),operations:[],codeLocations:[]})),{id:'F',name:'owner',aspect:'data_entities',kind:'property',stereotype:null,parent:'E0',properties:[],operations:[],codeLocations:[]}],relationships:er.relationships.map(r=>({sourceRecordId:r.sourceRecordId,source:r.source,target:r.target,kind:'association',label:'references'}))};
const request={jobId:1,elements:uml.elements,er,aspects:[{id:'data_entities',title:'Data Entities',defaultDiagram:'er',elementTypes:['entity','field'],elementCount:15,kernelAdded:false}],viewport:{width:900,height:650}};
test('topology packing and cached routes retain every entity, field and parallel record',()=>{
  const atlas=buildAtlas(request),obstacles=Object.values(atlas.tiles).filter(t=>t.notation==='erEntity').map(t=>t.bounds);
  expect(Object.keys(atlas.elementTiles)).toHaveLength(15);expect(atlas.elementTiles.F).toBe('E0');expect(atlas.erRouteFailures).toBe(0);
  for(const route of Object.values(atlas.erRoutes!))for(let i=1;i<route.length;i++){expect(route[i].x===route[i-1].x||route[i].y===route[i-1].y).toBe(true);expect(obstacles.some(r=>crossesInterior(route[i-1],route[i],r))).toBe(false);}
  const before=JSON.stringify(atlas),empty={expanded:new Set<string>(),detailed:new Set<string>()};
  const all=visibleAtlas(atlas,uml,{x:0,y:0,zoom:4},{width:2000,height:1400},empty,undefined,undefined,undefined,er);
  const selected=visibleAtlas(atlas,uml,{x:0,y:0,zoom:4},{width:2000,height:1400},all,'E0',undefined,undefined,er);
  expect(selected.links.filter(l=>l.er).flatMap(l=>l.recordIds).sort()).toEqual(all.links.filter(l=>l.er).flatMap(l=>l.recordIds).sort());
  expect(JSON.stringify(atlas)).toBe(before);
});
test('orthogonal routing avoids an intervening rectangle and unknown bounds are never rendered as zero',()=>{
  const obstacle={x:40,y:-20,width:40,height:40},route=orthogonalRoute({x:0,y:0},{x:120,y:0},[obstacle],10)!;
  expect(route.length).toBeGreaterThan(2);expect(route.some((p,i)=>i>0&&crossesInterior(route[i-1],p,obstacle))).toBe(false);
  expect(['0..1','1','0..*','1..*'].map(crowFootBound)).toEqual(['zeroOne','one','zeroMany','oneMany']);
  expect(crowFootBound(null)).toBeNull();expect(crowFootBound('2..5')).toBeNull();
});
test('notation changes preserve camera, scope and selection and participate in Back and producer context',()=>{
  const selected=navigate(initialNavigation,{type:'select',selection:{kind:'element',id:'F'}}),camera={x:25,y:48,zoom:3};
  const changed=navigate(selected,{type:'dataNotation',value:'uml',previousCamera:camera});
  expect(changed.current.selection).toEqual(selected.current.selection);expect(changed.current.scope).toEqual(selected.current.scope);expect(changed.transition).toBe(selected.transition);expect(changed.current.camera).toEqual(camera);
  expect(preparedContext({sourcePath:'/p',revision:'r'},changed.current).dataNotation).toBe('uml');
  expect(navigate(changed,{type:'back'}).current.dataNotation).toBeUndefined();
});
test('semantic groups retain all entity mappings beyond one diagram page',()=>{
  const large={...er,entities:Array.from({length:61},(_,i)=>({...er.entities[1],id:'E'+i})),relationships:[]};
  const doc={...uml,elements:large.entities.map(e=>({...uml.elements[1],id:e.id,properties:[]}))};
  const atlas=buildAtlas({...request,er:large,elements:doc.elements});
  expect(Object.keys(atlas.elementTiles)).toHaveLength(61);
  for(const id of Object.values(atlas.elementTiles)){expect(atlas.tiles[id].bounds.width).toBeGreaterThan(0);expect(Number.isFinite(atlas.tiles[id].bounds.x)).toBe(true);}
});
test('identical parallel records share a route without losing record identities or moving ports outside entities',()=>{
  const parallel={...er,relationships:Array.from({length:1000},(_,i)=>relation('parallel-'+i,'E0','E1'))};
  const atlas=buildAtlas({...request,er:parallel});
  expect(Object.keys(atlas.erRoutes!)).toHaveLength(1000);expect(atlas.erRoutes!['parallel-0']).toBe(atlas.erRoutes!['parallel-999']);expect(atlas.erRouteFailures).toBe(0);
});
test('compact label targets have independent hit areas instead of overlapping on reciprocal links',()=>{
  const labels=placeErLabels(['a','b','c'].map(id=>({id,points:[{x:0,y:0},{x:120,y:0}],width:28,height:28})),[],2);
  expect(labels.size).toBe(3);const xs=[...labels.values()].map(p=>p.x).sort((a,b)=>a-b);expect(xs[1]-xs[0]).toBeGreaterThanOrEqual(32);expect(xs[2]-xs[1]).toBeGreaterThanOrEqual(32);
});
test('the captured reciprocal ER graph retains every record with separate lanes and at most one crossing',()=>{
  const document=capture as ErDocument;
  const elements=document.entities.map(entity=>({...uml.elements[0],id:entity.id,name:entity.name,properties:entity.fields.map(field=>({id:field.id,sourceElementId:field.id,name:field.name,typeName:field.dataType,constraints:[]}))}));
  const atlas=buildAtlas({...request,er:document,elements}),quality=routeQuality(atlas.erRoutes!);
  expect(Object.keys(atlas.erRoutes!).sort()).toEqual(document.relationships.map(r=>r.sourceRecordId).sort());
  expect(atlas.erRouteFailures).toBe(0);expect(quality.overlapLength).toBeLessThan(1e-6);expect(quality.crossings).toBeLessThanOrEqual(1);
  const boxes=document.entities.map(e=>atlas.tiles[atlas.elementTiles[e.id]].bounds);
  for(let i=0;i<boxes.length;i++)for(let j=0;j<i;j++){const a=boxes[i],b=boxes[j];expect(a.x>=b.x+b.width||b.x>=a.x+a.width||a.y>=b.y+b.height||b.y>=a.y+a.height).toBe(true);}
  for(const points of Object.values(atlas.erRoutes!))for(let i=1;i<points.length;i++)expect(boxes.some(box=>crossesInterior(points[i-1],points[i],box))).toBe(false);
  expect(atlas.erRegions?.find(r=>r.id==='unassociated')?.entityIds).toHaveLength(10);
  const fieldLink=document.relationships.find(r=>r.sourceEndpointId==='FIE-009')!,owner=atlas.tiles[atlas.elementTiles[fieldLink.source]].bounds;
  expect(atlas.erRoutes![fieldLink.sourceRecordId][0].y).toBeCloseTo(owner.y+(112+8*32)*owner.width/320,6);
});
test('route quality measures shared paths and T junctions independently of obstacle avoidance and aliases',()=>{
  const a=[{x:0,y:0},{x:100,y:0}],b=[{x:20,y:0},{x:80,y:0}],c=[{x:50,y:-20},{x:50,y:0}];
  const quality=routeQuality({a,alias:a,b,c});expect(quality.paths).toBe(3);expect(quality.overlapLength).toBe(60);expect(quality.crossings).toBe(2);
});
test('a persisted pin moves its canonical entity without moving unrelated tiles or losing field identity',()=>{
  const before=buildAtlas(request),point={x:before.tiles.E0.bounds.x+30,y:before.tiles.E0.bounds.y+25};
  const after=buildAtlas({...request,pins:{E0:point}});
  expect(after.tiles.E0.bounds.x).toBe(point.x);expect(after.tiles.E0.bounds.y).toBe(point.y);expect(after.elementTiles.F).toBe('E0');
  for(const id of Object.keys(before.tiles).filter(id=>id!=='E0'))expect(after.tiles[id].bounds).toEqual(before.tiles[id].bounds);
});
