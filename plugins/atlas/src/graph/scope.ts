import type { Frame, PreparedAnnotation, PreparedState } from '../contracts';
import type { Atlas } from '../atlas/model';

export interface ScopeIndex {
  elements:Set<string>;relationships:Set<string>;tiles:Set<string>;counts:Map<string,number>;
}

export function scopeIndex(atlas:Atlas,frame:Pick<Frame,'scope'|'preparedView'>):ScopeIndex|null {
  if(frame.scope.kind==='project'||!frame.preparedView)return null;
  const elements=new Set(frame.preparedView.scope.elementIds),relationships=new Set(frame.preparedView.scope.relationshipIds);
  const tiles=new Set<string>(atlas.roots),members=new Map<string,Set<string>>();
  const include=(tileId:string,elementId:string)=>{
    for(let id:string|null=tileId;id;id=atlas.tiles[id]?.parent??null){
      tiles.add(id);const ids=members.get(id)??new Set<string>();ids.add(elementId);members.set(id,ids);
    }
  };
  // Preserve all visual occurrences, with canonical counts at shared ancestors.
  for(const tile of Object.values(atlas.tiles))if(tile.sourceId&&elements.has(tile.sourceId))include(tile.id,tile.sourceId);
  for(const id of elements){const tile=atlas.elementTiles[id];if(tile)include(tile,id);}
  return {elements,relationships,tiles,counts:new Map([...members].map(([id,ids])=>[id,ids.size]))};
}

export interface LensMark { annotation:PreparedAnnotation;state:PreparedState }
export function lensIndex(frame:Pick<Frame,'preparedView'|'lensId'>):Map<string,LensMark> {
  const lens=frame.preparedView?.lenses.find(l=>l.id===frame.lensId);
  if(!lens)return new Map();
  const states=new Map(lens.states.map(s=>[s.id,s]));
  return new Map(lens.annotations.flatMap(annotation=>{const state=states.get(annotation.stateId);return state?[[annotation.elementId,{annotation,state}] as const]:[];}));
}
