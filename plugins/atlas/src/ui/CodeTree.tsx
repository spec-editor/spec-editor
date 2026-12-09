import type { Atlas } from '../atlas/model';
import type { ScopeIndex } from '../graph/scope';

export function CodeTree({atlas,root,open,scoped}:{atlas:Atlas;root:string;open:(id:string)=>void;scoped?:ScopeIndex|null}) {
  const parent=atlas.tiles[root];
  if(!parent)return null;
  const branch=(id:string)=>{
    if(scoped&&!scoped.tiles.has(id))return null;
    const tile=atlas.tiles[id];
    if(!tile.sourceId&&tile.children.length)return <details className="code-tree-branch" key={id}>
      <summary aria-label={`Toggle ${tile.filePath??tile.name}`}><span>{tile.groupKind==='file'?'▤':'▱'} {tile.name}{tile.codeAvailability==='missing'&&<em className="code-missing">missing</em>}</span><small>{scoped?scoped.counts.get(id)??0:tile.count}</small><button aria-label={`Explore ${tile.filePath??tile.name}`} title={tile.filePath??tile.name} onClick={event=>{event.preventDefault();event.stopPropagation();open(id);}}>↗</button></summary>
      <div className="code-tree-children">{tile.children.map(branch)}</div>
    </details>;
    return <button key={id} className="code-tree-element" onClick={()=>open(id)}><code>{tile.sourceId}</code><span>{tile.name}</span> ↗</button>;
  };
  return <section className="code-tree" aria-label="Implementation file structure"><h3>{parent.groupKind==='file'?'Elements in this file':'File structure'}</h3>{parent.children.map(branch)}</section>;
}
