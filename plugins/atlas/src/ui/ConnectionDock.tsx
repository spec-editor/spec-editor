import {hostColor} from '../embedding/palette';
import { useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { Bounds } from '../atlas/model';
import type { Camera, Snapshot } from '../contracts';
import { directionArrow, type ConnectionGroup, type ConnectionModel } from '../graph/connections';

interface Tether { id:string;path:string;color:string;incoming:boolean;solid:boolean }
const colors=[hostColor('#087f8c'),hostColor('#5867b4'),hostColor('#a45b3a'),hostColor('#8660a0'),hostColor('#3e7e60'),hostColor('#9a752d'),hostColor('#4c7390'),hostColor('#8a6170'),hostColor('#577869')];

export function ConnectionDock({model,snapshot,camera,viewport,bounds,anchored,inspect,reveal,focus,close}: {
  model:ConnectionModel;snapshot:Snapshot;camera:Camera;viewport:{width:number;height:number};bounds:Bounds|null;anchored:boolean;
  inspect:(groupId:string|null)=>void;reveal:(id:string)=>void;focus:()=>void;close:()=>void;
}) {
  const dock=useRef<HTMLElement>(null);const list=useRef<HTMLDivElement>(null);
  const anchors=useRef(new Map<string,HTMLButtonElement>());
  const [scroll,setScroll]=useState(0);const [tethers,setTethers]=useState<Tether[]>([]);
  const color=(aspect:string)=>colors[Math.max(0,snapshot.aspects.findIndex(a=>a.id===aspect))%colors.length];
  const aspects=useMemo(()=>{
    const groups=new Map<string,{title:string;crossAspect:boolean;groups:ConnectionGroup[];records:number}>();
    for(const group of model.groups){
      const aspect=groups.get(group.aspectId)??{title:group.aspectTitle,crossAspect:group.crossAspect,groups:[],records:0};
      aspect.groups.push(group);aspect.records+=group.rows.length;groups.set(group.aspectId,aspect);
    }
    return [...groups];
  },[model]);
  useLayoutEffect(()=>{
    const pane=dock.current?.parentElement?.getBoundingClientRect();const clip=list.current?.getBoundingClientRect();
    if(!pane||!clip||!bounds||!anchored){setTethers([]);return;}
    const left=bounds.x*camera.zoom+camera.x,top=bounds.y*camera.zoom+camera.y;
    const right=left+bounds.width*camera.zoom,bottom=top+bounds.height*camera.zoom;
    if(right<0||left>viewport.width||bottom<0||top>viewport.height){setTethers([]);return;}
    const paths:Tether[]=[];
    model.groups.forEach((group,i)=>{
      const button=anchors.current.get(group.id)?.getBoundingClientRect();if(!button)return;
      const center=button.y+button.height/2;if(center<clip.top||center>clip.bottom)return;
      const end={x:button.x-pane.x,y:center-pane.y};
      const start={x:Math.max(0,Math.min(right,end.x-28)),y:Math.max(24,Math.min((top+bottom)/2,viewport.height-24))};
      const bend=Math.max(22,(end.x-start.x)*.55);
      paths.push({id:String(i),path:`M${start.x},${start.y} C${start.x+bend},${start.y} ${end.x-bend},${end.y} ${end.x},${end.y}`,color:color(group.aspectId),incoming:group.direction==='incoming',solid:group.kind==='association'||group.kind==='controlFlow'});
    });setTethers(paths);
  },[model,camera,viewport,bounds,anchored,scroll]);
  return <>
    <svg className="connection-tethers" aria-hidden="true">{tethers.map(tether=><g key={tether.id}>
      <defs><marker id={`connection-arrow-${tether.id}`} markerWidth="8" markerHeight="8" viewBox="0 0 8 8" refX="7" refY="4" orient="auto-start-reverse"><path d="M1 1 L7 4 L1 7" fill="none" stroke={tether.color} strokeWidth="1.2"/></marker></defs>
      <path d={tether.path} stroke={tether.color} strokeWidth="1.1" strokeDasharray={tether.solid?undefined:'5 4'} fill="none" markerStart={tether.incoming?`url(#connection-arrow-${tether.id})`:undefined} markerEnd={tether.incoming?undefined:`url(#connection-arrow-${tether.id})`}/>
    </g>)}</svg>
    <aside className="connection-dock" ref={dock} aria-label={`Connections of ${model.elementId}`} data-testid="connection-dock" data-total-records={model.rows.length} onWheel={event=>event.stopPropagation()}>
      <header><div><strong>{model.elementId}</strong><span>{model.rows.length} connections · {model.crossAspect} across aspects</span></div><button onClick={focus} aria-label={`Return to ${model.elementId}`} title="Focus selected element">⌖</button><button onClick={close} aria-label="Close element connections" title="Close element connections (Esc)">×</button></header>
      <button className="connection-show-all" onClick={()=>inspect(null)}>Browse all {model.rows.length} records <span>↗</span></button>
      {!anchored&&<p className="connection-detached">Selection folded or off screen. Connections remain available.</p>}
      <div className="connection-portal-list" ref={list} onScroll={()=>setScroll(value=>value+1)}>
        {aspects.map(([id,aspect])=><section key={id} className="connection-portal" style={{'--portal-color':color(id)} as React.CSSProperties} data-testid={`connection-aspect-${id}`}>
          <div className="connection-portal-aspect"><strong>{aspect.title}</strong><span>{aspect.crossAspect?'↗ Other aspect':id==='@unresolved'?'Missing elements':'In this aspect'} · {aspect.records}</span></div>
          {aspect.groups.map(group=><div className="connection-portal-row" key={group.id}>
            <button ref={element=>{if(element)anchors.current.set(group.id,element);else anchors.current.delete(group.id);}} className="connection-portal-type" onClick={()=>inspect(group.id)}
              aria-label={`Show ${group.direction} ${group.type} connections with ${group.aspectTitle}`}><span>{directionArrow(group.direction)} {group.type}</span><small>{group.rows.length}</small></button>
            {group.targetIds.length===1&&<button className="connection-portal-follow" disabled={!group.rows[0].other} aria-label={`Follow ${group.targetIds[0]}`} title={`${group.targetIds[0]} · ${group.rows[0].other?.title??'Missing element'}`} onClick={()=>reveal(group.targetIds[0])}>↗</button>}
          </div>)}
        </section>)}
        {!model.rows.length&&<p className="muted">No relationships in this snapshot.</p>}
      </div>
      <p className="connection-dock-note">→ outgoing · ← incoming · scroll for all aspects</p>
    </aside>
  </>;
}
