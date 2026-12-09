import {useEffect,useLayoutEffect,useMemo,useRef,useState} from 'react';
import type {CoverageAssessment,PreparedCoverage,Selection,Snapshot,UmlDocument} from '../contracts';
import {ancestorsOf,coverageSelection,coverageTree,indexCoverage,visibleTree,type CoverageTree} from '../graph/coverage';
import type {HostCoverageReport} from '../embedding/coverage';
import {HostCoverageMatrix,type CoverageCellSelection} from './HostCoverage';

export function AssessmentBadge({assessment}:{assessment:CoverageAssessment|undefined}){
  if(!assessment)return null;
  return <span className={'coverage-status status-'+assessment.status} data-status={assessment.status} data-evidence-state={assessment.evidenceState}>
    {assessment.status}{assessment.evidenceState!=='current'&&<span> · {assessment.evidenceState} evidence</span>}
  </span>;
}
const rowSize=12,columnSize=8;
export function CoverageWorkspace({coverage,snapshot,uml,selection,select,hostCoverage,hostCell,onHostCell}:{coverage:PreparedCoverage;snapshot:Snapshot;uml:UmlDocument;selection:Selection;select:(selection:Selection)=>void;hostCoverage?:HostCoverageReport;hostCell?:CoverageCellSelection|null;onHostCell?:(cell:CoverageCellSelection)=>void}){
  const index=useMemo(()=>indexCoverage(coverage),[coverage]);
  const selected=useMemo(()=>coverageSelection(selection,index),[selection,index]);
  const elements=useMemo(()=>new Map(snapshot.elements.map(e=>[e.id,e])),[snapshot]);
  const locations=useMemo(()=>new Map(uml.elements.map(e=>[e.id,e.codeLocations.map(l=>l.path).join(' ')])),[uml]);
  const sourceTree=useMemo(()=>coverageTree(coverage.source.elementIds,snapshot,uml),[coverage,snapshot,uml]);
  const targetTree=useMemo(()=>coverageTree(coverage.target.elementIds,snapshot,uml),[coverage,snapshot,uml]);
  const [sourceQuery,setSourceQuery]=useState(''),[targetQuery,setTargetQuery]=useState(''),[status,setStatus]=useState('all');
  const [panels,setPanels]=useState<'both'|'paired'|'matrix'>('both');
  const [rowPage,setRowPage]=useState(0),[columnPage,setColumnPage]=useState(0);
  const sourceIds=useMemo(()=>coverage.source.elementIds.filter(id=>{
    const assessment=index.assessments.get(id)!;
    return (id+' '+elements.get(id)?.title).toLowerCase().includes(sourceQuery.toLowerCase())&&(status==='all'||(status==='stale'||status==='unloaded'?assessment.evidenceState===status:assessment.status===status));
  }),[coverage,index,elements,sourceQuery,status]);
  const targetIds=useMemo(()=>coverage.target.elementIds.filter(id=>(id+' '+elements.get(id)?.title+' '+locations.get(id)).toLowerCase().includes(targetQuery.toLowerCase())),[coverage,elements,locations,targetQuery]);
  const sources=useMemo(()=>new Set(sourceIds),[sourceIds]),targets=useMemo(()=>new Set(targetIds),[targetIds]);
  const sourceFocus=selection?.kind==='coveragePair'?selection.sourceId:selection?.kind==='element'&&index.assessments.has(selection.id)?selection.id:null;
  const targetFocus=selection?.kind==='coveragePair'?selection.targetId:selection?.kind==='element'&&coverage.target.elementIds.includes(selection.id)?selection.id:null;
  useEffect(()=>{
    const row=sourceIds.findIndex(id=>sourceFocus?id===sourceFocus:selected.source.has(id));
    const column=targetIds.findIndex(id=>targetFocus?id===targetFocus:selected.target.has(id));
    if(row>=0)setRowPage(Math.floor(row/rowSize));if(column>=0)setColumnPage(Math.floor(column/columnSize));
  },[selected,sourceFocus,targetFocus,sourceIds,targetIds]);
  const safeRowPage=Math.min(rowPage,Math.max(0,Math.ceil(sourceIds.length/rowSize)-1)),safeColumnPage=Math.min(columnPage,Math.max(0,Math.ceil(targetIds.length/columnSize)-1));
  const visibleSources=sourceIds.slice(safeRowPage*rowSize,(safeRowPage+1)*rowSize),visibleTargets=targetIds.slice(safeColumnPage*columnSize,(safeColumnPage+1)*columnSize);
  const pair=(sourceId:string,targetId:string)=>select({kind:'coveragePair',sourceId,targetId,mappingIds:index.pairs.get(sourceId)?.get(targetId)?.map(m=>m.id)??[]});
  const hiddenSelection=(sourceFocus!==null&&!sources.has(sourceFocus))||(targetFocus!==null&&!targets.has(targetFocus));
  const paired=useRef<HTMLDivElement>(null),[lines,setLines]=useState<{key:string;path:string;label:string;active:boolean;state:string}[]>([]);
  const draw=()=>{
    const surface=paired.current;if(!surface)return;const bounds=surface.getBoundingClientRect();
    const endpoints=(side:'source'|'target')=>{
      const points=new Map<string,{x:number;y:number}>();
      surface.querySelectorAll<HTMLElement>('[data-coverage-'+side+']').forEach(element=>{
        const b=element.getBoundingClientRect(),clip=element.closest('.coverage-tree-rows')!.getBoundingClientRect(),id=element.dataset[side==='source'?'coverageSource':'coverageTarget']!;
        if(b.top>=clip.top&&b.bottom<=clip.bottom&&!points.has(id))points.set(id,{x:(side==='source'?b.right:b.left)-bounds.left,y:b.top+b.height/2-bounds.top});
      });return points;
    };
    const from=endpoints('source'),to=endpoints('target'),next:typeof lines=[];
    for(const sourceId of from.keys())for(const [targetId,mappings] of index.pairs.get(sourceId)??[]){
      const a=from.get(sourceId),b=to.get(targetId);if(!a||!b)continue;
      const active=mappings.some(m=>selected.ids.has(m.id));
      // Unselected mappings remain available in the matrix without drawing a hairball.
      if(!active&&coverage.mappings.length>24)continue;
      const middle=(a.x+b.x)/2;
      next.push({key:sourceId+'→'+targetId,path:`M ${a.x} ${a.y} C ${middle} ${a.y}, ${middle} ${b.y}, ${b.x} ${b.y}`,label:mappings.slice(0,3).map(m=>m.label).join('; ')+(mappings.length>3?`; ${mappings.length} mappings — inspect for all labels`:''),active,state:mappings.some(m=>m.evidenceState==='unloaded')?'unloaded':mappings.some(m=>m.evidenceState==='stale')?'stale':'current'});
    }
    setLines(next);
  };
  useLayoutEffect(()=>{
    const surface=paired.current;if(!surface)return;
    let raf=0;const update=()=>{cancelAnimationFrame(raf);raf=requestAnimationFrame(draw);};
    const observer=new ResizeObserver(update);observer.observe(surface);surface.addEventListener('scroll',update,true);update();
    return()=>{observer.disconnect();surface.removeEventListener('scroll',update,true);cancelAnimationFrame(raf);};
  },[index,selected,sourceIds,targetIds,sourceTree,targetTree,panels]);
  if(hostCoverage)return <HostCoverageMatrix report={hostCoverage} snapshot={snapshot} selection={selection} select={select} cell={hostCell??null} onCell={onHostCell??(()=>{})}/>;
  return <section className={'coverage-workspace panels-'+panels} aria-label="Coverage workspace" data-testid="coverage-workspace">
    <div className="coverage-metric"><div><h2>{coverage.title}</h2><p>{coverage.definition}</p></div><div className="metric-value" title={coverage.metric.definition} data-testid="coverage-metric"><strong>{coverage.metric.covered} / {coverage.metric.eligible}</strong><span>current fully covered source elements</span></div></div>
    <div className="coverage-tools"><details className="coverage-definition"><summary>Coverage definition and evidence states</summary><p>{coverage.metric.definition}</p><p>Unknown = no conclusion. Stale = earlier evidence needs review. Unloaded = evidence has not been loaded. Empty cells = no supplied mapping, without a coverage conclusion. Code folders and context ancestors do not enter the denominator.</p></details><div className="coverage-panel-switch" role="group" aria-label="Coverage panels">{([['both','Both'],['paired','Paired trees'],['matrix','Matrix']] as const).map(([id,label])=><button key={id} aria-pressed={panels===id} onClick={()=>setPanels(id)}>{label}</button>)}</div></div>
    <div className="coverage-filters"><label>{coverage.source.title} <input aria-label="Filter coverage sources" value={sourceQuery} placeholder="ID or title…" onChange={e=>{setSourceQuery(e.target.value);setRowPage(0);}}/></label><label>Assessment <select aria-label="Filter coverage assessments" value={status} onChange={e=>{setStatus(e.target.value);setRowPage(0);}}>{['all','covered','partial','gap','unknown','stale','unloaded'].map(s=><option key={s} value={s}>{s}</option>)}</select></label><label>{coverage.target.title} <input aria-label="Filter coverage targets" value={targetQuery} placeholder="ID, title or file…" onChange={e=>{setTargetQuery(e.target.value);setColumnPage(0);}}/></label></div>
    {hiddenSelection&&<div className="coverage-filter-notice" role="status">Selection outside current filters. <button onClick={()=>{setSourceQuery('');setTargetQuery('');setStatus('all');}}>Show selection</button></div>}
    <div className="coverage-paired" ref={paired} hidden={panels==='matrix'}>
      <CoverageTreePane title={coverage.source.title} side="source" tree={sourceTree} eligible={sources} selected={selected.source} focus={sourceFocus} assessments={index.assessments} select={id=>select({kind:'element',id})} changed={draw}/>
      <div className="coverage-bridge"><span>SUPPLIED<br/>MAPPINGS</span></div>
      <CoverageTreePane title={coverage.target.title} side="target" tree={targetTree} eligible={targets} selected={selected.target} focus={targetFocus} assessments={index.assessments} select={id=>select({kind:'element',id})} changed={draw}/>
      <svg className="coverage-links" aria-label="Visible supplied mappings"><defs><marker id="coverage-arrow" viewBox="0 0 10 10" refX="10" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M 0 0 L 10 5 L 0 10" fill="none" stroke="context-stroke"/></marker></defs>{lines.map(line=><path key={line.key} d={line.path} className={(line.active?'active ':'')+line.state} markerEnd="url(#coverage-arrow)"><title>{line.label}</title></path>)}</svg>
    </div>
    <section className="coverage-matrix" aria-label="Coverage matrix" hidden={panels==='paired'}><header><h3>Coverage matrix</h3><span>{sourceIds.length} / {coverage.source.elementIds.length} sources · {targetIds.length} / {coverage.target.elementIds.length} targets · filters keep the denominator</span></header>
      <div className="coverage-table-scroll"><table><caption className="sr-only">Supplied source-to-target mappings; select a cell to inspect both endpoints.</caption><thead><tr><th scope="col">{coverage.source.title} ↓ / {coverage.target.title} →</th>{visibleTargets.map(id=><th scope="col" key={id} className={selected.target.has(id)?'related':''}><button onClick={()=>select({kind:'element',id})} aria-label={'Select target '+id}><code>{id}</code><span>{elements.get(id)?.title}</span></button></th>)}</tr></thead><tbody>{visibleSources.map(sourceId=><tr key={sourceId} className={selected.source.has(sourceId)?'related':''}><th scope="row"><button onClick={()=>select({kind:'element',id:sourceId})} aria-label={'Select source '+sourceId}><code>{sourceId}</code><span>{elements.get(sourceId)?.title}</span><AssessmentBadge assessment={index.assessments.get(sourceId)}/></button></th>{visibleTargets.map(targetId=>{
        const mappings=index.pairs.get(sourceId)?.get(targetId)??[],active=selection?.kind==='coveragePair'&&selection.sourceId===sourceId&&selection.targetId===targetId;
        const freshness=mappings.some(m=>m.evidenceState==='unloaded')?'unloaded':mappings.some(m=>m.evidenceState==='stale')?'stale':'current';
        return <td key={targetId} className={(selected.target.has(targetId)?'related ':'')+(active?'selected-cell':'')}><button data-testid={`coverage-cell-${sourceId}-${targetId}`} aria-label={`${sourceId} to ${targetId}: ${mappings.length?mappings.length+' supplied mappings, '+freshness+' evidence':'no supplied mapping'}`} aria-pressed={active} onClick={()=>pair(sourceId,targetId)}><span>{mappings.length?(freshness==='current'?'↗':freshness==='stale'?'◷':'…'):'—'}</span>{mappings.length>0&&<small>{mappings.length} · {freshness}</small>}</button></td>;
      })}</tr>)}</tbody></table>{!sourceIds.length||!targetIds.length?<p className="coverage-empty">No eligible elements match these filters.</p>:null}</div>
      <div className="coverage-matrix-pages"><Pager label="Matrix rows" page={safeRowPage} size={rowSize} count={sourceIds.length} setPage={setRowPage}/><Pager label="Matrix columns" page={safeColumnPage} size={columnSize} count={targetIds.length} setPage={setColumnPage}/></div>
      <p className="coverage-legend">↗ supplied mapping · ◷ stale evidence · … unloaded evidence · — no supplied mapping. Select a row, column, or cell to coordinate both trees and evidence.</p>
    </section>
  </section>;
}

function CoverageTreePane({title,side,tree,eligible,selected,focus,assessments,select,changed}:{title:string;side:'source'|'target';tree:CoverageTree[];eligible:Set<string>;selected:Set<string>;focus:string|null;assessments:ReturnType<typeof indexCoverage>['assessments'];select:(id:string)=>void;changed:()=>void}){
  const [collapsed,setCollapsed]=useState(new Set<string>()),[page,setPage]=useState(0);
  const panel=useRef<HTMLDivElement>(null);
  const rows=useMemo(()=>visibleTree(tree,eligible,collapsed),[tree,eligible,collapsed]);
  const selectionKey=[...selected].join('|');
  useEffect(()=>{
    const ids=focus?new Set([focus]):selected,ancestors=ancestorsOf(tree,ids);
    const opened=new Set([...collapsed].filter(key=>!ancestors.has(key)));
    if(opened.size!==collapsed.size)setCollapsed(opened);
    const all=visibleTree(tree,eligible,opened),position=all.findIndex(({node})=>node.id!==null&&ids.has(node.id));
    setPage(position>=0?Math.floor(position/50):0);
  },[selectionKey,focus,tree,eligible]);
  useLayoutEffect(()=>{changed();const chosen=panel.current?.querySelector<HTMLElement>('[aria-pressed="true"]');chosen?.scrollIntoView({block:'nearest',inline:'nearest'});},[rows,page,selectionKey]);
  const lastPage=Math.max(0,Math.ceil(rows.length/50)-1),safePage=Math.min(page,lastPage);
  return <section className={'coverage-tree coverage-tree-'+side} aria-label={title+' coverage tree'}><header><h3>{title}</h3><span>{eligible.size} eligible elements</span></header><div className="coverage-tree-rows" ref={panel}>{rows.slice(safePage*50,(safePage+1)*50).map(({node,depth})=><div key={node.key} className={'coverage-tree-row '+(node.id&&selected.has(node.id)?'related ':'')+(node.eligible?'':'context')} style={{paddingLeft:Math.min(depth,6)*14+6}}>
      {node.children.length>0?<button className="coverage-collapse" aria-label={(collapsed.has(node.key)?'Expand ':'Collapse ')+node.label} aria-expanded={!collapsed.has(node.key)} onClick={()=>setCollapsed(previous=>{const next=new Set(previous);if(next.has(node.key))next.delete(node.key);else next.add(node.key);return next;})}>{collapsed.has(node.key)?'▸':'▾'}</button>:<span className="coverage-collapse"/>}
      {node.id&&node.eligible?<button className="coverage-leaf" {...(side==='source'?{'data-coverage-source':node.id}:{'data-coverage-target':node.id})} aria-label={'Select '+side+' tree '+node.id} aria-pressed={focus===node.id} onClick={()=>select(node.id!)}><code>{node.id} <small>{node.stereotype?'«'+node.stereotype+'»':'UML '+node.kind}</small></code><span title={node.label}>{node.label}</span>{side==='source'&&<AssessmentBadge assessment={assessments.get(node.id)}/>}</button>:<span className="coverage-context" title={node.label}><span className="coverage-package">{node.kind==='artifact'?'▤':'▱'}</span>{node.id&&<code>{node.id} </code>}{node.label}{node.id&&<small> context</small>}</span>}
    </div>)}{!rows.length&&<p className="coverage-empty">No matching elements.</p>}</div>{rows.length>50&&<Pager label={title+' tree'} page={safePage} size={50} count={rows.length} setPage={setPage}/>}</section>;
}
function Pager({label,page,size,count,setPage}:{label:string;page:number;size:number;count:number;setPage:(page:number)=>void}){
  const pages=Math.max(1,Math.ceil(count/size));
  return <nav className="coverage-pagination" aria-label={label}><button aria-label={label+' previous'} disabled={page===0} onClick={()=>setPage(page-1)}>←</button><span>{label}: {page+1} / {pages}</span><button aria-label={label+' next'} disabled={page+1>=pages} onClick={()=>setPage(page+1)}>→</button></nav>;
}
