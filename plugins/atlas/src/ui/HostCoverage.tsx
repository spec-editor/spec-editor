import {useState,type ReactNode} from 'react';
import type {Selection,Snapshot} from '../contracts';
import {coverageColumns,type HostCoverageReport,type HostCoverageColumn,type HostCoverageCell} from '../embedding/coverage';
export interface CoverageCellSelection {sourceId:string;column:HostCoverageColumn;}
export function HostCoverageMatrix({report,snapshot,selection,select,cell,onCell}:{report:HostCoverageReport;snapshot:Snapshot;selection:Selection;select:(selection:Selection)=>void;cell:CoverageCellSelection|null;onCell:(cell:CoverageCellSelection)=>void}){
  const [page,setPage]=useState(0),[query,setQuery]=useState(''),size=30;
  const byId=new Map(snapshot.elements.map(element=>[element.id,element]));
  const rows=report.rows.filter(row=>(row.id+' '+byId.get(row.id)?.title).toLowerCase().includes(query.toLowerCase()));
  const safePage=Math.min(page,Math.max(0,Math.ceil(rows.length/size)-1));
  if(report.view.sourceRevision!==snapshot.revision)return <section className="coverage-workspace" data-testid="coverage-workspace" aria-label="Coverage workspace"><p role="status">Coverage not loaded for this model revision. Reload coverage to inspect current findings.</p></section>;
  const missing=report.rows.filter(row=>row.cells.implemented.state==='known'&&row.cells.implemented.kind==='missing').length;
  return <section className="coverage-workspace host-coverage-workspace" data-testid="coverage-workspace" aria-label="Coverage workspace"><div className="coverage-metric"><div><h2>{report.view.title}</h2><p>{report.view.summary}</p></div><div data-testid="coverage-metric"><strong>{report.rows.length} requirements</strong><p>{missing} with explicit missing @implements findings</p></div></div>
    <label className="host-coverage-filter">Filter requirements <input value={query} onChange={event=>{setQuery(event.target.value);setPage(0);}}/></label>
    <div className="coverage-table-scroll"><table className="host-coverage-table"><caption>Host coverage matrix · {rows.length} / {report.rows.length} requirements · declared counts do not prove runtime execution</caption><thead><tr><th>Requirement</th>{coverageColumns.map(column=><th key={column}>{column}</th>)}</tr></thead><tbody>{rows.slice(safePage*size,(safePage+1)*size).map(row=><tr key={row.id} className={selection?.kind==='element'&&selection.id===row.id?'related':''}><th scope="row"><button aria-label={'Select source '+row.id} onClick={()=>select({kind:'element',id:row.id})}><code>{row.id}</code><span>{byId.get(row.id)?.title}</span></button></th>{coverageColumns.map(column=>{const value=row.cells[column],active=cell?.sourceId===row.id&&cell.column===column;return <td key={column}><button data-testid={'host-coverage-cell-'+row.id+'-'+column.replaceAll(' ','-')} data-state={value.state} data-kind={value.state==='known'&&(value.ids.length||value.kind==='missing')?value.kind:undefined} aria-pressed={active} title={value.explanation} onClick={()=>{onCell({sourceId:row.id,column});select({kind:'element',id:row.id});}}>{value.state==='notLoaded'?'Not loaded':value.ids.length}</button></td>;})}</tr>)}</tbody></table>{!rows.length&&<p>No top-level requirements match this aspect or filter.</p>}</div>
    {rows.length>size&&<nav className="coverage-pagination" aria-label="Host coverage pages"><button disabled={!safePage} onClick={()=>setPage(safePage-1)}>Previous</button><span>{safePage+1} / {Math.ceil(rows.length/size)}</span><button disabled={(safePage+1)*size>=rows.length} onClick={()=>setPage(safePage+1)}>Next</button></nav>}
    <p className="coverage-legend">Implemented: 1 unless the indexer lists the requirement without @implements (0). Tested: elements with acceptance criteria. Acceptance passed: tested elements with status confirmed. Not loaded: required host input is absent. Zero declared links is a model count.</p>
    <details className="host-divergence"><summary>Model / code divergence sections</summary>
      <section><h3>Elements referencing missing files</h3>{report.data.dead_paths===undefined?<p>Not loaded</p>:!Object.keys(report.data.dead_paths).length?<p>No supplied missing-file findings</p>:<PagedFacts items={Object.entries(report.data.dead_paths).map(([id,paths])=><p key={id}><code>{id}</code>: {paths.join(', ')||'no paths listed'}</p>)}/>}</section>
      <section><h3>Confirmed without @implements</h3><ResultList ids={report.data.confirmed_without_implements} byId={byId} select={select}/></section>
      <section><h3>Dangling @implements</h3><ResultList ids={report.data.dangling_implements} byId={byId} select={select}/></section>
      <section><h3>Files with @implements by directory</h3>{report.data.implements_share===undefined?<p>Not loaded</p>:!Object.keys(report.data.implements_share).length?<p>No supplied directory counts</p>:<PagedFacts items={Object.entries(report.data.implements_share).map(([directory,[annotated,total]])=><p key={directory}><code>{directory}</code>: {annotated} / {total} files</p>)}/>}</section>
    </details>
  </section>;
}
function ResultList({ids,byId,select}:{ids?:string[];byId:Map<string,Snapshot['elements'][number]>;select:(selection:Selection)=>void}){
  return ids===undefined?<p>Not loaded</p>:!ids.length?<p>No supplied findings</p>:<PagedFacts items={ids.map((id,index)=><p key={index}>{byId.has(id)?<button onClick={()=>select({kind:'element',id})}>{id}</button>:<><code>{id}</code> · unavailable in the captured model</>}</p>)}/>;
}
export function HostCoverageInspector({report,snapshot,selection,cell,reveal,close,overlayContent}:{report:HostCoverageReport;snapshot:Snapshot;selection:Selection;cell:CoverageCellSelection|null;reveal:(id:string)=>void;close:()=>void;overlayContent?:ReactNode}){
  const id=selection?.kind==='element'?selection.id:null,element=snapshot.elements.find(element=>element.id===id),row=report.rows.find(row=>row.id===id);
  const current=report.view.sourceRevision===snapshot.revision;
  const cells: [HostCoverageColumn,HostCoverageCell][]=row?(cell?.sourceId===id?[[cell.column,row.cells[cell.column]]]:coverageColumns.map(column=>[column,row.cells[column]])):[];
  return <aside className="inspector coverage-inspector" aria-label="Selection inspector"><div className="panel-heading"><span>HOST COVERAGE</span><button className="panel-close" aria-label="Close element details" onClick={close}>×</button></div>{overlayContent}
    {!id?<p>Select a requirement or count cell.</p>:<><code className="selected-id">{id}</code><h2>{element?.title??id}</h2><button onClick={()=>reveal(id)}>Open {id} in map ↗</button>{!current?<p>Coverage not loaded for this revision.</p>:cells.map(([column,value])=><section key={column}><h3>{column}</h3><p>{value.explanation}</p>{value.state==='notLoaded'?<p>Not loaded</p>:<><p>{value.ids.length} {value.kind==='declared'?'declared relationship records':value.kind==='count'?'counted elements':value.kind==='missing'?'implemented elements':'explicit findings'}</p>{value.ids.map((target,index)=><p key={index}>{target===id?<code>{target}</code>:<button onClick={()=>reveal(target)}>Open {target} in map ↗</button>}{value.recordIds?.[index]&&<code> · {value.recordIds[index]}</code>}{column==='stale paths'&&<code>{report.data.dead_paths?.[target]?.join(', ')}</code>}</p>)}</>}</section>)}</>}
  </aside>;
}

function PagedFacts({items}:{items:ReactNode[]}){
  const [page,setPage]=useState(0),size=50,pages=Math.max(1,Math.ceil(items.length/size)),safe=Math.min(page,pages-1);
  return <div>{items.slice(safe*size,(safe+1)*size)}{pages>1&&<nav className="coverage-pagination" aria-label="Coverage facts pages"><button disabled={!safe} onClick={()=>setPage(safe-1)}>Previous facts</button><span>{items.length} facts · {safe+1} / {pages}</span><button disabled={safe+1===pages} onClick={()=>setPage(safe+1)}>Next facts</button></nav>}</div>;
}
