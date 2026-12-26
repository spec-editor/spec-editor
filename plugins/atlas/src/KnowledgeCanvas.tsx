import {hostColor} from './embedding/palette';
import atlasWorkerUrl from './workers/atlas.worker.ts?worker&url';
import {moduleWorker} from './workers/create-worker';
import { lazy,Suspense,useCallback, useDeferredValue, useEffect, useMemo, useRef, useState } from 'react';
import {createPortal} from 'react-dom';
import type {AtlasChromeOptions,AtlasHostApi} from './embedding/host-api';
import { ReactFlow, ReactFlowProvider, Background, MiniMap, Controls, useReactFlow, getViewportForBounds, type Node, type Edge, type Viewport } from '@xyflow/react';
import type { BpmnDocument,ErDocument, Snapshot, Destination, PreparedView, Selection, UmlDocument, Camera,Representation } from './contracts';
import { indexGraph } from './graph';
import { initialNavigation,supportsRepresentation,type Action } from './navigation/state';
import {useViewNavigation,viewState} from './embedding/view-navigation';
import type {KnowledgeSource} from './sources/knowledge-source';
import {KnowledgeSourceContext} from './sources/source-context';
import { Inspector } from './ui/Inspector';
import { UmlNode, type UmlCanvasNode } from './renderers/UmlNode';
import { UmlEdge, type UmlCanvasEdge } from './renderers/UmlEdge';
import type { Atlas, AtlasRequest, AtlasResult } from './atlas/model';
import { visibleAtlas } from './atlas/visibility';
import {projectGenericAtlas} from './projections/generic';
import { renderScene } from './atlas/scene';
import { connectionsFor } from './graph/connections';
import { ConnectionDock } from './ui/ConnectionDock';
import type { ConnectionFocus } from './ui/ConnectionsBrowser';
import {scopeIndex,lensIndex} from './graph/scope';
import {preparedContext} from './graph/prepared-context';
import {PreparedViewLoader} from './ui/PreparedViewLoader';
import {InvestigationBar} from './ui/InvestigationBar';
import {CoverageWorkspace} from './ui/CoverageWorkspace';
import {CoverageInspector} from './ui/CoverageInspector';
import {selectionReferences} from './graph/investigations';
import {VoicePanel} from './ui/VoicePanel';
import {ErToolbar} from './ui/ErToolbar';
import './styles.css';
import './uml.css';
import './connections.css';
import './prepared.css';
import './coverage.css';
import './investigations.css';
import './er.css';
import './embedding.css';
import './editing.css';
import {useCanvasEditing,EditingContext} from './editing/controller';
import {CanvasEditTools} from './editing/Editor';
import {useAtlasOverlays,OverlaySlots,noOverlays,type DiagramOverlay} from './embedding/overlays';
import {tileMembership,aggregateOverlay} from './atlas/decorations';
import './overlays.css';
import './host-chrome.css';
import {statusCounts} from './atlas/status';
import {StatusLegend,useStatusPalette} from './ui/StatusLayer';
import {adaptHostCoverage,type HostCoverageReport,type LoadCoverage} from './embedding/coverage';
import {HostCoverageInspector,type CoverageCellSelection} from './ui/HostCoverage';

const nodeTypes={uml:UmlNode};
const edgeTypes={uml:UmlEdge};
const maxZoom=1000000;
const TraceWorkspace=lazy(()=>import('./ui/TraceWorkspace').then(module=>({default:module.TraceWorkspace})));
const WorkWorkspace=lazy(()=>import('./ui/WorkWorkspace').then(module=>({default:module.WorkWorkspace})));
const InvestigationInspector=lazy(()=>import('./ui/InvestigationInspector').then(module=>({default:module.InvestigationInspector})));

export interface KnowledgeCanvasProps extends AtlasChromeOptions {source:KnowledgeSource;selectedId?:string|null;onSelect?:(id:string|null)=>void;theme?:'light'|'dark';teamCamera?:{x:number;y:number;zoom:number}|null;teamFollowLocked?:boolean;teamInspectorOpen?:boolean|null;onCameraChange?:(camera:{x:number;y:number;zoom:number})=>void;onInspectorOpenChange?:(open:boolean)=>void;features?:{prepared?:boolean;overlays?:readonly DiagramOverlay[];loadCoverage?:LoadCoverage};}
export function KnowledgeCanvas(props:KnowledgeCanvasProps){
  const inherited=()=>typeof document!=='undefined'&&(document.documentElement.dataset.theme==='dark'||document.documentElement.classList.contains('dark'))?'dark' as const:'light' as const;
  const [theme,setTheme]=useState(inherited);
  useEffect(()=>{const observer=new MutationObserver(()=>setTheme(inherited()));observer.observe(document.documentElement,{attributes:true,attributeFilter:['data-theme','class']});return()=>observer.disconnect();},[]);
  return <div className="se-atlas" data-chrome={props.chrome??'atlas'} data-theme={props.theme??theme}><KnowledgeSourceContext.Provider value={props.source}><CanvasLoader {...props} theme={props.theme??theme}/></KnowledgeSourceContext.Provider></div>;
}
function CanvasLoader(props:KnowledgeCanvasProps) {
  const {source}=props;
  const [model,setModel]=useState<{snapshot:Snapshot;uml:UmlDocument;bpmn:BpmnDocument;er:ErDocument}|null>(null);
  const [error,setError]=useState('');
  useEffect(()=>{
    const controller=new AbortController();let generation=0;
    const load=()=>{const current=++generation;if(source.updateError?.()){setError(source.updateError()!);return;}Promise.all([source.snapshot(controller.signal),source.uml(controller.signal),source.bpmn(controller.signal),source.er(controller.signal)]).then(([snapshot,uml,bpmn,er])=>{
      if(snapshot.revision!==uml.sourceRevision||snapshot.revision!==bpmn.sourceRevision||snapshot.revision!==er.sourceRevision)throw new Error('Mixed source revisions');
      if(!controller.signal.aborted&&current===generation){setModel({snapshot,uml,bpmn,er});setError('');}
    }).catch(error=>{if(!controller.signal.aborted&&current===generation)setError(String(error));});};
    load();const unsubscribe=source.subscribe?.(load);return()=>{controller.abort();unsubscribe?.();};
  },[source]);
  if(!model) return <main className="boot-screen" role="status" aria-live="polite">{props.chrome!=='host'&&<><span className="brand-mark">⌘</span><h1>Spec Editor Viz</h1></>}{!error&&<span className="atlas-spinner" aria-hidden="true"/>}<p>{error||'Opening your knowledge graph…'}</p>{error&&<p>Reopen this view after restoring its data source.</p>}</main>;
  const violations=model.snapshot.diagnostics.filter(d=>d.code==='invalid_element'||d.code==='invalid_relationship');
  return <ReactFlowProvider>{error&&<div className="atlas-update-error" role="alert">Model update rejected: {error}</div>}{violations.length>0&&<details className="atlas-validation-errors" open role="alert"><summary>Some records need attention · {violations.length} validation errors</summary><ul>{violations.map((d,i)=><li key={i}><strong>{d.sourcePath}</strong>: {d.message}</li>)}</ul></details>}<Workspace {...model} options={props}/></ReactFlowProvider>;
}

function Workspace({snapshot,uml,bpmn,er,options}:{snapshot:Snapshot;uml:UmlDocument;bpmn:BpmnDocument;er:ErDocument;options:KnowledgeCanvasProps}) {
  const generic=uml.profileId==='generic-v1';
  const index=useMemo(()=>indexGraph(snapshot),[snapshot]);
  const navigationEpoch=useRef(0);
  const {navigation,dispatch:reduceNavigation}=useViewNavigation(options);
  const hostOptions=useRef(options);hostOptions.current=options;
  const launch=useRef({view:options.initialView,selectedId:options.selectedId,done:false});
  const [hostViewReady,setHostViewReady]=useState(false),hostReady=useRef(false);
  const [viewReport,setViewReport]=useState(''),unavailableRequest=useRef<string|null>(null);
  const hostRequested=useRef<string|null|undefined>(undefined);
  const applyingTeamCamera=useRef(false);
  const dispatch=useCallback((action:Action,notify=true)=>{if(action.type!=='camera')navigationEpoch.current++;reduceNavigation(action,notify&&hostReady.current);},[reduceNavigation]);
  const {controller:editor,pins}=useCanvasEditing(options.source,snapshot,()=>navigationEpoch.current,options.editingEnabled??true);
  const frame=navigation.current;
  const coverage=frame.preparedView?.coverage;
  const showingCoverage=frame.representation==='coverage'&&Boolean(coverage);
  const showingTraces=frame.representation==='traces'&&Boolean(frame.preparedView?.traces);
  const showingWork=['work','priority','gaps'].includes(frame.representation)&&Boolean(frame.preparedView?.work);
  const showingInvestigation=showingCoverage||showingTraces||showingWork;
  const references=useMemo(()=>selectionReferences(frame.selection,frame.preparedView),[frame.selection,frame.preparedView]);
  const frameRef=useRef(frame);frameRef.current=frame;
  const flow=useReactFlow<UmlCanvasNode,UmlCanvasEdge>();
  const [atlas,setAtlas]=useState<Atlas|null>(null);
  const [dragPositions,setDragPositions]=useState<Record<string,{x:number;y:number}>>({});
  useEffect(()=>setDragPositions({}),[atlas]);
  const atlasRef=useRef<Atlas|null>(null);atlasRef.current=atlas;
  const [layoutMs,setLayoutMs]=useState<number|null>(null);
  const [layoutError,setLayoutError]=useState('');
  const [camera,setCamera]=useState<Camera>({x:0,y:0,zoom:1});
  const [viewport,setViewport]=useState({width:900,height:650});
  // @implements REQ-181: docked inspector column; collapsed below 1200px; state kept for the session
  const [showInspector,setShowInspectorState]=useState(()=>{try{const kept=window.sessionStorage.getItem('atlas.inspector');if(kept)return kept==='open';}catch{/* storage unavailable */}return window.innerWidth>=1200;});
  const setShowInspector=useCallback((value:boolean|((previous:boolean)=>boolean))=>setShowInspectorState(previous=>{const next=typeof value==='function'?value(previous):value;try{window.sessionStorage.setItem('atlas.inspector',next?'open':'closed');}catch{/* storage unavailable */}return next;}),[]);
  const [showPrepared,setShowPrepared]=useState(false);
  const [discussionRequest,setDiscussionRequest]=useState<{elementId:string|null;token:number}>();
  const [discussionHighlight,setDiscussionHighlight]=useState<string|null>(null);
  const openDiscussion=useCallback((elementId:string|null)=>{setShowInspector(true);setDiscussionRequest({elementId,token:Date.now()});},[setShowInspector]);
  const [outside,setOutside]=useState<{label:string;destination:Destination}|null>(null);
  const [coverageAspect,setCoverageAspect]=useState(''),[coverageLoading,setCoverageLoading]=useState(false),[coverageError,setCoverageError]=useState('');
  const [hostReports,setHostReports]=useState<Record<string,HostCoverageReport>>({}),[hostCell,setHostCell]=useState<CoverageCellSelection|null>(null);
  const hostCoverage=frame.preparedView?hostReports[frame.preparedView.id]:undefined;
  const coverageRequest=useRef<AbortController|null>(null),coverageSequence=useRef(0);
  useEffect(()=>{coverageRequest.current?.abort();setCoverageLoading(false);return()=>coverageRequest.current?.abort();},[snapshot.revision]);
  const scoped=useMemo(()=>atlas?scopeIndex(atlas,frame):null,[atlas,frame.scope,frame.preparedView]);
  const lens=useMemo(()=>lensIndex(frame),[frame.preparedView,frame.lensId]);
  const requestContext=useMemo(()=>preparedContext(snapshot,frame),[snapshot,frame.scope,frame.lensId,frame.preparedView,frame.selection,frame.representation,frame.dataNotation]);
  const [connectionFocus,setConnectionFocus]=useState<ConnectionFocus>({groupId:null,token:0});
  const connectionElementId=frame.selection?.kind==='element'?frame.selection.id:frame.selection?.kind==='links'?frame.selection.anchorId:undefined;
  const connections=useMemo(()=>connectionElementId?connectionsFor(snapshot,index,uml,connectionElementId,er):null,[snapshot,index,uml,connectionElementId,er]);
  useEffect(()=>{setConnectionFocus(previous=>({groupId:null,token:previous.token+1}));},[connections?.elementId]);
  const [query,setQuery]=useState('');
  const inputIntent=useCallback((value:string)=>{navigationEpoch.current++;setQuery(value);},[]);
  const deferredQuery=useDeferredValue(query);
  const canvas=useRef<HTMLDivElement>(null);
  const [showStatus,setShowStatus]=useState(false);
  const [showTools,setShowTools]=useState(false);
  const statusPalette=useStatusPalette(canvas);
  const statuses=useMemo(()=>new Map(snapshot.elements.map(element=>[element.id,element.status])),[snapshot]);
  const legendCounts=useMemo(()=>statusCounts(scoped?.elements??statuses.keys(),statuses),[scoped,statuses]);
  const cameraRaf=useRef(0);
  const lastCameraUpdate=useRef(0);
  const pendingCamera=useRef(camera);
  const initialViewport=useRef({width:900,height:650});
  const levels=useRef({expanded:new Set<string>(),detailed:new Set<string>()});
  const cameraMotion=useRef({generation:0,active:false});
  const appliedCamera=useRef(-1);
  const [settledTransition,setSettledTransition]=useState(-1);
  useEffect(()=>{
    const observer=new ResizeObserver(([entry])=>setViewport({width:entry.contentRect.width,height:entry.contentRect.height}));
    if(canvas.current){observer.observe(canvas.current);const b=canvas.current.getBoundingClientRect();initialViewport.current={width:b.width,height:b.height};}
    return ()=>{observer.disconnect();cancelAnimationFrame(cameraRaf.current);};
  },[]);
  const atlasWorkerRef=useRef<Worker|null>(null);
  const layoutJobRef=useRef(0);
  const workerBusyRef=useRef(false);
  const pendingLayoutRef=useRef<AtlasRequest|null>(null);
  const workerFailedRef=useRef(false);
  const mountedRef=useRef(true);
  useEffect(()=>{mountedRef.current=true;return()=>{mountedRef.current=false;atlasWorkerRef.current?.terminate();atlasWorkerRef.current=null;workerBusyRef.current=false;pendingLayoutRef.current=null;};},[]);
  useEffect(()=>{
    const jobId=++layoutJobRef.current;
    const request:AtlasRequest={sourceRevision:snapshot.revision,generic,previous:atlasRef.current,jobId,aspects:snapshot.aspects,elements:uml.elements,relationships:uml.relationships,bpmn,er,pins,viewport:initialViewport.current};
    const fallback=()=>{
      workerFailedRef.current=true;
      atlasWorkerRef.current?.terminate();
      atlasWorkerRef.current=null;
      workerBusyRef.current=false;
      pendingLayoutRef.current=null;
      setLayoutError('Worker unavailable; layout uses the main-thread fallback.');
      void import('./atlas/model').then(({buildAtlas})=>{
        if(!mountedRef.current||(atlasRef.current!==null&&jobId!==layoutJobRef.current))return;
        const start=performance.now(),next=buildAtlas(request);
        if(mountedRef.current&&(atlasRef.current===null||jobId===layoutJobRef.current)){atlasRef.current=next;setAtlas(next);setLayoutMs(performance.now()-start);}
      }).catch(e=>{if(mountedRef.current)setLayoutError(String(e));});
    };
    if(workerFailedRef.current){fallback();return;}
    setLayoutError('');
    if(!atlasWorkerRef.current){
      try{
        const worker=moduleWorker(new URL(atlasWorkerUrl,import.meta.url));
        worker.onmessage=({data}:MessageEvent<AtlasResult>)=>{
          workerBusyRef.current=false;
          if(!mountedRef.current)return;
          if(atlasRef.current===null||data.jobId===layoutJobRef.current){atlasRef.current=data.atlas;setAtlas(data.atlas);setLayoutMs(data.durationMs);}
          const queued=pendingLayoutRef.current;
          if(queued){pendingLayoutRef.current=null;workerBusyRef.current=true;try{worker.postMessage({...queued,previous:atlasRef.current});}catch{fallback();}}
        };
        worker.onerror=fallback;
        atlasWorkerRef.current=worker;
      }catch{fallback();return;}
    }
    if(workerBusyRef.current){pendingLayoutRef.current=request;return;}
    workerBusyRef.current=true;
    try{atlasWorkerRef.current.postMessage(request);}catch{fallback();}
  },[snapshot,uml,bpmn,er,pins,generic]);
  const scheduleCamera=useCallback((next:Viewport)=>{
    pendingCamera.current=next;
    if(cameraRaf.current)return;
    const update=(now:number)=>{
      // React Flow animates the camera itself. Detail projection is capped at
      // 25 updates/sec and never starts a layout or moves an existing tile.
      if(now-lastCameraUpdate.current<40){cameraRaf.current=requestAnimationFrame(update);return;}
      cameraRaf.current=0;lastCameraUpdate.current=now;setCamera(pendingCamera.current);
    };
    cameraRaf.current=requestAnimationFrame(update);
  },[]);
  const stopCameraMotion=useCallback(()=>{
    if(!cameraMotion.current.active)return;
    cameraMotion.current={generation:cameraMotion.current.generation+1,active:false};
    const here=flow.getViewport();
    // A zero-duration viewport transform interrupts the prior React Flow/D3
    // transition at the current position. Selection must not finish an old fly-to.
    void flow.setViewport(here,{duration:0});scheduleCamera(here);
    dispatch({type:'camera',camera:here});
  },[flow,scheduleCamera]);
  useEffect(()=>{
    const surface=canvas.current;if(!surface)return;
    let modifierHeld=false;
    const keys=(event:KeyboardEvent)=>{modifierHeld=event.ctrlKey||event.metaKey;};
    const blur=()=>{modifierHeld=false;};
    const wheel=(event:WheelEvent)=>{
      // A physical modifier + mouse wheel gets a gradual, bounded scale.
      // Native trackpad pinch synthesizes ctrlKey without a keyboard press;
      // leave that gesture to React Flow's pinch handling.
      if(!modifierHeld || !(event.ctrlKey||event.metaKey) || (event.target instanceof Element && event.target.closest('.connection-dock,.coverage-layer,.er-toolbar')))return;
      event.preventDefault();event.stopPropagation();
      const bounds=surface.getBoundingClientRect();const before=flow.getViewport();
      const delta=event.deltaY*(event.deltaMode===1?40:event.deltaMode===2?bounds.height:1);
      const zoom=Math.min(maxZoom,Math.max(.05,before.zoom*Math.exp(-Math.max(-160,Math.min(160,delta))*.002)));
      const pointer={x:event.clientX-bounds.x,y:event.clientY-bounds.y};
      const next={x:pointer.x-(pointer.x-before.x)*zoom/before.zoom,y:pointer.y-(pointer.y-before.y)*zoom/before.zoom,zoom};
      void flow.setViewport(next,{duration:0});scheduleCamera(next);dispatch({type:'camera',camera:next});
    };
    document.addEventListener('keydown',keys);document.addEventListener('keyup',keys);window.addEventListener('blur',blur);
    surface.addEventListener('wheel',wheel,{capture:true,passive:false});
    return ()=>{document.removeEventListener('keydown',keys);document.removeEventListener('keyup',keys);window.removeEventListener('blur',blur);surface.removeEventListener('wheel',wheel,true);};
  },[flow,scheduleCamera]);
  const select=useCallback((selection:Selection)=>{stopCameraMotion();setOutside(null);if(selection)setShowInspector(true);dispatch({type:'select',selection});},[stopCameraMotion]);
  const closeSelection=useCallback(()=>{
    stopCameraMotion();dispatch({type:'select',selection:null});setShowInspector(false);
    requestAnimationFrame(()=>canvas.current?.focus({preventScroll:true}));
  },[stopCameraMotion]);
  useEffect(()=>{
    const escape=(event:KeyboardEvent)=>{
      if(event.key!=='Escape'||event.isComposing||showPrepared||canvas.current?.closest('.se-atlas')?.querySelector('dialog[open]')||(!canvas.current?.closest('.se-atlas')?.contains(event.target as globalThis.Node)&&!options.toolbarContainer?.contains(event.target as globalThis.Node)))return;
      event.preventDefault();
      if(outside){setOutside(null);return;}
      if(query){setQuery('');return;}
      closeSelection();
    };
    document.addEventListener('keydown',escape);
    return()=>document.removeEventListener('keydown',escape);
  },[query,closeSelection,outside,showPrepared,options.toolbarContainer]);
  const inspectConnections=useCallback((groupId:string|null)=>{setShowInspector(true);if(connections)select({kind:'element',id:connections.elementId});setConnectionFocus(previous=>({groupId,token:previous.token+1}));},[connections,select]);
  const inspectLinks=useCallback((ids:string[])=>{
    const selected=frameRef.current.selection;
    const anchorId=selected?.kind==='element'?selected.id:selected?.kind==='links'?selected.anchorId:undefined;
    setShowInspector(true);select({kind:'links',ids,anchorId});
  },[select]);
  const go=useCallback((next:Destination)=>{
    const id=next.selection?.kind==='element'||next.selection?.kind==='group'?next.selection.id:null;
    const tile=id?atlas?.elementTiles[id]??id:null;
    if(scoped&&id&&!scoped.elements.has(id)&&(!tile||!scoped.tiles.has(tile))){setOutside({label:index.byId.get(id)?.title??atlas?.tiles[id]?.name??id,destination:next});return;}
    // @implements REQ-181: drilling and going back keep the inspector's open or closed state
    stopCameraMotion();setOutside(null);dispatch({type:'go',frame:next,previousCamera:flow.getViewport()});
  },[flow,stopCameraMotion,scoped,atlas,index]);
  const back=useCallback(()=>{stopCameraMotion();setOutside(null);dispatch({type:'back'});},[stopCameraMotion]);
  const setScope=useCallback((kind:'project'|'prepared')=>{stopCameraMotion();setOutside(null);dispatch({type:'scope',kind,previousCamera:flow.getViewport()});},[flow,stopCameraMotion]);
  const setLens=useCallback((lensId:string|null)=>{stopCameraMotion();dispatch({type:'lens',lensId,previousCamera:flow.getViewport()});},[flow,stopCameraMotion]);
  const setRepresentation=useCallback((representation:Representation)=>{stopCameraMotion();dispatch({type:'representation',representation,previousCamera:flow.getViewport()});},[flow,stopCameraMotion]);
  const investigate=useCallback((representation:Representation,selection:Selection)=>{stopCameraMotion();setOutside(null);setShowInspector(true);dispatch({type:'investigate',representation,selection,previousCamera:flow.getViewport()});},[flow,stopCameraMotion]);
  const inspectPreparedLinks=useCallback((ids:string[])=>investigate(frameRef.current.representation,{kind:'links',ids}),[investigate]);
  const applyPrepared=useCallback((view:PreparedView,projectScope=false,representation?:Representation,initial=false)=>{
    stopCameraMotion();setOutside(null);setQuery('');
    const focus=view.initialFocus?index.byId.get(view.initialFocus):null;
    if(focus||view.traces||view.work)setShowInspector(true);
    dispatch({type:'prepare',view,projectScope,representation,initial,previousCamera:flow.getViewport(),frame:{location:focus?{aspect:focus.aspect,parent:index.parent.get(focus.id)??null}:frameRef.current.location,
      selection:focus?{kind:'element',id:focus.id}:view.work?.priorityOrder[0]?{kind:'workItem',id:view.work.priorityOrder[0]}:null,camera:focus&&!view.coverage&&!view.traces&&!view.work?null:flow.getViewport(),limit:60}});
  },[index,flow,stopCameraMotion]);
  const applyHostPrepared=useRef(applyPrepared);applyHostPrepared.current=applyPrepared;
  useEffect(()=>{
    if(launch.current.done)return;
    const controller=new AbortController(),epoch=navigationEpoch.current;
    const open=async()=>{
      let view:PreparedView|null=null,report='';
      const requested=launch.current.view;
      try{
        if(requested?.viewId){
          const catalog=await options.source.prepared(controller.signal);
          if(controller.signal.aborted)return;
          const matches=catalog.fixtures.filter(fixture=>(fixture.validation.view?.id??fixture.id)===requested.viewId);
          if(matches.length!==1)throw new Error(matches.length?'The prepared view ID is ambiguous.':'The prepared view was not supplied by the host.');
          const candidate=matches[0].validation;
          if(!candidate.view)throw new Error(candidate.diagnostics.map(diagnostic=>diagnostic.message).join('; ')||'The prepared view is invalid.');
          const validation=await options.source.validatePrepared(candidate.view,controller.signal);
          if(controller.signal.aborted)return;
          if(!validation.view)throw new Error(validation.diagnostics.map(diagnostic=>diagnostic.message).join('; ')||'The prepared view is invalid.');
          view=validation.view;
        }
      }catch(error){if(controller.signal.aborted)return;report=`Could not open view ${requested?.viewId}: ${String(error)} Using map.`;}
      if(controller.signal.aborted)return;
      launch.current.done=true;
      if(navigationEpoch.current!==epoch){
        setViewReport('The initial view was skipped because you navigated while it was loading.');
        hostReady.current=true;setHostViewReady(true);hostOptions.current.onViewChange?.(viewState(frameRef.current));return;
      }
      const desired=hostOptions.current.representation??requested?.representation??'map';
      const representation=supportsRepresentation(view,desired)?desired:'map';
      if(representation!==desired){
        unavailableRequest.current=JSON.stringify([view?.id??null,desired]);
        report+=(report?' ':'')+`Representation “${desired}” is unavailable for ${view?.title??'the project overview'}. Using map.`;
      }
      if(view)applyHostPrepared.current(view,false,representation,true);
      else dispatch({type:'hostRepresentation',representation},false);
      // The launch context owns the initial destination. Subsequent host tree changes
      // still navigate normally; an absent selection settling to null must not close this view.
      // @implements REQ-233
      if(requested?.viewId)hostRequested.current=launch.current.selectedId??null;
      setViewReport(report);hostReady.current=true;setHostViewReady(true);
      hostOptions.current.onViewChange?.({viewId:view?.id??null,representation});
    };
    void open();return()=>controller.abort();
  },[options.source,snapshot.revision,dispatch]);
  useEffect(()=>{
    if(!hostViewReady||options.representation===undefined)return;
    const requested=options.representation,supported=supportsRepresentation(frame.preparedView,requested);
    if(!supported){
      const key=JSON.stringify([frame.preparedView?.id??null,requested]);
      if(unavailableRequest.current!==key){
        unavailableRequest.current=key;
        setViewReport(`Representation “${requested}” is unavailable for ${frame.preparedView?.title??'the project overview'}. Using map.`);
        options.onViewChange?.({viewId:frame.preparedView?.id??null,representation:'map'});
      }
    }else unavailableRequest.current=null;
    dispatch({type:'hostRepresentation',representation:supported?requested:'map'},false);
  },[hostViewReady,options.representation,frame.preparedView,dispatch]);
  const loadHostCoverage=useCallback(async()=>{
    const load=options.features?.loadCoverage;if(!load)return;
    coverageRequest.current?.abort();const controller=new AbortController();coverageRequest.current=controller;
    const epoch=++navigationEpoch.current,id=`host-coverage-${++coverageSequence.current}`;
    setCoverageLoading(true);setCoverageError('');
    try{
      const report=adaptHostCoverage(await load(coverageAspect||undefined,controller.signal),snapshot,coverageAspect||undefined,id);
      const validation=await options.source.validatePrepared(report.view,controller.signal);
      if(!validation.view)throw new Error(validation.diagnostics.slice(0,3).map(diagnostic=>diagnostic.message).join('; ')+(validation.diagnostics.length>3?` (${validation.diagnostics.length} diagnostics total)`:'' ));
      if(controller.signal.aborted||navigationEpoch.current!==epoch)return;
      setHostReports(previous=>({...previous,[id]:report}));setHostCell(null);applyPrepared(validation.view,true);
    }catch(error){if(!controller.signal.aborted&&navigationEpoch.current===epoch)setCoverageError(String(error));}
    finally{if(coverageRequest.current===controller&&!controller.signal.aborted)setCoverageLoading(false);}
  },[options.features?.loadCoverage,options.source,coverageAspect,snapshot,applyPrepared]);
  const openAspect=useCallback((id:string)=>go({location:{aspect:id,parent:null},selection:{kind:'aspect',id},camera:null,limit:60}),[go]);
  const reveal=useCallback((id:string)=>{
    const e=index.byId.get(id);if(!e)return;setQuery('');setShowInspector(hostOptions.current.teamFollowLocked&&typeof hostOptions.current.teamInspectorOpen==='boolean'?hostOptions.current.teamInspectorOpen:true);
    go({location:{aspect:e.aspect,parent:index.parent.get(id)??null},selection:{kind:'element',id},camera:null,limit:60});
  },[go,index,setShowInspector]);
  const discussionReference=useCallback((id:string,choose:boolean)=>{
    if(choose){reveal(id);return;}
    const current=atlasRef.current,tile=current?.tiles[current.elementTiles[id]];
    if(!tile)return;
    stopCameraMotion();
    const target=getViewportForBounds(tile.bounds,Math.max(260,viewport.width-40),viewport.height,.05,maxZoom,.3);
    void flow.setViewport(target,{duration:280}).then(()=>scheduleCamera(target));
  },[flow,reveal,viewport,stopCameraMotion,scheduleCamera]);
  const overlayModel=useMemo(()=>({nodes:snapshot.elements.map(({id})=>({id})),edges:snapshot.relationships.map(({id,source,target})=>({id,source,target}))}),[snapshot]);
  const overlayProps=useMemo(()=>({model:overlayModel,selectedId:connectionElementId??null,onSelect:reveal}),[overlayModel,connectionElementId,reveal]);
  const overlays=useAtlasOverlays(options.features?.overlays??noOverlays,overlayProps);
  const openTile=useCallback((id:string)=>{
    const tile=atlas?.tiles[id];if(!tile)return;
    if(tile.parent===null)return openAspect(tile.aspect);
    if(tile.viewGroup)return go({location:{aspect:tile.aspect,parent:id},selection:{kind:'group',id},camera:null,limit:60});
    go({location:{aspect:tile.aspect,parent:id},selection:{kind:'element',id:tile.sourceId!},camera:null,limit:60});
  },[atlas,go,openAspect]);
  const openElement=useCallback((id:string)=>{const tile=atlas?.elementTiles[id];if(tile)openTile(tile);},[atlas,openTile]);
  const handledCreate=useRef<string|null>(null);
  useEffect(()=>{const id=editor?.createdId;if(!id||handledCreate.current===id)return;
    if(navigationEpoch.current!==editor.createdAtNavigation){handledCreate.current=id;return;}
    if(atlas?.sourceRevision===snapshot.revision&&atlas?.elementTiles[id]&&index.byId.has(id)){handledCreate.current=id;reveal(id);}
  },[editor?.createdId,editor?.createdAtNavigation,index,reveal,atlas,snapshot.revision]);
  useEffect(()=>{if(editor?.deletedId&&frameRef.current.selection?.kind==='element'&&frameRef.current.selection.id===editor.deletedId)closeSelection();},[editor?.deletedId,closeSelection]);
  useEffect(()=>{
    if(!hostViewReady||!atlas||hostRequested.current===options.selectedId)return;
    const id=options.selectedId;if(id===undefined)return;if(id===null||id===options.rootId){hostRequested.current=id;if(options.chrome!=='host'&&id===null){closeSelection();return;}const current=frameRef.current;if(current.location.aspect!==null||current.selection||current.preparedView){stopCameraMotion();dispatch({type:'goProject',frame:{...initialNavigation.current,camera:null},previousCamera:flow.getViewport()});}return;}
    if(!index.byId.has(id)&&!snapshot.aspects.some(a=>a.id===id))return;
    hostRequested.current=id;
    const current=frameRef.current.selection;
    if((current?.kind==='element'||current?.kind==='aspect')&&current.id===id)return;
    if(index.byId.has(id))reveal(id);else if(snapshot.aspects.some(a=>a.id===id))openAspect(id);
  },[hostViewReady,options.selectedId,options.rootId,options.chrome,atlas,index,reveal,openAspect,closeSelection,stopCameraMotion,flow,snapshot.aspects]);
  const reported=useRef<string|null>(null);
  useEffect(()=>{const selection=frame.selection,id=selection?.kind==='element'||selection?.kind==='aspect'?selection.id:null;if(id!==reported.current){const hadSelection=reported.current!==null;reported.current=id;if(id)options.onSelect?.(id);else if(hadSelection&&frame.location.aspect===null){if(options.rootId)options.onSelect?.(options.rootId);else if(options.chrome==='host')options.onSelect?.(null);}}},[frame.selection,frame.location.aspect,options.onSelect,options.rootId,options.chrome]);


  useEffect(()=>{
    if(!atlas||atlas.sourceRevision!==snapshot.revision||!navigation.target||appliedCamera.current===navigation.transition)return;
    // The requested destination is immutable while camera events update the
    // current frame. An old animation's onMoveEnd cannot replace this target.
    const target=navigation.target;
    let next=target.camera;
    if(!next){
      let id:string|undefined;
      if(target.selection?.kind==='element'){
        const occurrence=target.location.parent?atlas.tiles[target.location.parent]:null;
        id=occurrence?.sourceId===target.selection.id?occurrence.id:atlas.elementTiles[target.selection.id];
      }
      else if(target.selection?.kind==='group')id=target.selection.id;
      else if(target.location.aspect)id='@aspect:'+target.location.aspect;
      if(target.selection?.kind==='element'&&!id)return;
      if(id&&!atlas.tiles[id])return;
      const bounds=id?atlas.tiles[id]?.bounds:atlas.bounds;
      const padding=id?(atlas.tiles[id]?.notation==='bpmnProcess'?.14:id.startsWith('@aspect:')?.12:.3):.08;
      const width=canvas.current?.clientWidth??900;
      const dockWidth=canvas.current?.querySelector('.connection-dock')?.getBoundingClientRect().width??244;
      // Reserve the controls' left rail in overview fits, at every viewport size.
      const leftInset=id?0:Math.max(68,(canvas.current?.querySelector('.react-flow__controls')?.getBoundingClientRect().width??40)+28);
      const focusWidth=target.selection?.kind==='element'?Math.max(260,width-dockWidth-36):width-leftInset;
      const height=canvas.current?.clientHeight??650;
      // Keep a focused entity's draggable header below the ER notation controls.
      // Those controls stay usable without sitting on the element's hit target.
      const topInset=target.selection?.kind==='element'&&target.location.aspect==='data_entities'?Math.min(height*.25,Math.max(64,(canvas.current?.querySelector('.er-toolbar')?.getBoundingClientRect().height??46)+18)):id?0:48;
      next=getViewportForBounds(bounds??atlas.bounds,focusWidth,Math.max(100,height-topInset-(id?0:28)),.05,maxZoom,padding);
      next.y+=topInset;next.x+=leftInset;
      // @implements REQ-284: an opened tile always opens as a frame. A wide, shallow
      // use case fits with its sub-scenarios under the expand size, so zoom in
      // until its members pass the visibility thresholds (280 px tile, 56 px member).
      const opened=id&&id===target.location.parent?atlas.tiles[id]:null;
      if(bounds&&opened?.children.length){
        const zoom=Math.max(next.zoom,60/atlas.tiles[opened.children[0]].bounds.width,300/bounds.width);
        if(zoom>next.zoom)next={x:focusWidth/2-(bounds.x+bounds.width/2)*zoom,y:topInset+(height-topInset)/2-(bounds.y+bounds.height/2)*zoom,zoom};
      }
      // A folded field needs a readable compartment, rather than a fit of its
      // potentially tall owner. This is a one-time navigation destination;
      // subsequent zoom still folds fields normally.
      const owner=id?atlas.tiles[id]:null;
      if(bounds&&owner&&target.selection?.kind==='element'&&owner.sourceId!==target.selection.id){
        const fieldId=target.selection.id;
        const allowed=target.scope.kind==='prepared'?new Set(target.preparedView?.scope.elementIds):null;
        const fields=uml.elements.find(e=>e.id===owner.sourceId)?.properties.filter(p=>!allowed||allowed.has(p.sourceElementId))??[];
        const row=fields.findIndex(p=>p.sourceElementId===fieldId);
        if(row>=0){
          const zoom=Math.max(next.zoom,250/bounds.width);
          const rowY=bounds.y+Math.min(owner.unitHeight-20,100+row*23)*bounds.width/owner.unitWidth;
          next={x:focusWidth/2-(bounds.x+bounds.width/2)*zoom,y:(height+topInset)/2-rowY*zoom,zoom};
        }
      }
    }
    appliedCamera.current=navigation.transition;
    const generation=cameraMotion.current.generation+1;
    cameraMotion.current={generation,active:!target.camera};
    void flow.setViewport(next,{duration:target.camera?0:280}).then(()=>{
      if(cameraMotion.current.generation===generation){
        cameraMotion.current.active=false;
        // Publish the final semantic scene and readiness in the same commit.
        // Visibility alone can precede the end of a navigation animation.
        cancelAnimationFrame(cameraRaf.current);cameraRaf.current=0;
        const finalCamera=flow.getViewport();pendingCamera.current=finalCamera;setCamera(finalCamera);
        setSettledTransition(navigation.transition);
        if(!applyingTeamCamera.current&&!hostOptions.current.teamFollowLocked){
          hostOptions.current.onCameraChange?.(finalCamera);
        }
      }
    });
    scheduleCamera(next);
  },[atlas,uml,snapshot.revision,navigation.transition,flow,scheduleCamera]);

  // Apply teammate camera when Follow mode is locked.
  useEffect(()=>{
    const target=options.teamCamera;
    if(!options.teamFollowLocked||!target)return;
    const current=flow.getViewport();
    if(Math.abs(current.x-target.x)<=1&&Math.abs(current.y-target.y)<=1&&Math.abs(current.zoom-target.zoom)<=0.005)return;
    applyingTeamCamera.current=true;
    scheduleCamera(target);
    dispatch({type:'camera',camera:target});
    void flow.setViewport(target,{duration:180}).then(()=>{
      applyingTeamCamera.current=false;
      cancelAnimationFrame(cameraRaf.current);cameraRaf.current=0;
      const finalCamera=flow.getViewport();pendingCamera.current=finalCamera;setCamera(finalCamera);
    });
  },[options.teamFollowLocked,options.teamCamera?.x,options.teamCamera?.y,options.teamCamera?.zoom,flow,scheduleCamera,dispatch]);

  // Mirror the host/demonstrator's right Inspector open/closed state in Follow mode.
  useEffect(()=>{
    if(!options.teamFollowLocked){
      hostOptions.current.onInspectorOpenChange?.(showInspector);
    }
  },[showInspector,options.teamFollowLocked]);
  useEffect(()=>{
    if(options.teamFollowLocked&&typeof options.teamInspectorOpen==='boolean'){
      setShowInspector(options.teamInspectorOpen);
    }
  },[options.teamFollowLocked,options.teamInspectorOpen,setShowInspector]);

  const visible=useMemo(()=>{
    if(!atlas)return null;
    const selected=connectionElementId;
    const result=visibleAtlas(atlas,uml,camera,viewport,levels.current,selected,bpmn,scoped,er);
    levels.current={expanded:result.expanded,detailed:result.detailed};return result;
  },[atlas,uml,bpmn,camera,viewport,connectionElementId,scoped,er]);
  const scene=useMemo(()=>atlas&&visible?(generic?projectGenericAtlas.bind(null,snapshot):renderScene)(atlas,uml,visible,camera,frame.selection,openTile,id=>select({kind:'element',id}),inspectLinks,scoped,lens,references,er,frame.dataNotation,viewport):{nodes:[],edges:[]},[atlas,uml,visible,camera,frame.selection,openTile,select,inspectLinks,scoped,lens,references,er,frame.dataNotation,generic,snapshot,viewport]);
  const memberships=useMemo(()=>atlas?tileMembership(atlas,uml,scoped?.elements):new Map<string,Set<string>>(),[atlas,uml,scoped]);
  const decoratedNodes=useMemo(()=>scene.nodes.map(node=>{
    const data=node.data,members=new Set(data.expanded?(data.tile.sourceId?[data.tile.sourceId,...(data.element?.properties.map(property=>property.sourceElementId)??[])]:[]):memberships.get(node.id));
    if(!generic&&data.detail&&!data.expanded&&(data.erEntity||!['action','useCase'].includes(data.tile.kind)))for(const property of data.element?.properties??[])members.delete(property.sourceElementId);
    if(scoped)for(const id of members)if(!scoped.elements.has(id))members.delete(id);
    // @implements REQ-375: package and aspect tiles have no source id, so `null===null` must not highlight them all.
    const highlighted=discussionHighlight!==null&&(members.has(discussionHighlight)||data.tile.sourceId===discussionHighlight);
    return {...node,className:[node.className,highlighted?'discussion-highlight':''].filter(Boolean).join(' '),style:highlighted?{...node.style,'--atlas-camera-zoom':Math.max(.00001,camera.zoom)} as React.CSSProperties:node.style,data:{...data,overlay:aggregateOverlay(members,data.tile.sourceId,overlays.visuals,overlays.ringRanks),overlayVisuals:overlays.visuals,statusCounts:showStatus?statusCounts(members,statuses):undefined,statusPalette:showStatus?statusPalette:undefined,statuses}};
  }),[scene,memberships,overlays.visuals,overlays.ringRanks,generic,scoped,showStatus,statusPalette,statuses,discussionHighlight,camera.zoom]);
  const matches=useMemo(()=>{
    const value=deferredQuery.trim().toLowerCase();
    const rank=(id:string)=>id.toLowerCase()===value?0:id.toLowerCase().startsWith(value)?1:2;
    return value?snapshot.elements.filter(e=>(e.id+' '+e.title).toLowerCase().includes(value)).sort((a,b)=>rank(a.id)-rank(b.id)).slice(0,12):[];
  },[snapshot,deferredQuery]);
  const currentAspect=snapshot.aspects.find(a=>a.id===frame.location.aspect);
  const parent=frame.location.parent?(atlas?.tiles[frame.location.parent]?.name??index.byId.get(frame.location.parent)?.title):null;
  const selectedGroup=frame.selection?.kind==='group'?atlas?.tiles[frame.selection.id]:null;
  const selectedElement=connectionElementId?index.byId.get(connectionElementId):null;
  const visibleProcess=visible?.tiles.some(({tile,expanded})=>tile.notation==='bpmnProcess'&&expanded);
  const visibleData=!showingInvestigation&&(frame.location.aspect==='data_entities'||visible?.tiles.some(({tile})=>tile.notation==='erEntity'));
  const occurrence=frame.location.parent?atlas?.tiles[frame.location.parent]:null;
  const selectedTile=connections&&atlas?atlas.tiles[occurrence?.sourceId===connections.elementId?occurrence.id:atlas.elementTiles[connections.elementId]]:null;
  const unresolved=useMemo(()=>snapshot.relationships.filter(e=>e.unresolved).length,[snapshot]);
  const diagnosticCount=snapshot.diagnostics.length+uml.diagnostics.length+bpmn.diagnostics.length+er.diagnostics.length;
  const diagnostics=useMemo(()=>({revision:snapshot.revision,captureMs:snapshot.capture.durationMs,captureWorkers:snapshot.capture.parallelWorkers,
    layoutMs,elements:snapshot.elements.length,relationships:snapshot.relationships.length,visibleElements:visible?.visibleElementIds.size??0,
    eligibleElements:scoped?.elements.size??snapshot.elements.length,visibleLinkBundles:scene.edges.length,linkBundles:visible?.bundles??0,
    unresolvedTargets:unresolved,diagnostics:diagnosticCount,consistency:snapshot.capture.consistency,layoutError:layoutError||null}),[snapshot,layoutMs,visible?.visibleElementIds.size,visible?.bundles,scoped?.elements.size,scene.edges.length,unresolved,diagnosticCount,layoutError]);
  useEffect(()=>{options.onDiagnostics?.(diagnostics);},[options.onDiagnostics,diagnostics]);
  const onNodeClick=useCallback((_:unknown,node:Node)=>{
    const tile=atlas?.tiles[node.id];if(!tile)return;
    select(tile.parent===null?{kind:'aspect',id:tile.aspect}:tile.viewGroup?{kind:'group',id:tile.id}:{kind:'element',id:tile.sourceId!});
  },[atlas,select]);
  const onEdgeClick=useCallback((_:unknown,edge:Edge)=>inspectLinks(edge.data?.relationshipIds as string[]??[]),[inspectLinks]);

  const hostChrome=options.chrome==='host';
  const hostApi='host' in options.source?(options.source as {host:AtlasHostApi}).host:undefined;
  const diagnosticTotal=snapshot.diagnostics.length+uml.diagnostics.length+bpmn.diagnostics.length+er.diagnostics.length;
  const inspectorContent=<><OverlaySlots nodes={overlays.inspector} kind="inspector"/>{hostChrome&&<dl className="inspector-statistics" data-testid="inspector-statistics" data-spec-id="REQ-175"><dt>Capture</dt><dd>{snapshot.capture.durationMs.toFixed(0)} ms · {snapshot.capture.parallelWorkers} workers</dd><dt>Layout</dt><dd data-testid="layout-status">{layoutMs===null?'…':layoutMs.toFixed(1)+' ms'} · {unresolved} unresolved targets · {diagnosticTotal} diagnostics</dd><dt>Snapshot</dt><dd title={snapshot.capture.consistency}>{snapshot.revision.slice(0,8)}</dd></dl>}</>;
  const investigationControls=<InvestigationBar hostCoverage={hostCoverage} frame={frame} context={requestContext} setScope={setScope} setLens={setLens} setRepresentation={setRepresentation} reveal={reveal} inspectLinks={inspectLinks} close={()=>{stopCameraMotion();setOutside(null);dispatch({type:'closeView',previousCamera:flow.getViewport()});}}/>;
  const controls=<>
      <VoicePanel snapshot={snapshot} frame={frame} context={requestContext} disabled={showPrepared} input={query} onInput={inputIntent} searchResults={matches.length>0?<>{matches.map(e=><button type="button" key={e.id} onClick={()=>reveal(e.id)}><code>{e.id}</code><span>{e.title}{scoped&&!scoped.elements.has(e.id)&&<small> · Outside slice</small>}</span></button>)}</>:undefined} actions={{discuss:openDiscussion,back,close:closeSelection,scope:setScope,reveal,aspect:openAspect,representation:setRepresentation,lens:setLens,investigate,links:inspectPreparedLinks,prepare:applyPrepared}}/>
      {/* @implements REQ-175 @implements REQ-181: host chrome Back sits in shell row. @implements REQ-176: follows search panel. */}
      {hostChrome&&<button className="atlas-back" aria-label="Back" title="Back" disabled={!navigation.history.length} onClick={back}>←</button>}
      {/* COM-1532: icon-only on narrow host; accessible name and title stay. */}
      {options.features?.prepared!==false&&<button className="prepared-open" aria-label="Prepared views" title="Prepared views" onClick={()=>setShowPrepared(true)}><svg className="prepared-open-icon" aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><path d="m12 3 9 5-9 5-9-5 9-5Z"/><path d="m3 13 9 5 9-5"/></svg><span className="prepared-open-label">Prepared views</span></button>}<button className="inspector-toggle" onClick={()=>setShowInspector(value=>!value)} aria-label="Toggle inspector">☷</button>
    </>;
  return <EditingContext.Provider value={editor}><main className={'app '+(hostChrome?'host-chrome ':'')+(showInspector?'':'inspector-hidden')}>
    {overlays.runners}
    {hostChrome?(options.toolbarContainer&&createPortal(<div className="se-atlas se-atlas-toolbar" data-chrome="host" data-theme={options.theme}><div className="topbar" role="toolbar" aria-label="Diagram controls">{controls}</div></div>,options.toolbarContainer)):<header className="topbar"><div className="brand"><span className="brand-mark">⌘</span><strong>Spec Editor <span>Viz</span></strong></div><div className="project-label">{snapshot.projectName} <span className="read-only">{editor?'EDITABLE':'READ ONLY'}</span></div>{controls}</header>}
    {!hostChrome&&<nav className="sidebar" aria-label="Methodology aspects"><p className="sidebar-caption">KNOWLEDGE MAP</p>
      <button className={'nav-item '+(!showingInvestigation&&!frame.location.aspect?'active':'')} onClick={()=>go({...initialNavigation.current,camera:null})}><span>▧</span> Project overview</button>
      <p className="sidebar-caption">ASPECTS <span>{snapshot.aspects.length}</span></p>
      {snapshot.aspects.map((a,i)=><button key={a.id} className={'nav-item '+(!showingInvestigation&&frame.location.aspect===a.id?'active':'')} onClick={()=>openAspect(a.id)}>
        <span className="aspect-indicator" style={{background:[hostColor('#087f8c'),hostColor('#5867b4'),hostColor('#a45b3a'),hostColor('#8660a0'),hostColor('#3e7e60'),hostColor('#9a752d'),hostColor('#4c7390'),hostColor('#8a6170'),hostColor('#577869')][i%9]}}/><span>{a.title}</span><small>{scoped?`${scoped.counts.get('@aspect:'+a.id)??0} / `:''}{a.elementCount.toLocaleString()}</small></button>)}
      <div className="sidebar-bottom"><div className="source-badge">{'host' in options.source?'HOST MODEL':'LOCAL SOURCE'} <span>{editor?'editable model':'read-only snapshot'}</span></div><p>{snapshot.elements.length.toLocaleString()} elements<br/>{snapshot.relationships.length.toLocaleString()} relationship records</p><code>{snapshot.revision.slice(0,12)}</code></div>
    </nav>}
    <section className={'workspace '+(showingInvestigation?'showing-coverage':'')} aria-label="Knowledge canvas">
      {/* @implements REQ-175 @implements REQ-176: compact host row with breadcrumb, scope, and tools menu. */}
      {hostChrome?<>
      <div className="canvas-toolbar atlas-host-row" data-spec-id="REQ-176"><nav className="breadcrumbs" aria-label="Breadcrumb" data-spec-id="REQ-175"><button className="crumb-root" aria-current={!showingInvestigation&&!frame.location.aspect&&!frame.selection?'page':undefined} onClick={()=>{go({...initialNavigation.current,camera:null});options.onSelect?.(null);}}>{options.overviewTitle??'Project overview'}</button>{(showingInvestigation||currentAspect)&&<><span className="muted">/</span><span className="crumb">{showingInvestigation?(hostCoverage?'Host coverage':'Prepared view'):currentAspect!.title}</span></>}{(showingInvestigation?frame.preparedView?.title:parent)&&<><span className="muted">/</span><strong>{showingInvestigation?frame.preparedView?.title:parent}</strong></>}{options.viewQuestion&&<span className="atlas-view-question" data-testid="atlas-view-question" data-spec-id="CON-207" title={options.viewQuestion}>: {options.viewQuestion}</span>}</nav>
        <span className="scope-label" data-testid="scope" data-kind={frame.scope.kind} title={scoped?frame.preparedView?.scope.description:undefined}>Scope: {scoped?`${frame.preparedView!.scope.label} · ${scoped.elements.size} ${scoped.elements.size===1?'element':'elements'}`:'entire project'}</span>
        <div className="atlas-overlay-row atlas-host-tools"><CanvasEditTools snapshot={snapshot} selection={frame.selection} compact/><button className="atlas-icon" aria-pressed={showStatus} aria-label="Lifecycle status" title="Lifecycle status" onClick={()=>setShowStatus(value=>!value)}>◐</button>
          <div className="atlas-tools-menu"><button className="atlas-icon" aria-label="More canvas tools" title="More canvas tools" aria-expanded={showTools} onClick={()=>setShowTools(value=>!value)}>⋯</button><div className="atlas-tools-popover" role="group" hidden={!showTools}>{investigationControls}<OverlaySlots nodes={overlays.toolbar} kind="toolbar"/>{options.features?.loadCoverage&&<><label>Coverage scope <select aria-label="Coverage scope" value={coverageAspect} onChange={event=>{coverageRequest.current?.abort();setCoverageLoading(false);setCoverageAspect(event.target.value);}}><option value="">Whole project</option>{snapshot.aspects.map(aspect=><option key={aspect.id} value={aspect.id}>{aspect.title}</option>)}</select></label><button disabled={coverageLoading} onClick={()=>void loadHostCoverage()}>{coverageLoading?'Loading coverage…':'Load coverage'}</button></>}{!options.features?.loadCoverage&&'host' in options.source&&<button disabled title="The host has not provided loadCoverage">Load coverage · unavailable</button>}</div></div>{coverageError&&<span role="alert">{coverageError}</span>}</div></div>
      </>:<>
      <div className="canvas-toolbar"><div className="breadcrumbs"><button aria-label="Back" disabled={!navigation.history.length} onClick={back}>←</button><span>{showingInvestigation?(hostCoverage?'Host coverage':'Prepared view'):currentAspect?.title??'Project overview'}</span>{(showingInvestigation?frame.preparedView?.title:parent)&&<><span className="muted">/</span><strong>{showingInvestigation?frame.preparedView?.title:parent}</strong></>}</div>
        <span className="scope-label" data-testid="scope" data-kind={frame.scope.kind} title={scoped?frame.preparedView?.scope.description:undefined}>Scope: {scoped?`${frame.preparedView!.scope.label} · ${scoped.elements.size} ${scoped.elements.size===1?'element':'elements'}`:'entire project'}</span></div>
      <div className="canvas-header"><p className="eyebrow">{generic?'KNOWLEDGE MAP · GENERIC GRAPH':'KNOWLEDGE MAP · UML + ER + BPMN'}</p><h1>{selectedElement?.title??parent??currentAspect?.title??'Your knowledge, connected.'}</h1><p>Zoom to reveal detail. Select an element to follow its incoming and outgoing connections.</p></div>
      <CanvasEditTools snapshot={snapshot} selection={frame.selection}/>
      <div className="atlas-overlay-row"><button aria-pressed={showStatus} onClick={()=>setShowStatus(value=>!value)}>Lifecycle status</button><OverlaySlots nodes={overlays.toolbar} kind="toolbar"/>{showStatus&&<StatusLegend counts={legendCounts} palette={statusPalette}/>}{options.features?.loadCoverage&&<><label>Coverage scope <select aria-label="Coverage scope" value={coverageAspect} onChange={event=>{coverageRequest.current?.abort();setCoverageLoading(false);setCoverageAspect(event.target.value);}}><option value="">Whole project</option>{snapshot.aspects.map(aspect=><option key={aspect.id} value={aspect.id}>{aspect.title}</option>)}</select></label><button disabled={coverageLoading} onClick={()=>void loadHostCoverage()}>{coverageLoading?'Loading coverage…':'Load coverage'}</button></>}{!options.features?.loadCoverage&&'host' in options.source&&<button disabled title="The host has not provided loadCoverage">Load coverage · unavailable</button>}{coverageError&&<span role="alert">{coverageError}</span>}</div>
      </>}
      {!hostChrome&&investigationControls}
      <div className={'canvas-surface '+(showingInvestigation?'coverage-active':'')} data-testid="canvas" data-edit-state={editor?.pending?'saving':'ready'} data-layout-state={atlas?.sourceRevision===snapshot.revision?'ready':'loading'} data-camera-state={!navigation.target||settledTransition===navigation.transition?'ready':'moving'} tabIndex={-1} ref={canvas}>
        {!atlas&&!layoutError&&<div className="atlas-loading-overlay" role="status" aria-live="polite" data-testid="atlas-loading-overlay"><span className="atlas-spinner" aria-hidden="true"/><span>Building diagram layout…</span></div>}
      {viewReport&&<div className="atlas-view-report" role="status" data-testid="host-view-report"><span>{viewReport}</span><button aria-label="Dismiss view report" onClick={()=>setViewReport('')}>×</button></div>}
        {hostChrome&&showStatus&&<div className="atlas-status-legend-row"><StatusLegend counts={legendCounts} palette={statusPalette}/></div>}
        <div className="map-layer" inert={showingInvestigation} aria-hidden={showingInvestigation}>
        <ReactFlow<UmlCanvasNode,UmlCanvasEdge> className={connections?'has-selection-connections':''} nodes={decoratedNodes.map(node=>({...node,draggable:Boolean(editor&&!editor.pending&&node.data.tile.sourceId),...(dragPositions[node.id]?{position:dragPositions[node.id]}:{})}))} onNodesChange={changes=>{const moved=changes.flatMap(change=>change.type==='position'&&change.position?[[change.id,change.position]]:[]);if(moved.length)setDragPositions(previous=>({...previous,...Object.fromEntries(moved)}));}} edges={scene.edges} nodeTypes={nodeTypes} edgeTypes={edgeTypes}
          onNodeClick={onNodeClick} onNodeDoubleClick={(_,node)=>openTile(node.id)} onEdgeClick={onEdgeClick}
          onMoveStart={event=>{if(event)cameraMotion.current={generation:cameraMotion.current.generation+1,active:false};}}
          onMove={(_,next)=>scheduleCamera(next)} onMoveEnd={(_,next)=>{cancelAnimationFrame(cameraRaf.current);cameraRaf.current=0;pendingCamera.current=next;setCamera(next);if(!cameraMotion.current.active)setSettledTransition(navigation.transition);dispatch({type:'camera',camera:next});if(!applyingTeamCamera.current&&!hostOptions.current.teamFollowLocked){hostOptions.current.onCameraChange?.(next);}}}
          onNodeDragStop={(_,node)=>{const id=atlas?.tiles[node.id]?.sourceId;if(id&&editor)void editor.pin(id,node.position);}} nodesDraggable={Boolean(editor&&!editor.pending)} nodesConnectable={false} edgesReconnectable={false} elementsSelectable={false} elevateNodesOnSelect={false}
          panOnScroll panOnDrag zoomOnPinch zoomOnScroll={false} zoomOnDoubleClick={false} zoomActivationKeyCode={['Meta','Control']}
          minZoom={.05} maxZoom={maxZoom} onlyRenderVisibleElements preventScrolling>
          <Background color={hostColor('#b7c7d0','color')} gap={22/camera.zoom} size={1/camera.zoom}/><MiniMap style={{width:140,height:95}} nodeColor={node=>node.data.color as string} pannable zoomable ariaLabel="Project minimap"/><Controls showInteractive={false}/>
        </ReactFlow>
        <div className="notation-badge">{generic?'Knowledge graph':visibleData?(frame.dataNotation==='uml'?'UML 2.5.1':'ER'):visibleProcess?'BPMN 2.0.2':'UML 2.5.1'} <span>{generic?'generic profile':visibleData?'logical data model':visibleProcess?'tasks + sequence flows':'spec profile'}</span></div>
        {visibleData&&<ErToolbar document={er} notation={frame.dataNotation??'crowFoot'} routeFailures={atlas?.erRouteFailures} hiddenLabels={scene.edges.filter(e=>e.data?.er&&e.data.labelHidden).length} change={value=>{stopCameraMotion();dispatch({type:'dataNotation',value,previousCamera:flow.getViewport()});}}/>}
        {connections&&<ConnectionDock model={connections} snapshot={snapshot} camera={camera} viewport={viewport} bounds={selectedTile?.bounds??null}
          anchored={visible?.visibleElementIds.has(connections.elementId)??false} inspect={inspectConnections} reveal={reveal} focus={()=>reveal(connections.elementId)} close={closeSelection}/>}
        {layoutError&&<div className="canvas-notice" role="alert">{layoutError}</div>}
        </div>
        {coverage&&<div className="coverage-layer" hidden={!showingCoverage}><CoverageWorkspace key={frame.preparedView!.id+frame.preparedView!.sourceRevision} coverage={coverage} snapshot={snapshot} uml={uml} selection={frame.selection} select={select} hostCoverage={hostCoverage} hostCell={hostCell} onHostCell={setHostCell}/></div>}
        {frame.preparedView?.traces&&<div className="coverage-layer trace-layer" hidden={!showingTraces}><Suspense fallback={<p className="trace-notice">Opening trace workspace…</p>}><TraceWorkspace key={frame.preparedView.id} view={frame.preparedView} snapshot={snapshot} uml={uml} selection={frame.selection} select={select} active={showingTraces} loadVerifyResults={hostApi?.loadVerifyResults} loadDuplicationReport={hostApi?.loadDuplicationReport}/></Suspense></div>}
        {frame.preparedView?.work&&<div className="coverage-layer" hidden={!showingWork}><Suspense fallback={<p className="trace-notice">Opening work workspace…</p>}><WorkWorkspace key={frame.preparedView.id+frame.preparedView.sourceRevision} work={frame.preparedView.work} snapshot={snapshot} representation={frame.representation} selection={frame.selection} select={select}/></Suspense></div>}
        {outside&&<div className="outside-scope" role="status" data-testid="outside-scope"><strong>{outside.label}</strong><div>Outside the active slice. Open it with the whole project in scope.</div><button onClick={()=>{
          stopCameraMotion();dispatch({type:'goProject',frame:outside.destination,previousCamera:flow.getViewport()});setOutside(null);setShowInspector(true);
        }}>Open in whole project</button><button onClick={()=>setOutside(null)}>Keep slice</button></div>}
      </div>
      {!hostChrome&&<footer className="canvas-footer">{showingTraces||showingWork?<><span><span className="live-dot"/>Prepared investigation · trace and work identities retained</span><span>Shared selection · producer supplies conclusions and order</span></>:showingCoverage?<><span><span className="live-dot"/>{hostCoverage?'Host':'Prepared'} coverage · {coverage!.source.elementIds.length} eligible source elements{!hostCoverage&&` · ${coverage!.mappings.length} supplied mappings`}</span><span>Shared selection · folders are structural context</span></>:<><span><span className="live-dot"/><span data-testid="visible-count">{visible?.visibleElementIds.size??0}</span> visible elements · {(scoped?.elements.size??snapshot.elements.length).toLocaleString()} eligible · {scene.edges.length} of {visible?.bundles??0} link bundles</span><span>Pinch / Ctrl+wheel to reveal detail · Open to focus</span></>}</footer>}
    </section>
    {showInspector&&discussionRequest?<Inspector snapshot={snapshot} index={index} selection={frame.selection} reveal={reveal} openAspect={openAspect} openElement={openElement} currentGroup={frame.location.parent} hostChrome={hostChrome} emptyHint={options.emptyInspectorHint} uml={uml} bpmn={bpmn} er={er} group={selectedGroup??null} atlas={atlas} openTile={openTile} connections={connections} connectionFocus={connectionFocus} close={closeSelection} scoped={scoped} lens={lens} inspectLinks={inspectLinks} overlayContent={inspectorContent} discussionRequest={discussionRequest} discussionReference={discussionReference} discussionHighlight={setDiscussionHighlight} discussionContext={requestContext}/>:showInspector&&showingCoverage&&hostCoverage?<HostCoverageInspector report={hostCoverage} snapshot={snapshot} selection={frame.selection} cell={hostCell} reveal={reveal} close={closeSelection} overlayContent={inspectorContent}/>:showInspector&&(frame.selection?.kind==='trace'||frame.selection?.kind==='workItem')&&frame.preparedView?<Suspense fallback={<aside className="inspector">Opening investigation details…</aside>}><InvestigationInspector overlayContent={inspectorContent} view={frame.preparedView} selection={frame.selection} snapshot={snapshot} uml={uml} reveal={reveal} investigate={investigate} inspectLinks={inspectPreparedLinks} close={closeSelection}/></Suspense>:showInspector&&((showingCoverage&&frame.selection?.kind!=='links')||frame.selection?.kind==='coveragePair')&&coverage?<CoverageInspector overlayContent={inspectorContent} coverage={coverage} selection={frame.selection} snapshot={snapshot} uml={uml} select={select} reveal={reveal} inspectLinks={inspectLinks} close={closeSelection}/>:showInspector&&<Inspector snapshot={snapshot} index={index} selection={frame.selection} reveal={reveal} openAspect={openAspect} openElement={openElement} currentGroup={frame.location.parent}
      discussionRequest={discussionRequest} discussionReference={discussionReference} discussionHighlight={setDiscussionHighlight} discussionContext={requestContext} hostChrome={hostChrome} emptyHint={options.emptyInspectorHint} uml={uml} bpmn={bpmn} er={er} group={selectedGroup??null} atlas={atlas} openTile={openTile} connections={connections} connectionFocus={connectionFocus} close={closeSelection} scoped={scoped} lens={lens} inspectLinks={inspectLinks} overlayContent={inspectorContent}/>}
    {showPrepared&&<PreparedViewLoader context={requestContext} apply={applyPrepared} close={()=>setShowPrepared(false)}/>}
    {!hostChrome&&<div className="statusbar"><span>Source captured in {snapshot.capture.durationMs.toFixed(0)} ms · {snapshot.capture.parallelWorkers} workers</span>
      <span data-testid="layout-status">Layout {layoutMs===null?'…':layoutMs.toFixed(1)+' ms'} · {unresolved} unresolved targets · {snapshot.diagnostics.length+uml.diagnostics.length+bpmn.diagnostics.length+er.diagnostics.length} diagnostics</span>
      <span title={snapshot.capture.consistency}>Snapshot {snapshot.revision.slice(0,8)} · operation references not loaded</span></div>}
  </main></EditingContext.Provider>;
}
