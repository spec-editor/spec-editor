import {useEffect,useLayoutEffect,useMemo,useRef,useState} from 'react';
import type {PreparedView,Selection,Snapshot,UmlDocument} from '../contracts';
import type {DuplicationGroup,DuplicationPlace,DuplicationReport} from '../embedding/host-api';
import {allowedRelationships,createTypes} from '../editing/methodology';
import {useEditing} from '../editing/controller';
import {LEVELS,LEVEL_TITLES,buildTraceModel,levelOf,reaches,scopeIds,type Level,type Slot,type TraceItem,type VerifyResult} from '../graph/traceLevels';

export type {DuplicationGroup,DuplicationPlace,DuplicationReport} from '../embedding/host-api';
export type VerifyResults=Record<string,Record<string,VerifyResult>>;
type Mode='columns'|'matrix'|'duplication';

const normPath=(p:string)=>p.replaceAll('\\','/').replace(/^\.\//,'');
const MODE_KEY='specEditor.tracesMode';
const readSavedMode=(enabled:boolean):Mode=>{
  if(!enabled||typeof sessionStorage==='undefined')return 'columns';
  const v=sessionStorage.getItem(MODE_KEY);
  return v==='matrix'||v==='duplication'||v==='columns'?v:'columns';
};
const saveMode=(enabled:boolean,next:Mode)=>{
  if(!enabled||typeof sessionStorage==='undefined')return;
  try{sessionStorage.setItem(MODE_KEY,next);}catch{/* storage unavailable */}
};

/**
 * Traces: level columns Source, Requirement, Component, Code, Test with a trace score,
 * a gap filter, a requirement × code/test matrix, duplication mode and gap actions.
 *
 * @implements WID-130
 * @implements WID-131
 * @implements WID-132
 * @implements WID-133
 * @implements WID-134
 * @implements WID-166, WID-166.render_duplication_mode
 * @implements WID-167, WID-167.start_consolidation_source
 */
export function TraceWorkspace({view,snapshot,uml,selection,select,loadVerifyResults,loadDuplicationReport,active=true}:{view:PreparedView;snapshot:Snapshot;uml:UmlDocument;selection:Selection;select:(selection:Selection)=>void;loadVerifyResults?:(signal?:AbortSignal)=>Promise<VerifyResults>;loadDuplicationReport?:(signal?:AbortSignal)=>Promise<DuplicationReport>;active?:boolean}){
  const editor=useEditing(),editorRef=useRef(editor),snapshotRef=useRef(snapshot);editorRef.current=editor;snapshotRef.current=snapshot;
  const persistMode=Boolean(view.id);
  const [mode,setModeState]=useState<Mode>(()=>readSavedMode(persistMode)),[onlyGaps,setOnlyGaps]=useState(false),[picking,setPicking]=useState<string|null>(null),[note,setNote]=useState('');
  const setMode=(next:Mode)=>{saveMode(persistMode,next);setModeState(next);};
  const [verify,setVerify]=useState<VerifyResults>({});
  const [duplication,setDuplication]=useState<DuplicationReport>({groups:[]});
  const [consolidated,setConsolidated]=useState<Record<string,string>>({});
  const consolidatedRef=useRef<Record<string,string>>({});consolidatedRef.current=consolidated;
  const label=view.scope.label;
  const anchors=view.traces?.anchorIds;
  const ids=useMemo(()=>scopeIds(snapshot,label,anchors),[snapshot,label,anchors]);
  const model=useMemo(()=>buildTraceModel(snapshot,ids,uml.elements),[snapshot,ids,uml]);
  useEffect(()=>{
    if(!loadVerifyResults)return;const controller=new AbortController();
    loadVerifyResults(controller.signal).then(setVerify).catch(()=>{if(!controller.signal.aborted)setVerify({});});
    return()=>controller.abort();
  },[loadVerifyResults,snapshot.revision]);
  useEffect(()=>{
    if(!loadDuplicationReport)return;const controller=new AbortController();
    loadDuplicationReport(controller.signal).then(r=>setDuplication(r??{groups:[]})).catch(()=>{if(!controller.signal.aborted)setDuplication({groups:[]});});
    return()=>controller.abort();
  },[loadDuplicationReport,snapshot.revision]);
  const selectedId=selection?.kind==='element'?selection.id:null;
  const selectedRef=useRef(selectedId),selectRef=useRef(select);selectedRef.current=selectedId;selectRef.current=select;
  // A new tree scope selects its first remaining element in the shared inspector.
  // Keep an explicit card selection while it still belongs to that scope.
  useEffect(()=>{
    if(!active||(selectedRef.current&&(ids.has(selectedRef.current)||Object.values(consolidatedRef.current).includes(selectedRef.current))))return;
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

  const orientIds=(firstId:string,secondId:string):{source:string;target:string;type:string}|null=>{
    const snap=snapshotRef.current;
    const a=snap.elements.find(e=>e.id===firstId),b=snap.elements.find(e=>e.id===secondId);if(!a||!b)return null;
    const forward=allowedRelationships(snap,a,b).types[0];if(forward)return {source:a.id,target:b.id,type:forward.name};
    const backward=allowedRelationships(snap,b,a).types[0];return backward?{source:b.id,target:a.id,type:backward.name}:null;
  };
  const orient=(item:TraceItem,other:string):{source:string;target:string;type:string}|null=>orientIds(item.id,other);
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

  const elementById=useMemo(()=>new Map(snapshot.elements.map(e=>[e.id,e])),[snapshot.elements]);
  const fileElements=useMemo(()=>{
    const map=new Map<string,string[]>();
    for(const u of uml.elements){
      for(const loc of u.codeLocations??[]){
        const key=normPath(loc.path);
        const list=map.get(key)??[];
        if(!list.includes(u.id))list.push(u.id);
        map.set(key,list);
      }
    }
    return map;
  },[uml.elements]);

  const allLinkedIds=useMemo(()=>{
    const activeIds=new Set(snapshot.elements.filter(e=>e.status!=='deprecated'&&levelOf(e)!==null).map(e=>e.id));
    const linked=new Set<string>();
    for(const r of snapshot.relationships){
      if(r.unresolved||!activeIds.has(r.source)||!activeIds.has(r.target))continue;
      linked.add(r.source);linked.add(r.target);
    }
    return linked;
  },[snapshot.elements,snapshot.relationships]);

  const wholeProjectScope=useMemo(
    ()=>!elementById.has(label)&&!snapshot.aspects.some(a=>a.id===label)&&(!anchors||[...allLinkedIds].every(id=>ids.has(id))),
    [allLinkedIds,anchors,elementById,ids,label,snapshot.aspects],
  );

  // @implements WID-167, WID-167.start_consolidation_source
  const startConsolidationSource=async(group:DuplicationGroup):Promise<string|null>=>{
    if(!editor)return null;
    const type=createTypes(snapshot,'sources',null)[0];
    if(!type){setNote('The methodology has no source type to create');return null;}
    const places=group.code_places??group.places??[];
    const ruleTitle=group.title??group.rule??group.id;
    const placeLabels=places.map(p=>{
      const start=p.start_line??p.startLine,end=p.end_line??p.endLine??start;
      const loc=start?`${p.path}:${start}${end&&end!==start?`-${end}`:''}`:p.path;
      return p.symbol?`${loc} (${p.symbol})`:loc;
    });
    const coveredByPlace=new Set(places.map(p=>p.element_id).filter((x):x is string=>Boolean(x)));
    const elementLabels=(group.elements??[]).filter(eid=>!coveredByPlace.has(eid)).map(eid=>{
      const el=elementById.get(eid);
      return el?.title?`${eid} (${el.title})`:eid;
    });
    const copies=[...placeLabels,...elementLabels];
    const checkTargets=copies.length?copies:[ruleTitle];
    const content=[
      `Consolidate duplication group ${group.id}: ${ruleTitle}`,
      group.conflict?`Conflict detected${group.conflict_reason?`: ${group.conflict_reason}`:''}. Resolve behavioural differences under acceptance checks before merging.`:'',
      '',
      '## Copies',
      ...checkTargets.map((copy,idx)=>`${idx+1}. ${copy}`),
      '',
      '## Step 1: Acceptance checks for every copy (before merge)',
      ...checkTargets.map((copy,idx)=>`- [ ] AC-${idx+1}: Add and verify an acceptance check covering ${copy} before modifying or merging any copy.`),
      '',
      '## Step 2: Merge copies (only after Step 1 acceptance checks pass)',
      `- [ ] Merge the ${checkTargets.length} ${checkTargets.length===1?'copy':'copies'} of ${group.id} into a single shared rule/implementation only after every Step 1 acceptance check passes.`,
      '- [ ] Re-run all acceptance checks and confirm the duplication finding is resolved.',
    ].filter((line,idx,arr)=>!(line===''&&arr[idx-1]==='')).join('\n').trim();
    const id=await editor.create({
      aspect:'sources',
      elementType:type.name,
      title:`Consolidate ${group.id}: ${ruleTitle}`,
      status:'draft',
      parent:null,
      tags:['duplication-consolidation'],
      attributes:{
        consolidation:{
          group_id:group.id,
          kind:group.kind,
          conflict:Boolean(group.conflict),
          elements:group.elements??[],
          places:placeLabels,
          phase_order:['acceptance_checks_for_every_copy','merge_copies'],
        },
      },
      content,
    });
    if(!id)return null;
    for(let tries=0;tries<40&&!snapshotRef.current.elements.some(e=>e.id===id);tries++)await new Promise(resolve=>setTimeout(resolve,50));
    const linkedTargets=new Set<string>(group.elements??[]);
    for(const p of places){
      if(p.element_id)linkedTargets.add(p.element_id);
      for(const eid of fileElements.get(normPath(p.path))??[])linkedTargets.add(eid);
    }
    const connected:string[]=[];
    for(const targetId of linkedTargets){
      if(targetId===id)continue;
      if(connected.length>0)await new Promise(resolve=>setTimeout(resolve,150));
      const ends=orientIds(id,targetId);
      if(!ends)continue;
      const req={source:ends.source,target:ends.target,relationshipType:ends.type,role:`consolidates ${group.id}`,metadata:{duplication_group_id:group.id}};
      let ok=await editorRef.current?.connect(req);
      if(!ok){
        await new Promise(resolve=>setTimeout(resolve,180));
        editorRef.current?.clearError();
        const retryEnds=orientIds(id,targetId);
        if(retryEnds)ok=await editorRef.current?.connect({...req,source:retryEnds.source,target:retryEnds.target,relationshipType:retryEnds.type});
      }
      if(ok)connected.push(targetId);
    }
    setConsolidated(prev=>({...prev,[group.id]:id}));
    selectRef.current({kind:'element',id});
    if(linkedTargets.size>0&&connected.length===0){
      setNote(`Consolidation source ${id} was created for ${group.id} but could not be linked to ${[...linkedTargets].join(', ')}`);
    }else{
      setNote(`Consolidation source ${id} created for ${group.id}`);
    }
    return id;
  };

  const scopedDuplications=useMemo(()=>{
    return (duplication.groups??[]).filter(group=>{
      const places=group.code_places??group.places??[];
      const linked=new Set<string>(group.elements??[]);
      for(const p of places){
        if(p.element_id)linked.add(p.element_id);
        for(const eid of fileElements.get(normPath(p.path))??[])linked.add(eid);
      }
      if(linked.size>0)return [...linked].some(id=>ids.has(id));
      return wholeProjectScope;
    });
  },[duplication.groups,fileElements,ids,wholeProjectScope]);

  // @implements WID-166, WID-166.render_duplication_mode
  const renderDuplicationMode=()=>(
    <div className="trace-duplication" data-testid="trace-duplication" data-spec-id="WID-166" aria-label="Duplication groups">
      {scopedDuplications.map(group=>{
        const places=group.code_places??group.places??[];
        const ruleTitle=group.title??group.rule??group.id;
        const kindLabel=group.kind==='model_rule'?'Model rule':'Copied code';
        return <article key={group.id} className={'trace-duplication-group'+(group.conflict?' has-conflict':'')} data-testid={'trace-duplication-group-'+group.id} data-conflict={String(Boolean(group.conflict))} data-kind={group.kind}>
          <div className="trace-duplication-rule" data-testid={'trace-duplication-rule-'+group.id}>
            <div className="trace-duplication-rule-head"><code>{group.id}</code><span className="trace-status">{kindLabel}</span></div>
            <strong>{ruleTitle}</strong>
            {group.conflict&&<div className="trace-marks"><span className="trace-suspect-badge trace-conflict-mark" data-testid={'trace-duplication-conflict-'+group.id}>Conflict{group.conflict_reason?`: ${group.conflict_reason}`:''}</span></div>}
            {editor&&<div className="trace-gap-actions trace-duplication-actions" data-spec-id="WID-167">
              <button data-testid={'trace-consolidate-'+group.id} disabled={editor.pending} onClick={()=>void startConsolidationSource(group)}>Start consolidation</button>
              {consolidated[group.id]&&<button data-testid={'trace-consolidated-source-'+group.id} onClick={()=>select({kind:'element',id:consolidated[group.id]})}>Open {consolidated[group.id]}</button>}
            </div>}
          </div>
          <div className="trace-duplication-join" aria-hidden="true">→</div>
          <ul className="trace-duplication-places" data-testid={'trace-duplication-places-'+group.id}>
            {(group.elements??[]).map(eid=>{
              const el=elementById.get(eid);
              return <li key={'el:'+eid} className={'trace-duplication-place'+(selectedId===eid?' selected':'')} data-testid={`trace-duplication-element-${group.id}-${eid}`}>
                <button className="trace-card-main" aria-pressed={selectedId===eid} onClick={()=>select({kind:'element',id:eid})}>
                  <div><code>{eid}</code><span className="trace-status">{el?.status??'element'}</span></div>
                  <strong>{el?.title??eid}</strong>
                </button>
              </li>;
            })}
            {places.map((p,idx)=>{
              const start=p.start_line??p.startLine,end=p.end_line??p.endLine??start;
              const loc=start?`${p.path}:${start}${end&&end!==start?`-${end}`:''}`:p.path;
              const targetId=p.element_id??fileElements.get(normPath(p.path))?.[0];
              return <li key={`code:${loc}:${idx}`} className="trace-duplication-place" data-testid={`trace-duplication-place-${group.id}-${idx}`}>
                {targetId?<button className="trace-card-main" onClick={()=>select({kind:'element',id:targetId})}><div><code>{loc}</code><span className="trace-status">{targetId}</span></div>{p.symbol&&<strong>{p.symbol}</strong>}</button>
                  :<div className="trace-card-main"><div><code>{loc}</code><span className="trace-status">code</span></div>{p.symbol&&<strong>{p.symbol}</strong>}</div>}
              </li>;
            })}
          </ul>
        </article>;
      })}
      {!scopedDuplications.length&&<p className="trace-column-empty" data-testid="trace-duplication-empty">No duplication groups in scope</p>}
    </div>
  );

  const requirements=shown('requirement'),targets=[...shown('code'),...shown('test')];
  return <section className="trace-workspace" aria-label="Traces" data-testid="trace-workspace" data-spec-id="WID-130">
    <header className="investigation-title"><div><h2>Traces</h2><p>What is not carried through to code and tests · {label} · <span data-testid="trace-count">{LEVELS.reduce((n,l)=>n+shown(l).length,0)}</span> elements</p></div>
      <div role="group" aria-label="Traces mode" className="trace-modes" data-spec-id="WID-132"><button data-testid="trace-mode-columns" aria-pressed={mode==='columns'} onClick={()=>setMode('columns')}>Columns</button><button data-testid="trace-mode-matrix" aria-pressed={mode==='matrix'} onClick={()=>setMode('matrix')}>Matrix</button><button data-testid="trace-mode-duplication" aria-pressed={mode==='duplication'} onClick={()=>setMode('duplication')}>Duplication</button></div></header>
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
    :mode==='duplication'?renderDuplicationMode()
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
