import {useEditing} from '../editing/controller';
import { useEffect, useMemo, useRef, useState } from 'react';
import { allConnections, directionArrow, filterConnections, type ConnectionFilters, type ConnectionModel } from '../graph/connections';

export interface ConnectionFocus { groupId:string|null; token:number }

export function ConnectionsBrowser({model,focus,reveal,eligibleIds}:{model:ConnectionModel;focus:ConnectionFocus;reveal:(id:string)=>void;eligibleIds?:Set<string>}) {
  const editing=useEditing();
  const [filter,setFilter]=useState<ConnectionFilters>(allConnections);
  const [page,setPage]=useState(0);
  const records=useRef<HTMLDivElement>(null);
  const turnPage=(next:number)=>{setPage(next);requestAnimationFrame(()=>records.current?.scrollIntoView({block:'start'}));};
  useEffect(()=>{
    const group=model.groups.find(g=>g.id===focus.groupId);
    setFilter(group?{...allConnections,direction:group.direction,aspect:group.aspectId,type:group.type}:allConnections);setPage(0);
  },[model.elementId,focus.token,focus.groupId]); // Reset on a new selection or an explicit portal action.
  const change=(next:Partial<ConnectionFilters>)=>{setFilter(previous=>({...previous,...next}));setPage(0);};
  const rows=useMemo(()=>filterConnections(model.rows,filter),[model,filter]);
  const pageSize=50;const start=page*pageSize;const shown=rows.slice(start,start+pageSize);
  const aspects=[...new Map(model.rows.map(r=>[r.aspectId,r.aspectTitle]))].sort((a,b)=>a[1].localeCompare(b[1]));
  const types=[...new Set(model.rows.map(r=>r.record.relationshipType))].sort();
  if(!model.rows.length)return <section className="connections-browser" aria-label="All element connections" data-total-records={0} data-spec-id="REQ-290"><p className="muted connections-empty" data-testid="connections-empty">No connections yet.{editing&&<> <button disabled={editing.pending} onClick={()=>window.dispatchEvent(new Event('atlas-connect-request'))}>Add connection</button></>}</p></section>;
  return <section className="connections-browser" aria-label="All element connections" data-total-records={model.rows.length}>
    <div className="connections-heading"><h3>Connections <span>{model.rows.length} records</span></h3><button onClick={()=>{setFilter(allConnections);setPage(0);}}>Reset</button></div>
    {eligibleIds&&<p className="muted">All captured connections remain inspectable. Outside-slice destinations require an explicit scope change.</p>}
    <div className="connection-directions" aria-label="Connection direction">
      {([['all',`All ${model.rows.length}`],['outgoing',`→ Out ${model.outgoing}`],['incoming',`← In ${model.incoming}`],...(model.self?[['self',`↻ Self ${model.self}`]]:[])]).map(([value,label])=>
        <button key={value} aria-pressed={filter.direction===value} onClick={()=>change({direction:value})}>{label}</button>)}
    </div>
    <label className="connection-search"><span>Find a connection</span><input aria-label="Find a connection" placeholder="Element, type, role, or file…" value={filter.query} onChange={event=>change({query:event.target.value})}/></label>
    <div className="connection-filters">
      <label><span>Related aspect</span><select aria-label="Related aspect" value={filter.aspect} onChange={event=>change({aspect:event.target.value})}><option value="all">All aspects</option>{aspects.map(([id,title])=><option key={id} value={id}>{title}</option>)}</select></label>
      <label><span>Link type</span><select aria-label="Link type" value={filter.type} onChange={event=>change({type:event.target.value})}><option value="all">All types</option>{types.map(type=><option key={type} value={type}>{type}</option>)}</select></label>
    </div>
    <p className="connection-result-count" aria-live="polite">{rows.length?`${start+1}–${Math.min(start+pageSize,rows.length)} of ${rows.length}`:'0'} records{rows.length!==model.rows.length?` · ${model.rows.length} total`:''}</p>
    {model.rows.length>0&&!rows.length&&<p className="muted">No connections match these filters. Reset to see all records.</p>}
    <div className="connection-records" ref={records}>{shown.map(row=><article className="connection-record" key={row.record.id} data-testid="connection-record" data-record-id={row.record.id} data-other-id={row.otherId}>
      <div className="connection-record-type"><span>{directionArrow(row.direction)} {row.record.relationshipType}</span><small>{row.record.role}</small></div>
      <p className={'connection-aspect '+(row.crossAspect?'cross-aspect':'')}>{row.crossAspect?'↗ Other aspect · ':''}{row.aspectTitle}</p>
      {eligibleIds&&!eligibleIds.has(row.otherId)&&<span className="muted">Outside slice</span>}
      <button className="connection-target" disabled={!row.other} onClick={()=>reveal(row.otherId)} aria-label={`Follow ${row.otherId}`}><code>{row.otherId}</code><span>{row.other?.title??'Element unavailable in this snapshot'}</span><b>{row.other?'↗':'?'}</b></button>
      {row.codeLocations.length>0&&<code className="connection-code-path">{row.codeLocations[0].path}{row.codeLocations[0].inferred?' · inferred':''}{row.codeLocations[0].availability==='missing'?' · file missing':''}{row.codeLocations.length>1?` +${row.codeLocations.length-1} locations`:''}</code>}
      <details className="connection-evidence"><summary>Record details</summary><p>{row.record.source} → {row.record.target}</p><p>{row.kind} · {row.record.origin}</p><pre>{JSON.stringify(row.record.metadata,null,2)}</pre><code className="source-path">{row.record.sourceRef}</code></details>
      {editing&&<button disabled={editing.pending} aria-label={'Remove relationship '+row.record.id} onClick={()=>editing.remove(row.record.id)}>Remove relationship</button>}
    </article>)}</div>
    {rows.length>pageSize&&<div className="connection-pagination"><button aria-label="Previous connections" disabled={page===0} onClick={()=>turnPage(page-1)}>← Previous</button><span>{page+1} / {Math.ceil(rows.length/pageSize)}</span><button aria-label="Next connections" disabled={start+pageSize>=rows.length} onClick={()=>turnPage(page+1)}>Next →</button></div>}
  </section>;
}
