import {Handle,Position} from '@xyflow/react';
import type {UmlNodeData} from './UmlNode';
import {TileDecoration,StatusDecoration} from './TileDecoration';
export function GenericAtlasNode({data}:{data:UmlNodeData}){
  const {tile,expanded,effectiveZoom}=data,scale=tile.bounds.width/tile.unitWidth,z=Math.max(.00001,effectiveZoom);
  return <div className="generic-shell" data-testid={tile.parent===null?'aspect-'+tile.aspect:tile.sourceId?'element-'+tile.sourceId:'group-'+tile.id} data-notation="generic" data-depth={tile.depth} data-frame={expanded?(tile.sourceId&&!tile.viewGroup?'model':'group'):undefined} data-expanded={String(expanded)} data-world-x={tile.bounds.x} data-world-y={tile.bounds.y} style={{width:tile.bounds.width,height:tile.bounds.height,'--frame-depth':Math.min(tile.depth,4)} as React.CSSProperties}>
    <Handle type="target" position={Position.Left} style={{opacity:0,pointerEvents:'none'}}/>
    <div className={'generic-glyph '+(expanded?'generic-expanded':'')} style={{width:tile.unitWidth,height:tile.unitHeight,transform:`scale(${scale})`,transformOrigin:'top left',borderWidth:(expanded?(tile.parent===null?2:1):1.25)/z,fontSize:Math.min(18,Math.max(12,15*z))/z,'--aspect-color':data.color} as React.CSSProperties}>
      <div className="generic-heading"><small style={{fontSize:10/z}}>{tile.parent===null?'ASPECT':tile.viewGroup?'PRESENTATION GROUP':data.genericType??'ELEMENT'}</small><strong>{tile.name}</strong></div>
      {tile.sourceId&&effectiveZoom>.5&&<code style={{fontSize:10/z}}>{tile.sourceId}</code>}
      {!expanded&&tile.count>1&&<span>{tile.count} elements</span>}
      {!expanded&&tile.children.length>0&&<button className="nodrag nopan" aria-label={'Open '+(tile.sourceId??tile.name)} onClick={event=>{event.stopPropagation();data.open();}}>Explore ↗</button>}
    </div><StatusDecoration data={data}/><TileDecoration data={data}/><Handle type="source" position={Position.Right} style={{opacity:0,pointerEvents:'none'}}/>
  </div>;
}
