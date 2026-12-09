import {expect,test,vi} from 'vitest';
import {readFileSync} from 'node:fs';
import type {Frame,PreparedView,Snapshot} from '../contracts';
import {initialNavigation} from '../navigation/state';
import {preparedContext} from '../graph/prepared-context';
import {canonicalSpokenId,contextKey,interpret,producerRequest,summarize} from './commands';
import {encodeWav,localOutput} from './providers';
const view:PreparedView=JSON.parse(readFileSync(new URL('../../fixtures/prepared-views/scenario-investigation.json',import.meta.url),'utf8'));
const snapshot={sourcePath:'/p',revision:'r',aspects:[{id:'data_entities',title:'Data Entities'}],elements:[
  {id:'DSC-007',title:'Login',aspect:'user_scenarios',elementType:'scenario',status:'confirmed'},
  {id:'DSC-008',title:'Login',aspect:'user_scenarios'},
  {id:'CA-030',title:'ExamplePlugin Class',aspect:'implementation'},
],relationships:[]} as unknown as Snapshot;
const frame=initialNavigation.current;
test('spoken identifiers navigate only when the entire request is a navigation instruction',()=>{
  expect(canonicalSpokenId('DSC zero zero seven')).toBe('DSC-007');
  expect(canonicalSpokenId('CA 30')).toBe('CA-030');

  expect(interpret('open DSC zero zero seven',snapshot,frame)).toEqual({kind:'command',command:{kind:'element',id:'DSC-007'}});
  expect(interpret('show gaps for DSC-007',snapshot,frame).kind).toBe('request');
  expect(interpret('open DSC-999',snapshot,frame).kind).toBe('notice');
  const result=interpret('open Login',snapshot,frame);expect(result.kind).toBe('choices');
  if(result.kind==='choices')expect(result.choices.map(c=>c.label)).toEqual(['DSC-007 · Login','DSC-008 · Login']);
});
test('analytical views require supplied capabilities and demos require an explicit command',()=>{
  expect(interpret('show gaps',snapshot,frame).kind).toBe('request');
  expect(interpret('show priorities',snapshot,{...frame,preparedView:view})).toEqual({kind:'command',command:{kind:'representation',value:'priority'}});
  expect(interpret('load scenario demo',snapshot,frame)).toEqual({kind:'command',command:{kind:'demo',id:'scenario-investigation'}});
  expect(interpret('show ER model',snapshot,frame)).toEqual({kind:'command',command:{kind:'aspect',id:'data_entities'}});
  expect(interpret('show WIP',snapshot,{...frame,preparedView:view})).toEqual({kind:'command',command:{kind:'representation',value:'work'}});
});
test('follow-up context retains cyclic hop occurrences, scope and revision; camera changes are independent',()=>{
  const current:Frame={...frame,scope:{kind:'prepared',viewId:view.id},preparedView:view,representation:'traces',selection:{kind:'trace',pathId:view.traces!.paths[0].id,hop:1}};
  const ctx=preparedContext(snapshot,current),request=producerRequest('What about this step?','en',ctx,'turn-1');
  expect(request.previousTurnId).toBe('turn-1');expect(request.context.selectedTraceHop).toBe(1);expect(request.context.scope.kind).toBe('prepared');
  expect(contextKey(preparedContext(snapshot,{...current,camera:{x:900,y:2,zoom:42}}))).toBe(contextKey(ctx));
  expect(contextKey(preparedContext(snapshot,{...current,selection:{kind:'trace',pathId:view.traces!.paths[0].id,hop:2}}))).not.toBe(contextKey(ctx));
  expect(summarize(snapshot,current)).toContain('does not establish implementation coverage');
  expect(summarize(snapshot,{...current,selection:{kind:'workItem',id:'demo-gap'}})).toContain('Illustrative demo.');
  expect(summarize(snapshot,{...current,representation:'priority'})).toContain('5 supplied prioritized work items');
  expect(summarize(snapshot,{...current,representation:'gaps'})).toContain('1 supplied gap findings');
});
test('audio adapter emits interoperable mono 16 kHz PCM WAV and clamps input',async()=>{
  const bytes=await encodeWav(new Float32Array([-2,0,2])).arrayBuffer(),data=new DataView(bytes);
  expect(new TextDecoder().decode(bytes.slice(0,4))).toBe('RIFF');expect(data.getUint32(24,true)).toBe(16000);expect(data.getUint16(22,true)).toBe(1);
  expect(data.getInt16(44,true)).toBe(-32768);expect(data.getInt16(48,true)).toBe(32767);expect(data.getUint32(40,true)).toBe(6);
});

test('late output callbacks cannot stop a newer spoken reply',()=>{
  const queued:SpeechSynthesisUtterance[]=[],end=vi.fn(),error=vi.fn();
  vi.stubGlobal('window',{speechSynthesis:{getVoices:()=>[{lang:'en-US',localService:true}],cancel:()=>{},speak:(u:SpeechSynthesisUtterance)=>queued.push(u)}});
  vi.stubGlobal('SpeechSynthesisUtterance',class {text:string;constructor(text:string){this.text=text;}});
  try{
    localOutput.speak('First','en',end,error);localOutput.speak('Second','en',end,error);
    queued[0].onend!(new Event('end') as SpeechSynthesisEvent);expect(end).not.toHaveBeenCalled();
    queued[1].onend!(new Event('end') as SpeechSynthesisEvent);expect(end).toHaveBeenCalledTimes(1);
    localOutput.stop();queued[1].onerror!({error:'audio-busy'} as SpeechSynthesisErrorEvent);expect(error).not.toHaveBeenCalled();
  }finally{vi.unstubAllGlobals();}
});
