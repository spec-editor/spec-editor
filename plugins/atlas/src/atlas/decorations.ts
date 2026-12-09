import type {Atlas} from './model';
import type {UmlDocument} from '../contracts';
import type {OverlayVisual} from '../embedding/overlays';

export interface TileOverlay {visual:OverlayVisual;markedChildren:number;ids:string[];}
/** Cache canonical membership per spatial tile; occurrences never inflate a
 * parent's count and compartment fields remain canonical elements. */
export function tileMembership(atlas:Atlas,uml:UmlDocument,eligible?:Set<string>){
  const byId=new Map(uml.elements.map(element=>[element.id,element]));
  const memberships=new Map<string,Set<string>>();
  const visit=(id:string):Set<string>=>{
    const tile=atlas.tiles[id],members=new Set<string>();
    if(tile.sourceId){if(!eligible||eligible.has(tile.sourceId))members.add(tile.sourceId);
      for(const property of byId.get(tile.sourceId)?.properties??[])if(!eligible||eligible.has(property.sourceElementId))members.add(property.sourceElementId);
    }
    for(const child of tile.children)for(const member of visit(child))members.add(member);
    memberships.set(id,members);return members;
  };
  for(const id of atlas.roots)visit(id);
  return memberships;
}
export function sumBadges(entries:[string,OverlayVisual][]):string|undefined{
  const badges=entries.flatMap(([,visual])=>visual.badge?[visual.badge]:[]);
  if(!badges.length)return undefined;
  if(badges.length===1)return badges[0];
  const parsed=badges.map(badge=>/^(.*?)(\d+)(\D*)$/.exec(badge));
  if(parsed.every(match=>match&&match[1]===parsed[0]![1]&&match[3]===parsed[0]![3])){
    return parsed[0]![1]+parsed.reduce((sum,match)=>sum+Number(match![2]),0)+parsed[0]![3];
  }
  return `${badges.length} badges`;
}
export function aggregateOverlay(members:Iterable<string>,ownId:string|null,visuals:Map<string,OverlayVisual>,ringRanks:Map<string,number>):TileOverlay|undefined{
  const entries=[...new Set(members)].flatMap(id=>visuals.has(id)?[[id,visuals.get(id)!] as [string,OverlayVisual]]:[]).filter(([,visual])=>visual.ringColor||visual.badge||visual.label);
  if(!entries.length)return undefined;
  const rings=entries.filter(([,visual])=>visual.ringColor).sort(([a],[b])=>(ringRanks.get(b)??-1)-(ringRanks.get(a)??-1)||Number(b===ownId)-Number(a===ownId)||a.localeCompare(b));
  const ring=rings[0]?.[1],direct=ownId?visuals.get(ownId):undefined;
  const children=entries.filter(([id])=>id!==ownId);
  const detail=entries.map(([id,visual])=>`${id}: ${[visual.label,visual.badgeTip??visual.badge].filter(Boolean).join(' · ')||'ring'}`).join('\n');
  return {visual:{...direct,ringColor:ring?.ringColor,ringDashed:ring?.ringDashed,badge:sumBadges(entries),badgeTip:detail,label:children.length?`${children.length} marked ${children.length===1?'descendant':'descendants'}`:direct?.label,sourceId:ring?.sourceId??direct?.sourceId},markedChildren:children.length,ids:entries.map(([id])=>id)};
}
