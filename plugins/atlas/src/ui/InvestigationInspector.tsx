import {useEffect,useMemo,useState,type ReactNode} from 'react';
import type {PreparedEvidence,PreparedView,Representation,Selection,Snapshot,UmlDocument} from '../contracts';
import {indexTraces,indexWork} from '../graph/investigations';

export function InvestigationInspector({view,selection,snapshot,uml,reveal,investigate,inspectLinks,close,overlayContent}:{view:PreparedView;selection:Selection;snapshot:Snapshot;uml:UmlDocument;reveal:(id:string)=>void;investigate:(representation:Representation,selection:Selection)=>void;inspectLinks:(ids:string[])=>void;close:()=>void;overlayContent?:ReactNode}){
  const traces=useMemo(()=>view.traces?indexTraces(view.traces,snapshot):null,[view.traces,snapshot]);
  const work=useMemo(()=>view.work?indexWork(view.work):null,[view.work]);
  const canonical=useMemo(()=>new Map(snapshot.elements.map(e=>[e.id,e])),[snapshot]);
  const mapped=useMemo(()=>new Map(uml.elements.map(e=>[e.id,e])),[uml]);
  const item=selection?.kind==='workItem'?work?.byId.get(selection.id):null;
  return <aside className="inspector investigation-inspector" aria-label="Selection inspector"><div className="panel-heading"><span>SUPPLIED WORK</span><button className="panel-close" aria-label="Close element details" title="Close element details (Esc)" onClick={close}>×</button></div>
    {overlayContent}
    {item&&<><p className="eyebrow">{item.kind} · {item.evidenceState} evidence</p><code className="selected-id">{item.id}</code><h2>{item.title}</h2><p>{item.explanation}</p><div className="chips"><span>{view.work!.lanes.find(l=>l.id===item.laneId)?.title}</span><span>#{work!.ranks.get(item.id)} supplied priority</span></div><details><summary>Priority meaning</summary><p>{view.work!.priorityDefinition}</p></details>
      <PagedTargets ids={item.elementIds} render={id=><article className="work-element" key={id}><code>{id}</code><p>{canonical.get(id)?.title}</p><button onClick={()=>reveal(id)}>Open {id} in map ↗</button>{mapped.get(id)?.codeLocations.slice(0,5).map((location,i)=><p className="source-path" key={i}>{location.path} · {location.availability} at capture</p>)}</article>}/>
      <h3>Related traces</h3><PagedTargets ids={item.traceIds} render={id=><button key={id} onClick={()=>investigate('traces',{kind:'trace',pathId:id,hop:null})}>Follow {traces?.byId.get(id)?.title??id} ↗</button>}/>
      {item.blockedBy.length>0&&<><h3>Supplied blockers</h3><PagedTargets ids={item.blockedBy} render={id=><button key={id} onClick={()=>investigate('work',{kind:'workItem',id})}>Follow blocker: {work!.byId.get(id)?.title} ↗</button>}/></>}
      <Evidence references={item.evidence} reveal={reveal} inspectLinks={inspectLinks}/><p className="muted">Prepared work states and priorities do not change canonical lifecycle status.</p>
    </>}
    <div className="inspector-bottom"><span className="live-dot"/> Read-only source · supplied investigation</div>
  </aside>;
}
function PagedTargets({ids,render}:{ids:string[];render:(id:string)=>React.ReactNode}){
  const [page,setPage]=useState(0),size=20,safePage=Math.min(page,Math.max(0,Math.ceil(ids.length/size)-1));
  useEffect(()=>setPage(0),[ids]);
  return <>{ids.slice(safePage*size,(safePage+1)*size).map(render)}{ids.length>size&&<nav className="investigation-pagination"><button disabled={!safePage} onClick={()=>setPage(safePage-1)}>←</button><span>{safePage+1} / {Math.ceil(ids.length/size)}</span><button disabled={(safePage+1)*size>=ids.length} onClick={()=>setPage(safePage+1)}>→</button></nav>}</>;
}
function Evidence({references,reveal,inspectLinks}:{references:PreparedEvidence[];reveal:(id:string)=>void;inspectLinks:(ids:string[])=>void}){
  const [page,setPage]=useState(0),size=20,safePage=Math.min(page,Math.max(0,Math.ceil(references.length/size)-1));
  useEffect(()=>setPage(0),[references]);
  return <section aria-label="Investigation evidence"><h3>Evidence ({references.length})</h3>{references.slice(safePage*size,(safePage+1)*size).map((reference,i)=><button key={i} onClick={()=>reference.kind==='element'?reveal(reference.id):inspectLinks([reference.id])}>Evidence: {reference.kind==='element'?reference.id:'relationship record'} ↗</button>)}{references.length>size&&<nav className="investigation-pagination"><button disabled={!safePage} onClick={()=>setPage(safePage-1)}>←</button><span>{safePage+1} / {Math.ceil(references.length/size)}</span><button disabled={(safePage+1)*size>=references.length} onClick={()=>setPage(safePage+1)}>→</button></nav>}</section>;
}
