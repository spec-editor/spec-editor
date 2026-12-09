import { expect,test } from 'vitest';
import { buildAtlas } from './model';
import { visibleAtlas } from './visibility';
import type { UmlDocument } from '../contracts';

const uml:UmlDocument={profileId:'test',standard:'UML 2.5.1',sourceRevision:'r',diagnostics:[],elements:[
  {id:'ENT-1',aspect:'data',name:'Order',kind:'class',stereotype:null,parent:null,operations:[],codeLocations:[],properties:[{id:'FIE-1',sourceElementId:'FIE-1',name:'id',typeName:'string',constraints:[]}]},
  {id:'FIE-1',aspect:'data',name:'id',kind:'property',stereotype:null,parent:'ENT-1',operations:[],properties:[],codeLocations:[]},
  {id:'ENT-2',aspect:'data',name:'Customer',kind:'class',stereotype:null,parent:null,operations:[],properties:[],codeLocations:[]},
],relationships:[
  {sourceRecordId:'r1',source:'ENT-1',target:'ENT-2',kind:'association',label:'references'},
  {sourceRecordId:'r2',source:'ENT-1',target:'ENT-2',kind:'association',label:'references'},
]};
const viewport={width:900,height:650};
const atlas=buildAtlas({jobId:1,elements:uml.elements,aspects:[{id:'data',title:'Data',defaultDiagram:'class',elementTypes:['entity','field'],elementCount:3,kernelAdded:false}],viewport});
const empty=()=>({expanded:new Set<string>(),detailed:new Set<string>()});

test('zoom reveals canonical nodes and fields, then folds them without moving geometry',()=>{
  const geometry=JSON.stringify(atlas);
  const far=visibleAtlas(atlas,uml,{x:30,y:30,zoom:.7},viewport,empty());
  expect(far.tiles).toHaveLength(1);expect(far.visibleElementIds.size).toBe(0);
  const near=visibleAtlas(atlas,uml,{x:30,y:30,zoom:2},viewport,far);
  expect(near.visibleElementIds.has('ENT-1')).toBe(true);expect(near.visibleElementIds.has('FIE-1')).toBe(true);
  expect(near.links[0].recordIds).toEqual(['r1','r2']);expect(near.links[0].kind).toBe('association');
  const back=visibleAtlas(atlas,uml,{x:30,y:30,zoom:.7},viewport,near);
  expect(back.tiles).toHaveLength(1);expect(back.visibleElementIds.has('FIE-1')).toBe(false);
  expect(JSON.stringify(atlas)).toBe(geometry);
  expect(atlas.elementTiles['FIE-1']).toBe('ENT-1');
});

test('a threshold has hysteresis so a small zoom reversal does not flicker',()=>{
  const opened=visibleAtlas(atlas,uml,{x:30,y:30,zoom:1.3},viewport,empty());
  expect(opened.expanded.has('@aspect:data')).toBe(true);
  const slightReverse=visibleAtlas(atlas,uml,{x:30,y:30,zoom:1.15},viewport,opened);
  expect(slightReverse.expanded.has('@aspect:data')).toBe(true);
  const closed=visibleAtlas(atlas,uml,{x:30,y:30,zoom:1},viewport,slightReverse);
  expect(closed.expanded.has('@aspect:data')).toBe(false);
});

test('selected local connections are not cut by the overview edge budget',()=>{
  const many:UmlDocument={...uml,relationships:Array.from({length:70},(_,i)=>({sourceRecordId:'r'+i,source:'ENT-1',target:'ENT-2',kind:'dependency',label:'type_'+i}))};
  const view=visibleAtlas(atlas,many,{x:30,y:30,zoom:2},viewport,empty(),'ENT-1');
  expect(view.links).toHaveLength(70);
  expect(view.links.flatMap(link=>link.recordIds)).toHaveLength(70);
});
