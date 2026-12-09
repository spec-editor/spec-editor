import * as React from 'react';
import * as ReactDOM from 'react-dom';
import * as jsxRuntime from 'react/jsx-runtime';
import * as xyflow from '@xyflow/react';
import {createRoot} from 'react-dom/client';
import {scenarioFixture} from './scenario-fixture';
import {overlayFixtures} from './overlay-fixtures';
import coverageFixture from '../src/embedding/fixtures/coverage-divergence.json';
import {validateDivergence} from '../src/embedding/coverage';
import {memoryHost} from './memory-host';
import {preparedFixtures} from './prepared-fixtures';
import type {AtlasInitialView,AtlasViewState,Representation} from '../src/embedding/host-api';
import type {AtlasHostGlobals,AtlasView} from '../src/plugin/shell';
import '@xyflow/react/dist/style.css';
import './style.css';
const query=new URLSearchParams(location.search);
if(query.has('hostChrome'))document.documentElement.dataset.hostChrome='true';
if(query.get('theme')==='dark')document.documentElement.dataset.theme='dark';
const {pluginOrigin}=await(await fetch('/harness-config.json')).json();
const packet=await(await fetch('/snapshot.json')).json();if(query.has('generic')){packet.snapshot.methodologyName='custom-ontology';packet.snapshot.methodology.name='custom-ontology';packet.notationProfile=null;}scenarioFixture(packet,query.get('scenarioFixture'),query.get('nextStep'));const details=await(await fetch('/details.json')).json();const memory=memoryHost(packet,details),views:AtlasView[]=[];
const metrics:Record<string,unknown>={reactVersion:React.version,xyflowVersion:'12.12.0',workerUrls:[]};
const preparedControl={calls:0,delayMs:Number(query.get('preparedDelay')??0),changes:[] as AtlasViewState[]};
if(query.has('prepared'))memory.api.loadPrepared=async signal=>{preparedControl.calls++;await new Promise(resolve=>setTimeout(resolve,preparedControl.delayMs));if(signal?.aborted)throw new DOMException('Cancelled','AbortError');if(query.has('preparedError'))throw new Error('Harness catalog refused');const catalog=preparedFixtures(memory.packet.snapshot);if(query.has('stalePrepared'))for(const entry of catalog.fixtures)entry.validation.view!.sourceRevision='stale';return catalog;};
const initialView:AtlasInitialView|undefined=query.has('initialView')||query.has('initialRepresentation')?{viewId:query.get('initialView')??undefined,representation:(query.get('initialRepresentation')??undefined) as Representation|undefined}:undefined;
const coverageControl={mode:query.get('coverage')??'full',delayMs:30,calls:[] as (string|null)[]};
if(query.has('coverage'))memory.api.loadCoverage=async(aspect,signal)=>{coverageControl.calls.push(aspect??null);await new Promise(resolve=>setTimeout(resolve,coverageControl.delayMs));if(signal?.aborted)throw new DOMException('Cancelled','AbortError');const fixture=validateDivergence(structuredClone(coverageFixture));if(coverageControl.mode==='no-acceptance')delete fixture.acceptance_counts;return validateDivergence(coverageControl.mode==='error'?{error:'Harness coverage refused'}:coverageControl.mode==='partial'?{}:fixture);};
memory.api.reportMetrics=value=>{metrics.core=value;};
memory.api.onDiagnostics=value=>{metrics.diagnostics=value;metrics.diagnosticCalls=Number(metrics.diagnosticCalls??0)+1;};
let workerConstructions=0;const NativeWorker=window.Worker;
window.Worker=class extends NativeWorker {compileCount=0;constructor(url:string|URL,options?:WorkerOptions){if(query.has('noWorkers')||(query.has('mainCore')&&workerConstructions++===0))throw new Error('Harness disables workers');(metrics.workerUrls as string[]).push(String(url));super(url,options);this.addEventListener('message',event=>{const h=(window as any).__atlasHarness;if(h&&query.has('debugLayout')&&event.data.atlas)h.debugAtlas=event.data.atlas;});}postMessage(message:any,options:Transferable[]|StructuredSerializeOptions=[]){if((query.has('coreWorkerCrash')&&message.operation==='init')||(query.has('coreRuntimeCrash')&&message.operation==='compile'&&++this.compileCount===2)){setTimeout(()=>this.dispatchEvent(new ErrorEvent('error',{message:'Harness rejects asynchronous worker load',cancelable:true})),0);return;}const transfer=Array.isArray(options)?options:options.transfer??[];const h=(window as any).__atlasHarness;if(h&&query.has('debugLayout')&&message.sourceRevision)h.debugRequest=message;if(query.has('slowLayout')&&message.sourceRevision)setTimeout(()=>super.postMessage(message,transfer),600);else super.postMessage(message,transfer);}};
WebAssembly.instantiateStreaming=async()=>{throw new Error('The host static route deliberately does not support streaming');};
if(!query.has('noSpeech'))memory.setSpeech({settings:{provider:'host-whisper'},async status(){return {engine:'harness-recognizer',ready:true,model:'synthetic',maxSeconds:30};},async transcribe(audio,language){const bytes=await audio.arrayBuffer();if(new TextDecoder().decode(bytes.slice(0,4))!=='RIFF')throw new Error('Expected WAV');metrics.lastAudioBytes=bytes.byteLength;return {transcript:'Open Data Entities',language,engine:'harness-recognizer',processingMs:1};}});
const shell:AtlasHostGlobals={React,ReactDOM,jsxRuntime,xyflow,atlas:memory.api,api:{registerView(view){views.push(view);}}};(window as unknown as {__specEditor:AtlasHostGlobals}).__specEditor=shell;
const invalid=query.get('hostGlobals');
if(invalid==='missing-xyflow')Reflect.deleteProperty(shell,'xyflow');
if(invalid==='partial-xyflow')Reflect.set(shell,'xyflow',{Handle:xyflow.Handle,Position:xyflow.Position});
if(invalid==='missing-api')Reflect.deleteProperty(shell,'api');
const started=performance.now();
let module:typeof import('../src/plugin/index')|undefined;
try{module=await import(/* @vite-ignore */ pluginOrigin+'/atlas.js');module!.default(shell);}
catch(error){if(!invalid)throw error;const root=document.getElementById('root')!;root.setAttribute('role','alert');root.textContent=String(error);}
metrics.moduleLoadMs=performance.now()-started;
if(module){
const view=views.find(v=>v.id==='atlas');if(!view)throw new Error('Atlas did not register');
const stylesheet=document.createElement('link');stylesheet.rel='stylesheet';stylesheet.href=pluginOrigin+'/atlas.css';document.head.append(stylesheet);
const mounted=performance.now();let lastTick=mounted,maxGap=0;const ticks=setInterval(()=>{const now=performance.now();maxGap=Math.max(maxGap,now-lastTick);lastTick=now;},16);
const observer=new MutationObserver(()=>{if(document.querySelector('[data-testid^="aspect-"]')){metrics.firstRenderMs=performance.now()-mounted;metrics.maxMainThreadGapMs=Math.max(maxGap,performance.now()-lastTick);clearInterval(ticks);observer.disconnect();}});observer.observe(document.body,{childList:true,subtree:true});
let selectExternal:(id:string|null)=>void=()=>{},toggleMount:()=>void=()=>{},controlRepresentation:(value:Representation)=>void=()=>{};
function Harness(){
  const [selected,setSelected]=React.useState<string|null>(null),[visible,setVisible]=React.useState(true),[withChanges,setWithChanges]=React.useState(true),[toolbar,setToolbar]=React.useState<HTMLDivElement|null>(null);
  const [representation,setRepresentation]=React.useState<Representation>((query.get('controlledRepresentation')??initialView?.representation??'map') as Representation);
  selectExternal=setSelected;toggleMount=()=>setVisible(v=>!v);controlRepresentation=setRepresentation;
  React.useEffect(()=>{
    if(!query.has('syncView'))return;
    const pop=()=>setRepresentation(new URLSearchParams(location.search).get('view')==='trace'?'traces':'map');
    window.addEventListener('popstate',pop);return()=>window.removeEventListener('popstate',pop);
  },[]);
  const onViewChange=(state:AtlasViewState)=>{
    preparedControl.changes.push(state);
    if(query.has('controlled')&&!query.has('declineViewChanges'))setRepresentation(state.representation);
    if(query.has('syncView')){
      const url=new URL(location.href),tile=state.representation==='traces'?'trace':'atlas';
      if(url.searchParams.get('view')!==tile){url.searchParams.set('view',tile);history.pushState(null,'',url);}
    }
  };
  if(query.has('apiViewOptions')){memory.api.initialView=initialView;memory.api.onViewChange=onViewChange;}
  return <>
    <div className="host-toolbar"><strong>Host harness · in-memory writes</strong><button onClick={()=>setSelected('ENT-001')}>Host select ENT-001</button><button onClick={()=>setSelected('DSC-029')}>Host select DSC-029</button><button onClick={()=>document.documentElement.dataset.theme=document.documentElement.dataset.theme==='dark'?'light':'dark'}>Host theme</button><button onClick={toggleMount}>Mount / unmount</button>{query.has('overlays')&&<button onClick={()=>setWithChanges(value=>!value)}>{withChanges?'Remove Changes overlay':'Restore Changes overlay'}</button>}<span data-testid="host-selection">{selected??'none'}</span><span data-testid="host-style-sentinel">Host style unchanged</span>{query.has('controlled')&&<span data-testid="host-representation">{representation}</span>}</div>
    {query.has('hostChrome')&&<div className="host-header"><strong>Spec Editor</strong><div data-testid="host-toolbar-slot" ref={setToolbar}/></div>}
    <div className="host-content">
      {query.has('hostChrome')&&<aside className="host-tree" aria-label="Host model tree"><button onClick={()=>setSelected('@project')}>Project root</button>{packet.snapshot.aspects.map((aspect:any)=><button key={aspect.id} aria-pressed={selected===aspect.id} onClick={()=>setSelected(aspect.id)}>{aspect.title}</button>)}</aside>}
      <div className="host-canvas">{visible&&React.createElement(view!.component,{
        chrome:query.has('hostChrome')?'host':undefined,toolbarContainer:toolbar,overviewTitle:query.get('overviewTitle')??undefined,emptyInspectorHint:query.get('emptyInspectorHint')??undefined,rootId:'@project',
        initialView:query.has('apiViewOptions')?undefined:initialView,representation:query.has('controlled')?representation:undefined,onViewChange:query.has('apiViewOptions')?undefined:onViewChange,
        overlays:query.has('overlays')?overlayFixtures.filter(overlay=>withChanges||overlay.id!=='changes'):undefined,selectedId:selected,onSelect:setSelected,setViewMode:()=>{},window:'24h',
      })}</div>
    </div>
  </>;
}
(window as any).__atlasHarness={memory,metrics,views,coverageControl,preparedControl,select:(id:string|null)=>selectExternal(id),representation:(value:Representation)=>controlRepresentation(value),toggle:()=>toggleMount()};
createRoot(document.getElementById('root')!).render(<Harness/>);
}
