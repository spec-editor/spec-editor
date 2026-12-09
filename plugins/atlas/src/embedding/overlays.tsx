import {useCallback,useEffect,useMemo,useState,type ReactNode} from 'react';

// Structural copy of Spec Editor shell/types.ts. Keep the public contract
// unchanged: Cycle hooks can be handed over without an Atlas adapter.
export interface OverlayVisual {ringColor?:string;ringDashed?:boolean;badge?:string;badgeTip?:string;label?:string;sourceId?:string;}
export interface DiagramOverlayGraphModel {nodes:Array<{id:string}>;edges:Array<{id:string;source:string;target:string}>;}
export interface DiagramOverlayProps {model:DiagramOverlayGraphModel;selectedId:string|null;onSelect:(id:string)=>void;}
export interface DiagramOverlayResult {visuals?:Map<string,OverlayVisual>;toolbar?:ReactNode;inspector?:ReactNode;}
export interface DiagramOverlay {id:string;useDiagramOverlay:(props:DiagramOverlayProps)=>DiagramOverlayResult;}
export const noOverlays:readonly DiagramOverlay[]=[];

export function mergeOverlays(overlays:readonly DiagramOverlay[],results:Record<string,DiagramOverlayResult|undefined>){
  const visuals=new Map<string,OverlayVisual>(),ringRanks=new Map<string,number>();
  overlays.forEach((overlay,rank)=>{for(const [id,visual] of results[overlay.id]?.visuals??[]){
    visuals.set(id,{...visuals.get(id),...visual,sourceId:visual.sourceId??overlay.id});
    if(visual.ringColor!==undefined)ringRanks.set(id,rank);
  }});
  return {visuals,ringRanks};
}
function OverlayRunner({overlay,props,report}:{overlay:DiagramOverlay;props:DiagramOverlayProps;report:(overlay:DiagramOverlay,result:DiagramOverlayResult)=>void}){
  const result=overlay.useDiagramOverlay(props);
  useEffect(()=>{report(overlay,result);},[overlay,result,report]);
  return null;
}
export function useAtlasOverlays(overlays:readonly DiagramOverlay[],props:DiagramOverlayProps){
  const [results,setResults]=useState<Record<string,{owner:DiagramOverlay;result:DiagramOverlayResult}>>({});
  const report=useCallback((owner:DiagramOverlay,result:DiagramOverlayResult)=>setResults(previous=>previous[owner.id]?.owner===owner&&previous[owner.id]?.result===result?previous:{...previous,[owner.id]:{owner,result}}),[]);
  const active=useMemo(()=>Object.fromEntries(overlays.map(overlay=>[overlay.id,results[overlay.id]?.owner===overlay?results[overlay.id].result:undefined])),[overlays,results]);
  const merged=useMemo(()=>mergeOverlays(overlays,active),[overlays,active]);
  const slots=(slot:'toolbar'|'inspector')=>overlays.flatMap(overlay=>active[overlay.id]?.[slot]?[{id:overlay.id,node:active[overlay.id]![slot]}]:[]);
  return {...merged,runners:overlays.map(overlay=><OverlayRunner key={overlay.id} overlay={overlay} props={props} report={report}/>),toolbar:slots('toolbar'),inspector:slots('inspector')};
}

export function OverlaySlots({nodes,kind}:{nodes:{id:string;node:ReactNode}[];kind:'toolbar'|'inspector'}){
  return nodes.length?<div className={'atlas-overlay-'+kind} aria-label={'Plugin overlay '+kind}>{nodes.map(({id,node})=><div key={id} data-overlay-slot={id}>{node}</div>)}</div>:null;
}
