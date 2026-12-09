import {useEffect,useLayoutEffect,useMemo,useRef,useState} from 'react';
import type {PreparedView,Selection,Snapshot,UmlDocument} from '../contracts';
import {allowedRelationships,createTypes} from '../editing/methodology';
import {useEditing} from '../editing/controller';
import {LEVELS,LEVEL_TITLES,buildTraceModel,levelOf,reaches,scopeIds,type Level,type Slot,type TraceItem,type VerifyResult} from '../graph/traceLevels';

export type VerifyResults=Record<string,Record<string,VerifyResult>>;
type Mode='columns'|'matrix';

/**
 * Traces: level columns Source, Requirement, Component, Code, Test with a trace score,
 * a gap filter, a requirement × code/test matrix and gap actions.
 *
 * @implements WID-130
 * @implements WID-131
 * @implements WID-132
 * @implements WID-133
 * @implements WID-134
 */
export function TraceWorkspace({view,snapshot,uml,selection,select,loadVerifyResults,active=true}:{view:PreparedView;snapshot:Snapshot;uml:UmlDocument;selection:Selection;select:(selection:Selection)=>void;loadVerifyResults?:(signal?:AbortSignal)=>Promise<VerifyResults>;active?:boolean}){
  const editor=useEditing(),editorRef=useRef(editor),snapshotRef=useRef(snapshot);editorRef.current=editor;snapshotRef.current=snapshot;
  const [mode,setMode]=useState<Mode>('columns'),[onlyGaps,setOnlyGaps]=useState(false),[picking,setPicking]=useState<string|null>(null),[note,setNote]=useState('');
  const [verify,setVerify]=useState<VerifyResults>({});
  const label=view.scope.label;
  const anchors=view.traces?.anchorIds;
  const ids=useMemo(()=>scopeIds(snapshot,label,anchors),[snapshot,label,anchors]);
  const model=useMemo(()=>buildTraceModel(snapshot,ids,uml.elements),[snapshot,ids,uml]);
  useEffect(()=>{
    if(!loadVerifyResults)return;const controller=new AbortController();
    loadVerifyResults(controller.signal).then(setVerify).catch(()=>{if(!controller.signal.aborted)setVerify({});});
    return()=>controller.abort();
  },[loadVerifyResults,snapshot.revision]);
  const selectedId=selection?.kind==='element'?selection.id:null;
  const selectedRef=useRef(selectedId),selectRef=useRef(select);selectedRef.current=selectedId;selectRef.current=select;
  // A new tree scope selects its first remaining element in the shared inspector.
  // Keep an explicit card selection while it still belongs to that scope.
  useEffect(()=>{
    if(!active||(selectedRef.current&&ids.has(selectedRef.current)))return;
    const first=ids.values().next().value;
    if(first)selectRef.current({kind:'element',id:first});
  },[ids,active]);
  const columnsRef=useRef<HTMLDivElement>(null);
  const [jump,setJump]=useState<Level|null>(null);
  useLayoutEffect(()=>{
    if(mode!=='columns'||!jump)return;
    const column=columnsRef.current?.querySelector<HTMLElement>(`[data-testid="trace-column-${jump}"]`);
    column?.scrollIntoView({behavior:'smooth',inline:'start',block:'nearest'});
    column?.focus({preventScroll:true});
    setJump(null);
  },[mode,jump]);
  const shown=(level:Level)=>onlyGaps?model.items[level].filter(i=>i.gap):model.items[level];

  const orient=(item:TraceItem,other:string):{source:string;target:string;type:string}|null=>{
    const a=snapshot.elements.find(e=>e.id===item.id),b=snapshot.elements.find(e=>e.id===other);if(!a||!b)return null;
    const forward=allowedRelationships(snapshot,a,b).types[0];if(forward)return {source:a.id,target:b.id,type:forward.name};
    const backward=allowedRelationships(snapshot,b,a).types[0];return backward?{source:b.id,target:a.id,type:backward.name}:null;
  };
  const candidates=(item:TraceItem,slotLevels:Level[])=>snapshot.elements.filter(e=>e.id!==item.id&&slotLevels.includes(levelOf(e)!)&&orient(item,e.id)).slice(0,200);
  const link=async(item:TraceItem,other:string)=>{
    const ends=orient(item,other);if(!editor||!ends){setNote('The methodology allows no link between these elements');return;}
    const ok=await editor.connect({source:ends.source,target:ends.target,relationshipType:ends.type,role:'',metadata:{}});
    if(ok){setPicking(null);setNote('');}
  };
  const createSource=async(item:TraceItem)=>{
    if(!editor)return;
    const type=createTypes(snapshot,'sources',null)[0];if(!type){setNote('The methodology has no source type to create');return;}
    const id=await editor.create({aspect:'sources',elementType:type.name,title:`Source for ${item.id}: ${item.title}`,status:'draft',parent:null,tags:[],attributes:{}});
    if(!id)return;
    // The new element reaches the snapshot with the next render; connect with the controller that has seen it.
    for(let tries=0;tries<40&&!snapshotRef.current.elements.some(e=>e.id===id);tries++)await new Promise(resolve=>setTimeout(resolve,50));
    const ends=orient(item,id);
    if(!ends||!(await editorRef.current?.connect({source:ends.source,target:ends.target,relationshipType:ends.type,role:'',metadata:{}})))setNote(`Source ${id} was created but could not be linked to ${item.id}`);else setNote('');
  };

  const requirements=shown('requirement'),targets=[...shown('code'),...shown('test')];
  return <section className="trace-workspace" aria-label="Traces" data-testid="trace-workspace" data-spec-id="WID-130">
    <header className="investigation-title"><div><h2>Traces</h2><p>What is not carried through to code and tests · {label} · <span data-testid="trace-count">{LEVELS.reduce((n,l)=>n+shown(l).length,0)}</span> elements</p></div>
      <div role="group" aria-label="Traces mode" className="trace-modes" data-spec-id="WID-132"><button data-testid="trace-mode-columns" aria-pressed={mode==='columns'} onClick={()=>setMode('columns')}>Columns</button><button data-testid="trace-mode-matrix" aria-pressed={mode==='matrix'} onClick={()=>setMode('matrix')}>Matrix</button></div></header>
    <div className="trace-score" data-testid="trace-score" data-spec-id="WID-131" data-present={model.total.present} data-required={model.total.required} aria-label="Trace score">
      <div className="trace-score-total"><strong data-testid="trace-score-total">{model.total.percent===null?'—':model.total.percent+'%'}</strong><span data-testid="trace-score-links">{model.total.present} / {model.total.required} required links</span></div>
      {model.scores.map(score=><div key={score.level} className="trace-score-level" data-testid={'trace-score-'+score.level} data-present={score.present} data-required={score.required} data-gaps={score.gaps}>
        <button className="trace-score-jump" data-testid={'trace-jump-'+score.level} aria-label={`Scroll to the ${LEVEL_TITLES[score.level]} column`} onClick={()=>{setMode('columns');setJump(score.level);}}><span>{LEVEL_TITLES[score.level]}</span><strong>{score.percent===null?'—':score.percent+'%'}</strong><small>{score.present} / {score.required} · {score.gaps} {score.gaps===1?'gap':'gaps'}</small></button></div>)}
      <button className="trace-only-gaps" data-testid="trace-only-gaps" aria-pressed={onlyGaps} onClick={()=>setOnlyGaps(v=>!v)}>Only gaps</button>
    </div>
    {note&&<p className="trace-notice-line" role="status">{note}</p>}{editor?.error&&<p className="trace-notice-line" role="alert">{editor.error}</p>}
    {mode==='columns'?<div className="trace-columns" data-testid="trace-columns" ref={columnsRef}>{LEVELS.map(level=><section key={level} className="trace-column" data-testid={'trace-column-'+level} aria-label={LEVEL_TITLES[level]+' column'} tabIndex={-1}>
      <header><h3>{LEVEL_TITLES[level]}</h3><span data-testid={'trace-count-'+level}>{shown(level).length}</span></header>
      <div className="trace-column-cards">{shown(level).map(item=><article key={item.id} className={'trace-card'+(item.gap?' has-gap':'')+(selectedId===item.id?' selected':'')} data-testid={'trace-card-'+item.id} data-gap={item.gap} data-suspect={item.suspect} data-spec-id="WID-130">
        <button className="trace-card-main" aria-pressed={selectedId===item.id} onClick={()=>select({kind:'element',id:item.id})}><div><code>{item.id}</code><span className="trace-status">{item.status}</span></div><strong>{item.title}</strong></button>
        {(item.gap||item.suspect)&&<div className="trace-marks">{item.gap&&<span className="trace-gap-mark" data-testid={'trace-gap-mark-'+item.id}>Gap: no {item.missing.map(s=>s.label).join(', no ')}</span>}{item.suspect&&<span className="trace-suspect-badge" data-testid={'trace-suspect-'+item.id}>suspect link</span>}</div>}
        {item.gap&&editor&&<GapActions item={item} picking={picking} setPicking={setPicking} candidates={candidates} link={link} createSource={createSource} pending={editor.pending}/>}
      </article>)}{!shown(level).length&&<p className="trace-column-empty">{onlyGaps?'No gaps':'Nothing in scope'}</p>}</div>
    </section>)}</div>
    :<div className="trace-matrix" data-testid="trace-matrix" aria-label="Requirements against code and tests"><div className="trace-matrix-scroll"><table><caption className="sr-only">Last verify result of each requirement for each code and test element</caption>
      <thead><tr><th scope="col">Requirement ↓ / Code, Test →</th>{targets.map(t=><th scope="col" key={t.id} data-testid={'trace-matrix-col-'+t.id}><code>{t.id}</code><span>{LEVEL_TITLES[t.level]}</span></th>)}</tr></thead>
      <tbody>{requirements.map(r=><tr key={r.id} data-testid={'trace-matrix-row-'+r.id}><th scope="row"><button onClick={()=>select({kind:'element',id:r.id})}><code>{r.id}</code><span>{r.title}</span></button></th>{targets.map(t=>{
        const linked=reaches(snapshot,r.id,t.id),result=linked?verify[r.id]?.[t.id]??verify[r.id]?.['*']:undefined;
        return <td key={t.id} data-testid={`trace-matrix-cell-${r.id}-${t.id}`} data-linked={linked} data-result={result?.result??''}>{linked&&<button onClick={()=>select({kind:'element',id:t.id})} title={result?.at}>{result?result.result:'not verified'}</button>}</td>;
      })}</tr>)}</tbody></table>{!requirements.length&&<p className="trace-column-empty">No requirements in scope</p>}</div></div>}
  </section>;
}

function GapActions({item,picking,setPicking,candidates,link,createSource,pending}:{item:TraceItem;picking:string|null;setPicking:(id:string|null)=>void;candidates:(item:TraceItem,levels:Level[])=>{id:string;title:string}[];link:(item:TraceItem,other:string)=>void;createSource:(item:TraceItem)=>void;pending:boolean}){
  const slot:Slot=item.missing[0],open=picking===item.id,options=open?candidates(item,slot.levels):[];
  return <div className="trace-gap-actions" data-spec-id="WID-133">
    <button data-testid={'trace-link-'+item.id} aria-expanded={open} disabled={pending} onClick={()=>setPicking(open?null:item.id)}>Create link to {slot.label}</button>
    {item.missing.some(s=>s.levels.includes('source'))&&<button data-testid={'trace-source-'+item.id} disabled={pending} onClick={()=>createSource(item)}>Create source</button>}
    {open&&<select aria-label={'Link '+item.id+' to '+slot.label} data-testid={'trace-link-target-'+item.id} defaultValue="" onChange={e=>{if(e.target.value)link(item,e.target.value);}}><option value="">Choose {slot.label}…</option>{options.map(o=><option key={o.id} value={o.id}>{o.id} · {o.title}</option>)}</select>}
  </div>;
}
