import {useEffect,useMemo,useState,type ReactNode} from 'react';
import type {PreparedCoverage,PreparedEvidence,Selection,Snapshot,UmlDocument} from '../contracts';
import {coverageSelection,indexCoverage} from '../graph/coverage';
import {AssessmentBadge} from './CoverageWorkspace';

export function CoverageInspector({coverage,selection,snapshot,uml,select,reveal,inspectLinks,close,overlayContent}:{coverage:PreparedCoverage;selection:Selection;snapshot:Snapshot;uml:UmlDocument;select:(s:Selection)=>void;reveal:(id:string)=>void;inspectLinks:(ids:string[])=>void;close:()=>void;overlayContent?:ReactNode}){
  const index=useMemo(()=>indexCoverage(coverage),[coverage]),chosen=coverageSelection(selection,index);
  const byId=useMemo(()=>new Map(snapshot.elements.map(e=>[e.id,e])),[snapshot]);
  const pair=selection?.kind==='coveragePair'?selection:null;
  const direct=selection?.kind==='element'?selection.id:null;
  const ids=pair?[pair.sourceId,pair.targetId]:direct?[direct]:[];
  const assessment=index.assessments.get(pair?.sourceId??direct??'');
  const [page,setPage]=useState(0),size=50,safePage=Math.min(page,Math.max(0,Math.ceil(chosen.mappings.length/size)-1));
  useEffect(()=>setPage(0),[selection,coverage]);
  const evidence=(references:PreparedEvidence[])=><EvidenceButtons references={references} reveal={reveal} inspectLinks={inspectLinks}/>;
  return <aside className="inspector coverage-inspector" aria-label="Selection inspector"><div className="panel-heading"><span>COVERAGE EVIDENCE</span><button className="panel-close" aria-label="Close element details" title="Close element details (Esc)" onClick={close}>×</button></div>
    {overlayContent}{!ids.length?<p>Select a requirement, code element, or matrix cell to inspect supplied coverage.</p>:<><p className="eyebrow">{pair?'SOURCE / TARGET PAIR':'CANONICAL ELEMENT'}</p><h2>{pair?pair.sourceId+' → '+pair.targetId:byId.get(direct!)?.title}</h2>
      {ids.map((id,i)=><section key={i} className="coverage-endpoint"><code className="selected-id">{id}</code><p>{byId.get(id)?.title}</p><button onClick={()=>select({kind:'element',id})}>Select {id}</button><button onClick={()=>reveal(id)}>Open {id} in map ↗</button>{uml.elements.find(e=>e.id===id)?.codeLocations.map((location,j)=><p key={j} className="coverage-path"><code>{location.path}{location.startLine?':'+location.startLine:''}{location.endLine?'–'+location.endLine:''}</code><small>{location.availability==='present'?'File present at capture':location.availability==='missing'?'File missing at capture':'File presence unverified'} · {location.inferred?'inferred':'declared'} location</small></p>)}</section>)}
      {assessment&&<section aria-label="Supplied coverage assessment"><h3>Source assessment</h3><AssessmentBadge assessment={assessment}/><p>{assessment.explanation}</p>{evidence(assessment.evidence)}</section>}
      <section aria-label="Supplied coverage mappings"><h3>{chosen.mappings.length} supplied mappings</h3>{!chosen.mappings.length&&<p>No supplied mapping{pair?' for this pair':''}. This does not establish a coverage gap.</p>}
        {chosen.mappings.slice(safePage*size,(safePage+1)*size).map(mapping=><article className="coverage-mapping" key={mapping.id} data-mapping-id={mapping.id}><strong>{mapping.label}</strong><small>{mapping.evidenceState} evidence · {mapping.id}</small><p>{mapping.sourceId} → {mapping.targetId}</p><p>{mapping.explanation}</p><button onClick={()=>select({kind:'coveragePair',sourceId:mapping.sourceId,targetId:mapping.targetId,mappingIds:index.pairs.get(mapping.sourceId)?.get(mapping.targetId)?.map(m=>m.id)??[]})}>Select this pair</button>{evidence(mapping.evidence)}</article>)}
        {chosen.mappings.length>size&&<nav className="coverage-pagination" aria-label="Supplied mapping pages"><button aria-label="Previous supplied mappings" disabled={!safePage} onClick={()=>setPage(safePage-1)}>←</button><span>{safePage+1} / {Math.ceil(chosen.mappings.length/size)}</span><button aria-label="Next supplied mappings" disabled={(safePage+1)*size>=chosen.mappings.length} onClick={()=>setPage(safePage+1)}>→</button></nav>}
      </section><p className="muted">Supplied mappings are analysis results. Their labels do not add relationships to the canonical knowledge graph.</p></>}
    <div className="inspector-bottom"><span className="live-dot"/> Read-only source · supplied coverage</div>
  </aside>;
}

function EvidenceButtons({references,reveal,inspectLinks}:{references:PreparedEvidence[];reveal:(id:string)=>void;inspectLinks:(ids:string[])=>void}){
  const [page,setPage]=useState(0),size=20,safePage=Math.min(page,Math.max(0,Math.ceil(references.length/size)-1));
  useEffect(()=>setPage(0),[references]);
  return <>{references.slice(safePage*size,(safePage+1)*size).map((reference,i)=><button key={i} onClick={()=>reference.kind==='element'?reveal(reference.id):inspectLinks([reference.id])}>Evidence: {reference.kind==='element'?reference.id:'relationship record'} ↗</button>)}{references.length>size&&<nav className="coverage-pagination" aria-label="Evidence reference pages"><button aria-label="Previous evidence references" disabled={!safePage} onClick={()=>setPage(safePage-1)}>←</button><span>{references.length} references · {safePage+1} / {Math.ceil(references.length/size)}</span><button aria-label="Next evidence references" disabled={(safePage+1)*size>=references.length} onClick={()=>setPage(safePage+1)}>→</button></nav>}</>;
}
