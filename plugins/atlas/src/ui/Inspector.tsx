// @implements COM-1892 check_optional_host_api: optional host APIs (discuss.subscribe) are called only after an existence check
// @implements COM-1804 show_code_locations: only present locations open; missing ones are pending model-sync items
import {useEditing} from '../editing/controller';
import {ElementEditor} from '../editing/Editor';
import { memo, useEffect, useMemo, useRef, useState,type ReactNode } from 'react';
import type { BpmnDocument,ErDocument,ErEntity, Snapshot, Selection, ElementDetail, Relationship, UmlDocument } from '../contracts';
import type { GraphIndex } from '../graph';
import {useKnowledgeSource} from '../sources/source-context';
import type { Atlas, AtlasTile } from '../atlas/model';
import type { ConnectionModel } from '../graph/connections';
import { ConnectionsBrowser, type ConnectionFocus } from './ConnectionsBrowser';
import { CodeTree } from './CodeTree';
import type { LensMark,ScopeIndex } from '../graph/scope';
import {recordPcm} from '../voice/providers';

type Stamp={ts?:string|null;agent?:string|null}|null|undefined;
/** @implements REQ-208 — when and by whom the element was created and last changed. */
function InspectorHistory({provenance}:{provenance:unknown}){
  const p=(provenance&&typeof provenance==='object'?provenance:{}) as {created?:Stamp;changed?:Stamp};
  const show=(s:Stamp)=>s?`${s.ts??'unknown time'} · ${s.agent??'unknown author'}`:'not recorded';
  return <dl className="inspector-history" data-testid="inspector-history" data-spec-id="REQ-208"><dt>Created</dt><dd>{show(p.created)}</dd><dt>Last changed</dt><dd>{show(p.changed)}</dd></dl>;
}

/** @implements REQ-181 — element block: a 16-18px title clamped to 3 lines with an expand control. */
function InspectorTitle({title}:{title:string}){
  const [open,setOpen]=useState(false),[clamped,setClamped]=useState(false),node=useRef<HTMLHeadingElement>(null);
  useEffect(()=>{const h=node.current;if(h&&!open)setClamped(h.scrollHeight>h.clientHeight+1);},[title,open]);
  return <div className="inspector-title-block" data-spec-id="REQ-181"><h2 ref={node} className={'inspector-title'+(open?' expanded':'')}>{title}</h2>{(clamped||open)&&<button className="inspector-title-toggle" aria-expanded={open} onClick={()=>setOpen(v=>!v)}>{open?'Less':'More'}</button>}</div>;
}

/** @implements REQ-210 */
export const Inspector = memo(function Inspector({ snapshot, index, selection, reveal, openAspect, openElement, currentGroup, uml, bpmn, er,group, atlas, openTile, connections, connectionFocus, close,scoped,lens,inspectLinks,overlayContent,hostChrome,emptyHint,discussionRequest,discussionReference,discussionHighlight,discussionContext }: {
  snapshot: Snapshot; index: GraphIndex; selection: Selection; reveal: (id: string) => void; openAspect: (id: string) => void;
  openElement: (id: string) => void; currentGroup: string | null;
  uml: UmlDocument; bpmn:BpmnDocument;er:ErDocument; group:AtlasTile|null; atlas:Atlas|null;openTile:(id:string)=>void;close:()=>void;
  connections:ConnectionModel|null;connectionFocus:ConnectionFocus;
  scoped:ScopeIndex|null;lens:Map<string,LensMark>;inspectLinks:(ids:string[])=>void;
  overlayContent?:ReactNode;
  hostChrome?:boolean;emptyHint?:string;
  discussionRequest?:{elementId:string|null;token:number};
  discussionReference?:(id:string,select:boolean)=>void;discussionHighlight?:(id:string|null)=>void;discussionContext?:unknown;
}) {
  const source=useKnowledgeSource(),editing=useEditing();
  const discussionVoice=useMemo(()=>source.speech?{status:(signal:AbortSignal)=>source.speech!.status(signal),record:recordPcm,transcribe:async(audio:Blob,signal:AbortSignal)=>(await source.speech!.transcribe(audio,'en',signal)).transcript}:undefined,[source.speech]);
  const [loadedDetail, setDetail] = useState<{id:string;revision:string;value:ElementDetail} | null>(null);
  const [error, setError] = useState('');
  const [tab,setTab]=useState('connections');
  const panel=useRef<HTMLElement>(null);
  const elementId = selection?.kind === 'element' ? selection.id : null;
  const detail = loadedDetail?.id===elementId&&loadedDetail.revision===snapshot.revision?loadedDetail.value:null;
  const [discussionId,setDiscussionId]=useState<string|null>(elementId),[pinned,setPinned]=useState(false);
  const [turns,setTurns]=useState(0),[unread,setUnread]=useState(false);
  const tabRef=useRef(tab);tabRef.current=tab;
  useEffect(()=>{if(!pinned)setDiscussionId(elementId);setTab(previous=>previous==='discuss'?'discuss':'connections');},[elementId,pinned]);
  useEffect(()=>{if(discussionRequest){setDiscussionId(discussionRequest.elementId);setPinned(false);setTab('discuss');setUnread(false);}},[discussionRequest]);
  useEffect(()=>{
    let initialized=false,last:string|null=null;setTurns(0);setUnread(false);
    return source.discuss?.subscribe?.(discussionId,state=>{
      setTurns(state.turns);if(!state.ready)return;
      if(initialized&&state.completed&&state.completed!==last&&tabRef.current!=='discuss')setUnread(true);
      initialized=true;last=state.completed;
    });
  },[source.discuss,discussionId]);
  useEffect(()=>{if(tab==='discuss')setUnread(false);},[tab]);
  useEffect(()=>{if(connectionFocus.groupId)setTab('connections');},[connectionFocus.token]);
  const discussed=discussionId?index.byId.get(discussionId):null;


  useEffect(()=>{if(panel.current)panel.current.scrollTop=0;},[selection,connectionFocus.token]);
  useEffect(() => {
    setDetail(null); setError('');
    if (!elementId) return;
    const controller = new AbortController();
    source.element(elementId, controller.signal).then(value => { if (!controller.signal.aborted) setDetail({id:elementId,revision:snapshot.revision,value}); }).catch(error => { if (!controller.signal.aborted) setError(String(error)); });
    return () => controller.abort();
  }, [elementId,source,snapshot.revision]);
  const el = elementId ? index.byId.get(elementId) : null;
  const mapped=el?uml.elements.find(e=>e.id===el.id):null;
  const mappedTile=el&&atlas?atlas.tiles[atlas.elementTiles[el.id]]:null;
  const process=el?bpmn.processes.find(p=>p.id===el.id&&p.tasks.length):null;
  const entity=el?er.entities.find(e=>e.id===el.id):null;
  const field=el?er.entities.flatMap(e=>e.fields).find(f=>f.id===el.id):null;
  const annotation=el?lens.get(el.id):null;
  const childCount=el?Math.max(index.children.get(el.id)?.size??0,mapped?.properties.length??0,mappedTile?.children.length??0):0;
  const scopedDescendants=scoped&&mappedTile&&el?Math.max(0,(scoped.counts.get(mappedTile.id)??0)-(scoped.elements.has(el.id)?1:0)):0;
  const aspect = selection?.kind === 'aspect' ? snapshot.aspects.find(a => a.id === selection.id) : null;
  let links: Relationship[] = [];
  if (el) links = [...(index.outgoing.get(el.id) ?? []), ...(index.incoming.get(el.id) ?? []).filter(e => e.source !== el.id)];
  if (selection?.kind === 'links') { const ids = new Set(selection.ids); links = snapshot.relationships.filter(e => ids.has(e.id)); }
  const stereotypeMismatch=!!(el&&mapped?.stereotype&&mapped.stereotype!==el.elementType);
  const tabs=(el||source.discuss)&&<div className="inspector-tabs" role="tablist" aria-label="Element details"><button role="tab" aria-selected={tab==='connections'} onClick={()=>setTab('connections')}>Connections ({connections?.rows.length??0})</button><button role="tab" aria-selected={tab==='content'} onClick={()=>setTab('content')}>Content</button>{source.discuss&&<button role="tab" aria-selected={tab==='discuss'} onClick={()=>setTab('discuss')}>Discuss {turns>0&&<span data-testid="discuss-turn-count">({turns})</span>}{unread&&<span data-testid="discuss-new" aria-label="New answer"> ●</span>}</button>}</div>;
  return <aside className="inspector" aria-label="Selection inspector" ref={panel} data-spec-id="REQ-209">
    <div className="panel-heading">{tabs}<button className="panel-close" aria-label="Close element details" title="Close element details (Esc)" onClick={close}>×</button></div>
    {overlayContent}
    {source.discuss&&tab==='discuss'&&<div data-testid="atlas-discuss" className="atlas-discussion" data-spec-id="CON-136">{source.discuss.render(discussionId,{
      title:discussed?.title,status:discussed?.status,elementType:discussed?.elementType,pinned,onPin:()=>setPinned(value=>!value),
      onReference:discussionReference,onHighlight:discussionHighlight,context:discussionContext,
      voice:discussionVoice,
    })}</div>}
    <div hidden={tab==='discuss'}>
    {elementId&&!el&&<section><code>{elementId}</code><h2>Element is absent in this revision</h2><p>Selection and camera are retained. Choose another element or use Back.</p></section>}
    {!selection && <div className="inspector-welcome">{hostChrome?<p>{emptyHint??'Select an aspect or element to inspect its connections.'}</p>:<><div className="welcome-symbol">⌘</div><h2>Follow the knowledge.</h2><p>Select an aspect or element to inspect its meaning and connections.</p><p>Open a group to explore. Your project scope stays intact.</p></>}</div>}
    {aspect && <><p className="eyebrow">METHODOLOGY ASPECT</p><h2>{aspect.title}</h2><p className="muted">{aspect.elementCount.toLocaleString()} elements · {aspect.elementTypes.length} declared types</p>
      <button className="primary" onClick={() => openAspect(aspect.id)}>Explore {aspect.title} ↗</button>
      <h3>Vocabulary</h3><div className="chips">{aspect.elementTypes.map(type => <span key={type}>{type}</span>)}</div>
      <h3>Representation</h3><p>{uml.profileId==='generic-v1'?'Generic knowledge region':aspect.id==='data_entities'?'ER logical data model · Crow’s Foot / UML 2.5.1':'UML package · '+uml.standard}</p><p className="muted">Zoom into the package to reveal its members. Custom types use the declared spec profile.</p>
      {aspect.id==='data_entities'&&<p className="muted">{er.entities.length} entities · {er.relationships.length} data relationship records. Unspecified field types and domain cardinalities are disclosed in the notation legend.</p>}
      {aspect.id==='implementation'&&atlas&&<><p className="muted">Files group declared code locations. Records without paths remain in labeled groups; this is the modeled code, not a complete repository scan.</p><CodeTree atlas={atlas} root="@aspect:implementation" open={openTile} scoped={scoped}/></>}
    </>}
    {group&&<><p className="eyebrow">{group.groupKind==='file'?'CODE FILE':group.groupKind==='directory'?'CODE DIRECTORY':uml.profileId==='generic-v1'?'PRESENTATION GROUP':'UML VIEW PACKAGE'}</p><h2>{group.name}</h2>{group.filePath&&<code className="source-path">{group.filePath}</code>}
      {group.groupKind==='file'&&<p className={group.codeAvailability==='missing'?'code-missing':'muted'} data-testid="file-availability">{group.codeAvailability==='present'?'File present in checkout at capture':group.codeAvailability==='missing'?'File not found in checkout at capture':'File presence not verified'}</p>}
      <p>{group.count} element references</p><p className="muted">A presentation grouping. Membership does not assert domain ownership.</p><button className="primary" onClick={()=>openTile(group.id)}>Explore {group.groupKind==='file'?'file':'package'} ↗</button>
      {group.aspect==='implementation'&&atlas&&<CodeTree atlas={atlas} root={group.id} open={openTile} scoped={scoped}/>}
    </>}
    {el && <><p className="inspector-meta muted" data-testid="inspector-meta"><code className="selected-id">{el.id}</code> · {el.elementType}</p><InspectorTitle key={el.id} title={el.title}/>
      <ElementEditor snapshot={snapshot} element={el} detail={detail}/>
      {detail&&<InspectorHistory provenance={detail.provenance}/>}
      <p className="inspector-status" data-testid="inspector-status">{el.status}</p>{el.tags.length>0&&<div className="chips">{el.tags.slice(0, 4).map(tag => <span key={tag}>{tag}</span>)}</div>}
      {scoped&&!scoped.elements.has(el.id)&&<p className="muted">Structural context · outside eligible slice membership.</p>}
      {annotation&&<section className="prepared-annotation" aria-label="Prepared annotation" style={{'--lens-color':annotation.state.color} as React.CSSProperties}><h3>{annotation.state.label}</h3><p>{annotation.annotation.explanation}</p>{annotation.annotation.evidence.map((reference,i)=><button key={i} onClick={()=>reference.kind==='element'?reveal(reference.id):inspectLinks([reference.id])}>Evidence: {reference.kind==='element'?reference.id:'relationship record'} ↗</button>)}</section>}
      {mapped&&(tab==='content'?stereotypeMismatch:!stereotypeMismatch)&&<p className="mapping-description muted" data-spec-id="REQ-291">{uml.profileId==='generic-v1'?`Knowledge element · ${el.elementType}`:entity?'ER entity · UML class':field?`ER attribute · UML property · member of ${mapped.parent}`:mappedTile?.notation==='bpmnTask'?'BPMN generic task':mappedTile?.notation==='bpmnProcess'?'BPMN process detail':`UML ${mapped.kind}${mapped.stereotype?` · «${mapped.stereotype}»`:''}${mapped.kind==='property'&&mapped.parent?` · member of ${mapped.parent}`:''}`}</p>}
      {(entity||field)&&<section className="er-inspector-summary" aria-label="Data model semantics">{entity?<ErEntitySummary entity={entity} er={er} index={index} reveal={reveal}/>:field&&<><p>Type: <strong>{field.dataType??'not declared'}</strong> · required: {field.required===null?'not declared':String(field.required)} · unique: {field.unique===null?'not declared':String(field.unique)}</p><p>Primary key: {field.primaryKey===null?'not declared':String(field.primaryKey)} · foreign key: {field.foreignKey===null?'not declared':String(field.foreignKey)}</p></>}</section>}
      {process&&<section className="process-summary" aria-label="BPMN process summary"><h3>BPMN process</h3><p>{process.tasks.length} tasks · {process.flows.length} sequence-flow records</p><button className="primary" onClick={()=>openElement(process.id)}>Focus BPMN process ↗</button>{process.diagnostics.map((d,i)=><p key={i} className="muted">{d.message}</p>)}</section>}
      {mapped&&mapped.codeLocations.length>0&&<section className="code-locations" aria-label="Declared code locations" data-spec-id="COM-1804"><h3>Code locations</h3>{mapped.codeLocations.filter(l=>l.availability==='present').map((location,i)=><button key={i} className={'code-location '+(location.inferred?'inferred':'')} onClick={()=>openTile('@file:implementation:'+location.path)} aria-label={`Show file ${location.path}`}>
        <code>{location.path}{location.startLine?':'+location.startLine:''}{location.endLine?'–'+location.endLine:''} ↗</code><span title={location.origin}>{location.inferred?'Inferred in source':'Declared in source'} · file present at capture</span>
      </button>)}{mapped.codeLocations.filter(l=>l.availability==='missing').map((location,i)=><p key={'pending'+i} className="code-location-pending muted"><code>{location.path}</code> · pending model sync</p>)}</section>}
      {!process&&(scoped?scopedDescendants:childCount)>0&&currentGroup!==el.id?<button className="primary" onClick={()=>openElement(el.id)}>Explore {scoped?`${scopedDescendants} scoped descendants`:`${childCount} child elements`} ↗</button>:null}
      {tab==='connections'&&connections&&<ConnectionsBrowser model={connections} focus={connectionFocus} reveal={reveal} eligibleIds={scoped?.elements}/>}
      {tab==='content'&&<><details><summary>Specification record</summary><code className="source-path">{el.sourcePath}</code></details>
      {error && <p role="alert">{error}</p>}
      {!detail && !error && <p className="muted">Loading content…</p>}
      {detail && <>
        <details><summary>Attributes</summary><pre>{JSON.stringify(detail.attributes, null, 2)}</pre></details>
        <details open data-spec-id="REQ-210"><summary>Markdown content</summary><pre className="markdown-content">{detail.content}</pre></details>
      </>}</>}
    </>}
    {selection?.kind === 'links' && <><p className="eyebrow">RELATIONSHIP BUNDLE</p><h2>{links.length} source records</h2><p className="muted">Each record retains its type, role, direction, and metadata.</p></>}
    {selection?.kind==='links'&&er.relationships.some(r=>selection.ids.includes(r.sourceRecordId))&&<section className="er-inspector-summary" aria-label="ER relationship semantics">{er.relationships.filter(r=>selection.ids.includes(r.sourceRecordId)).slice(0,20).map(r=><div key={r.sourceRecordId}><strong>{r.kind} · {r.relationshipType}</strong><p>{r.sourceEndpointId} → {r.targetEndpointId}</p><p>Domain multiplicity: source {r.sourceMultiplicity??'not declared'}; target {r.targetMultiplicity??'not declared'}</p><p>End roles: {r.sourceRole??'not declared'} / {r.targetRole??'not declared'}</p><p>Knowledge-link cardinality: {r.methodologyCardinality??'not declared'} (separate from domain multiplicity)</p></div>)}</section>}
    {!el&&links.length>0&&<BundleConnections key={links[0].id} links={links} index={index} reveal={reveal}/>}
    <div className="inspector-bottom"><span className="live-dot" /> {editing?'Editable model':'Read-only source'}</div>
    </div>
  </aside>;
});

function ErEntitySummary({entity,er,index,reveal}:{entity:ErEntity;er:ErDocument;index:GraphIndex;reveal:(id:string)=>void}){
  const dataRecords=er.relationships.filter(r=>r.source===entity.id||r.target===entity.id).length;
  const crossAspect=(id:string)=>[...new Map([...(index.outgoing.get(id)??[]),...(index.incoming.get(id)??[])].map(r=>[r.id,r])).values()].filter(r=>{
    const other=index.byId.get(r.source===id?r.target:r.source);return other&&other.aspect!=='data_entities';
  }).length;
  const fieldTraces=entity.fields.map(f=>({field:f,count:crossAspect(f.id)})).filter(f=>f.count>0);
  return <><p>{entity.fields.length} declared fields{entity.tableName?` · table ${entity.tableName}`:''}. {entity.fields.filter(f=>!f.dataType).length} field types not specified.</p>
    {dataRecords?<p>{dataRecords} data relationship records. Internal associations remain visible with selection.</p>:<p data-testid="er-isolation-explanation"><strong>No data associations declared.</strong> This capture contains no entity-to-entity or field-to-entity data associations for {entity.id}. Field membership stays in the attribute compartment.</p>}
    <p>{crossAspect(entity.id)} cross-aspect knowledge-link records on this entity. Follow them in Connections below; they are separate from ER associations.</p>
    {fieldTraces.length>0&&<details><summary>Cross-aspect traces on fields ({fieldTraces.reduce((n,f)=>n+f.count,0)} records)</summary>{fieldTraces.map(({field,count})=><button key={field.id} onClick={()=>reveal(field.id)}>{field.id} · {field.name} · {count} ↗</button>)}</details>}
    <p className="muted">The diagram uses declared data references. Code and prose can suggest missing associations for review; they do not establish one automatically.</p>
  </>;
}

function BundleConnections({links,index,reveal}:{links:Relationship[];index:GraphIndex;reveal:(id:string)=>void}){
  const [page,setPage]=useState(0);const size=50;
  return <section aria-label="Bundle source records"><h3>Connections <span className="muted">{links.length} records</span></h3>
    {links.slice(page*size,(page+1)*size).map(edge=><article key={edge.id} className="connection-record"><div className="connection-record-type">{edge.relationshipType}<small>{edge.role}</small></div>
      <p>{edge.source} → {edge.target}</p>{[edge.source,edge.target].map((id,i)=><button key={i} className="connection-target" disabled={!index.byId.has(id)} onClick={()=>reveal(id)} aria-label={`Follow ${id}`}><code>{id}</code><span>{index.byId.get(id)?.title??'Unresolved element'}</span>↗</button>)}
      <details><summary>Record details</summary><pre>{JSON.stringify(edge.metadata,null,2)}</pre><code className="source-path">{edge.sourceRef}</code></details>
    </article>)}
    {links.length>size&&<div className="connection-pagination"><button disabled={!page} onClick={()=>setPage(value=>value-1)}>← Previous</button><span>{page+1} / {Math.ceil(links.length/size)}</span><button disabled={(page+1)*size>=links.length} onClick={()=>setPage(value=>value+1)}>Next →</button></div>}
  </section>;
}

