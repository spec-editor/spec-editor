import type {CSSProperties} from 'react';
import type {UmlNodeData} from './UmlNode';
import type {OverlayVisual} from '../embedding/overlays';
import {dominantStatus} from '../atlas/status';

export function StatusDecoration({data}:{data:UmlNodeData}){
  const counts=data.statusCounts;if(!counts?.size||!data.statusPalette)return null;
  const zoom=Math.max(.000001,data.effectiveZoom/(data.tile.bounds.width/data.tile.unitWidth));
  const color=(status:string)=>data.statusPalette![status]??data.statusPalette!.other;
  const total=[...counts.values()].reduce((sum,count)=>sum+count,0),dominant=dominantStatus(counts)!;
  const title=[...counts].map(([status,count])=>`${status}: ${count}`).join(' · ');
  return <div className="atlas-status-decoration" data-testid="tile-status" data-status-counts={JSON.stringify(Object.fromEntries(counts))} data-status-total={total} title={title}
    style={{borderLeft:`${4/zoom}px solid ${color(dominant)}`,'--status-color':color(dominant)} as CSSProperties}>
    <div className="atlas-status-wash" style={{background:color(dominant)}}/>
    <div className="atlas-status-distribution" style={{height:4/zoom}}>{[...counts].map(([status,count])=><i key={status} data-status={status} style={{background:color(status),flexGrow:count}}/>)}</div>
    {total>1&&<span className="atlas-status-count" style={{fontSize:10/zoom}}>{total} elements · {counts.get(dominant)} {dominant}</span>}
  </div>;
}

export function TileDecoration({data}:{data:UmlNodeData}){
  const overlay=data.overlay;if(!overlay)return null;
  const zoom=Math.max(.000001,data.effectiveZoom/(data.tile.bounds.width/data.tile.unitWidth));
  const {visual,markedChildren}=overlay;
  return <div className={'atlas-tile-overlay graph-node-card--'+(visual.sourceId??'overlay')} data-overlay-source={visual.sourceId} data-overlay-children={markedChildren} data-overlay-ids={JSON.stringify(overlay.ids)}
    style={{borderColor:visual.ringColor,borderWidth:visual.ringColor?3/zoom:0,borderStyle:visual.ringDashed?'dashed':'solid',fontSize:11/zoom,padding:2/zoom,'--overlay-color':visual.ringColor??'var(--atlas-text)'} as CSSProperties}>
    {(visual.badge||visual.label)&&<span className="atlas-overlay-marker" title={visual.badgeTip??visual.label} style={{maxWidth:Math.max(24,data.tile.bounds.width*zoom)/zoom}}>
      {visual.badge&&<b>{visual.badge}</b>}{markedChildren>0&&<span>{markedChildren} marked</span>}{!markedChildren&&visual.label&&<span>{visual.label}</span>}
    </span>}
  </div>;
}
export function MemberOverlay({visual,status,palette}:{visual?:OverlayVisual;status?:string;palette?:Record<string,string>}){
  return <>{status&&palette&&<i className="atlas-member-status" title={status} aria-label={'Lifecycle status '+status} style={{background:palette[status]??palette.other}}/>}{visual&&<span className="atlas-member-overlay" data-overlay-source={visual.sourceId} title={visual.badgeTip??visual.label} style={{borderColor:visual.ringColor,borderStyle:visual.ringDashed?'dashed':'solid'}}>{visual.badge??visual.label??'●'}</span>}</>;
}
