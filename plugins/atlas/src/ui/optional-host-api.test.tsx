// @vitest-environment jsdom
// @implements COM-1892 check_optional_host_api
import {expect,test} from 'vitest';
import {act} from 'react';
import {createRoot} from 'react-dom/client';
import {Inspector} from './Inspector';
import {KnowledgeSourceContext} from '../sources/source-context';
import {indexGraph} from '../graph';

(globalThis as {IS_REACT_ACT_ENVIRONMENT?:boolean}).IS_REACT_ACT_ENVIRONMENT=true;

test('COM-1892.check_optional_host_api: a host whose discuss has only render does not throw and the Inspector renders',async()=>{
  const snapshot={elements:[],relationships:[],aspects:[]} as never;
  const source={discuss:{render:()=>null}} as never;
  const props={snapshot,index:indexGraph(snapshot),selection:null,reveal:()=>{},openAspect:()=>{},openElement:()=>{},currentGroup:null,uml:{} as never,bpmn:{} as never,er:{} as never,group:null,atlas:null,openTile:()=>{},close:()=>{},connections:null,connectionFocus:{groupId:null,token:0},scoped:null,lens:new Map(),inspectLinks:()=>{}};
  const host=document.createElement('div');document.body.appendChild(host);
  const root=createRoot(host);
  await act(async()=>{root.render(<KnowledgeSourceContext.Provider value={source}><Inspector {...props}/></KnowledgeSourceContext.Provider>);});
  expect(host.querySelector('[role="tablist"]')).not.toBeNull();
  expect(host.textContent).toContain('Discuss');
  await act(async()=>{root.unmount();});
});
