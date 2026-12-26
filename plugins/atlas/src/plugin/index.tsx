import {useEffect,useState} from 'react';
import {KnowledgeCanvas} from '../KnowledgeCanvas';
import {createHostSource,type HostKnowledgeSource} from '../sources/host-source';
import {loadBrowserCore} from '../wasm/core';
import type {AtlasHostGlobals,AtlasView,ViewComponentProps} from './shell';
import {validateHostGlobals} from './host-globals';
import {withLoadTimeout} from './load-timeout';
export type {AtlasHostGlobals,AtlasView,ViewComponentProps} from './shell';
export type {AtlasChromeOptions,AtlasDiagnostics,AtlasInitialView,AtlasViewState,Representation} from '../embedding/host-api';
declare const __ATLAS_BUILD_INFO__:{sourceCommit:string;builtAt:string;dirty:boolean};
export const manifest={name:'atlas',version:'0.2.0',entry:'atlas.js',styles:['atlas.css'],...__ATLAS_BUILD_INFO__};
const entryUrl=import.meta.url;
const core=()=>loadBrowserCore(new URL('./viz_core_bg.wasm',entryUrl));
let initialized:ReturnType<typeof core>|undefined;
export default function register(shell:AtlasHostGlobals){
  validateHostGlobals(shell);
  function AtlasViewComponent(props:ViewComponentProps){
    const [source,setSource]=useState<HostKnowledgeSource|null>(null),[error,setError]=useState('');
    useEffect(()=>{let active=true;const host=shell.atlas;if(!host){setError('The host must provide the diagram host API');return;}
      (initialized??=core()).then(runtime=>{if(!active)return;host.reportMetrics?.(runtime.metrics);const created=createHostSource(host,{...runtime,async compile(packet){const model=await runtime.compile(packet);if(active)host.reportMetrics?.({...runtime.metrics});return model;}});
        return withLoadTimeout(created.snapshot()).then(()=>{if(active)setSource(created);});}).catch(e=>{if(active)setError(e instanceof Error?e.message:String(e));});return()=>{active=false;};
    },[]);
    if(error)return <div className="se-atlas" data-state="error" data-chrome={props.chrome??shell.atlas?.chrome} role="alert">Diagram integration: {error}</div>;
    if(!source)return <div className="se-atlas loading-state" style={{padding:40}} data-chrome={props.chrome??shell.atlas?.chrome} role="status">Initializing diagram…</div>;
    return <KnowledgeCanvas source={source} selectedId={props.selectedId} onSelect={props.onSelect}
      editingEnabled={props.editingEnabled??shell.atlas?.editingEnabled}
      chrome={props.chrome??shell.atlas?.chrome} toolbarContainer={props.toolbarContainer===undefined?shell.atlas?.toolbarContainer:props.toolbarContainer}
      rootId={props.rootId??shell.atlas?.rootId} onDiagnostics={props.onDiagnostics??shell.atlas?.onDiagnostics} theme={props.theme}
      initialView={props.initialView??shell.atlas?.initialView} representation={props.representation??shell.atlas?.representation} onViewChange={props.onViewChange??shell.atlas?.onViewChange}
      overviewTitle={props.overviewTitle??shell.atlas?.overviewTitle} viewQuestion={props.viewQuestion??shell.atlas?.viewQuestion}emptyInspectorHint={props.emptyInspectorHint??shell.atlas?.emptyInspectorHint}
      teamCamera={props.teamCamera} teamFollowLocked={props.teamFollowLocked} teamInspectorOpen={props.teamInspectorOpen} onCameraChange={props.onCameraChange} onInspectorOpenChange={props.onInspectorOpenChange}
      features={{prepared:false,overlays:props.overlays??shell.atlas?.overlays,loadCoverage:shell.atlas?.loadCoverage}}/>;
  }
  // Tile label «Model»
  const view:AtlasView={id:'atlas',label:'Model',tip:'Explore and edit the methodology knowledge graph',timeAxis:'design',mediaAxis:'image',ownInspector:true,component:AtlasViewComponent};
  // @implements CON-207 — the Atlas view is registered through api.registerView only.
  shell.api.registerView(view);
}
