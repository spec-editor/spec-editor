import {expect,test} from 'vitest';
import type {BpmnDocument,UmlDocument,UmlElement} from '../contracts';
import {buildAtlas} from './model';
import {visibleAtlas} from './visibility';

const bpmn:BpmnDocument={profileId:'test',standard:'BPMN subset',sourceRevision:'r1',diagnostics:[],processes:[{
  id:'DSC-1',name:'Process',tasks:[{id:'STE-Z',name:'First',status:'confirmed'},{id:'STE-A',name:'Second',status:'confirmed'},{id:'STE-B',name:'Separate',status:'deprecated'}],
  flows:[{sourceRecordId:'r1',source:'STE-Z',target:'STE-A',role:'first'},{sourceRecordId:'r2',source:'STE-Z',target:'STE-A',role:'parallel'}],
  diagnostics:[{code:'disconnected',sourcePath:'DSC-1',message:'2 disconnected step groups'}],
}]};
const element=(id:string,kind:UmlElement['kind'],parent:string|null):UmlElement=>({id,name:id,kind,parent,aspect:'user_scenarios',stereotype:null,properties:[],operations:[],codeLocations:[]});
const uml:UmlDocument={profileId:'test',standard:'UML',sourceRevision:'r1',diagnostics:[],
  elements:[element('DSC-1','activity',null),element('STE-A','action','DSC-1'),element('STE-B','action',null),element('STE-Z','action','DSC-1')],
  relationships:bpmn.processes[0].flows.map(f=>({sourceRecordId:f.sourceRecordId,source:f.source,target:f.target,kind:'controlFlow',label:'next_step'})),
};
const viewport={width:1000,height:800};
const atlas=buildAtlas({jobId:1,aspects:[{id:'user_scenarios',title:'Scenarios',defaultDiagram:'flow',elementTypes:['step','detailed_scenario'],elementCount:4,kernelAdded:false}],elements:uml.elements,bpmn,viewport});
const bounds=atlas.tiles['DSC-1'].bounds;
const zoom=Math.min(viewport.width/bounds.width,viewport.height/bounds.height)*.9;
const camera={x:viewport.width/2-(bounds.x+bounds.width/2)*zoom,y:viewport.height/2-(bounds.y+bounds.height/2)*zoom,zoom};
const empty={expanded:new Set<string>(),detailed:new Set<string>()};

test('process geometry follows directed flow rather than IDs, preserving separate and deprecated tasks',()=>{
  expect(atlas.tiles['STE-Z'].bounds.y).toBeLessThan(atlas.tiles['STE-A'].bounds.y);
  expect(atlas.tiles['STE-B'].parent).toBe('DSC-1');
  expect(atlas.tiles['STE-B'].status).toBe('deprecated');
  expect(atlas.tiles['DSC-1'].diagramNote).toContain('2 disconnected');
  expect(Object.keys(atlas.elementTiles).sort()).toEqual(['DSC-1','STE-A','STE-B','STE-Z']);
  for(const id of ['STE-Z','STE-A','STE-B']){
    const task=atlas.tiles[id].bounds;
    expect(task.x).toBeGreaterThan(bounds.x);expect(task.y).toBeGreaterThan(bounds.y);
    expect(task.x+task.width).toBeLessThan(bounds.x+bounds.width);
    expect(task.y+task.height).toBeLessThan(bounds.y+bounds.height);
  }
});

test('BPMN flows survive parent/task selection, retain parallel source records, and fold with semantic zoom',()=>{
  const geometry=JSON.stringify(atlas);
  const parent=visibleAtlas(atlas,uml,camera,viewport,empty,'DSC-1',bpmn);
  expect(parent.expanded.has('DSC-1')).toBe(true);
  expect(parent.links).toHaveLength(1);
  expect(parent.links[0].notation).toBe('bpmn');
  expect(parent.links[0].recordIds).toEqual(['r1','r2']);
  const task=visibleAtlas(atlas,uml,camera,viewport,parent,'STE-B',bpmn);
  expect(task.links.map(l=>l.recordIds)).toEqual([['r1','r2']]);
  const far=visibleAtlas(atlas,uml,{x:0,y:0,zoom:.5},viewport,task,'DSC-1',bpmn);
  expect(far.links.filter(l=>l.notation==='bpmn')).toHaveLength(0);
  expect(JSON.stringify(atlas)).toBe(geometry);
});

test('adding and linking tasks preserves the process frame and keeps the new flow visible',()=>{
  const added=['STE-N1','STE-N2'],document=structuredClone(bpmn),elements=[...uml.elements,...added.map(id=>element(id,'action','DSC-1'))];document.processes[0].tasks.push(...added.map(id=>({id,name:id,status:'proposed'})));
  const request={jobId:1,aspects:[{id:'user_scenarios',title:'Scenarios',defaultDiagram:'flow',elementTypes:[],elementCount:elements.length,kernelAdded:false}],elements,bpmn:document,viewport};
  const withTasks=buildAtlas({...request,previous:atlas});document.processes[0].flows.push({sourceRecordId:'new-flow',source:added[0],target:added[1],role:'next'});const after=buildAtlas({...request,previous:withTasks});
  expect(after.tiles['DSC-1'].bounds).toEqual(atlas.tiles['DSC-1'].bounds);expect(after.tiles['DSC-1'].unitWidth).toBe(atlas.tiles['DSC-1'].unitWidth);expect(after.tiles['DSC-1'].unitHeight).toBe(atlas.tiles['DSC-1'].unitHeight);
  for(const id of Object.keys(atlas.tiles))expect(after.tiles[id].bounds).toEqual(atlas.tiles[id].bounds);
  const visible=visibleAtlas(after,{...uml,elements},camera,viewport,empty,'DSC-1',document);expect(visible.links.flatMap(link=>link.recordIds)).toContain('new-flow');
});
