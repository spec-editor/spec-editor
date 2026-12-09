import type { BpmnDocument, Camera, ErDocument,ErRelationship,UmlDocument, UmlElement, UmlRelationshipKind } from '../contracts';
import type { Atlas, AtlasTile, Bounds } from './model';
import type { ScopeIndex } from '../graph/scope';

export interface VisibleTile { tile: AtlasTile; expanded: boolean; detail: boolean; effectiveZoom: number;scopeCount:number|null;contextOnly:boolean }
export interface VisibleLink { id:string; source:string; target:string; kind:UmlRelationshipKind; label:string; recordIds:string[]; notation?:'bpmn';er?:ErRelationship }
export interface Visibility {
  tiles: VisibleTile[]; links: VisibleLink[]; expanded:Set<string>; detailed:Set<string>;
  visibleElementIds:Set<string>; bundles:number;
}
export function intersects(a: Bounds, b: Bounds) { return a.x <= b.x+b.width && a.x+a.width >= b.x && a.y <= b.y+b.height && a.y+a.height >= b.y; }

export function visibleAtlas(atlas:Atlas, uml:UmlDocument, camera:Camera, viewport:{width:number;height:number}, previous:{expanded:Set<string>;detailed:Set<string>}, selectedId?:string,bpmn?:BpmnDocument,scope?:ScopeIndex|null,er?:ErDocument): Visibility {
  const padding = 100 / camera.zoom;
  const view = {x:-camera.x/camera.zoom-padding,y:-camera.y/camera.zoom-padding,width:viewport.width/camera.zoom+padding*2,height:viewport.height/camera.zoom+padding*2};
  const expanded = new Set<string>(); const detailed = new Set<string>(); const visibleElementIds = new Set<string>();
  const active = new Set<string>(); const tiles:VisibleTile[] = [];
  const occurrences=new Map<string,string[]>();
  const byId = new Map(uml.elements.map(e=>[e.id,e]));
  function visit(id:string, root=false) {
    if(scope&&!scope.tiles.has(id))return;
    const tile=atlas.tiles[id]; if(!root && !intersects(tile.bounds,view)) return;
    const pixelWidth=tile.bounds.width*camera.zoom;
    // @implements REQ-181: an aspect filling most of a canvas narrowed by the docked inspector still opens.
    const threshold = tile.notation==='bpmnProcess'?160:tile.parent === null ? Math.min(520,viewport.width*.8) : tile.viewGroup ? 240 : 280; // @implements REQ-230: a lone ~300 px model container in an opened aspect opens as a frame.
    const eligibleChildren=scope?tile.children.filter(child=>scope.tiles.has(child)):tile.children;
    const canExpand = eligibleChildren.length>0 && pixelWidth >= threshold*(previous.expanded.has(id)? .83 : 1)
      && atlas.tiles[eligibleChildren[0]].bounds.width*camera.zoom >= (tile.notation==='bpmnProcess'?(previous.expanded.has(id)?40:48):tile.parent===null?(previous.expanded.has(id)?30:36):(previous.expanded.has(id)?46:56));
    const detail = pixelWidth >= (previous.detailed.has(id)?190:225);
    if(canExpand) expanded.add(id);
    if(detail) detailed.add(id);
    tiles.push({tile,expanded:canExpand,detail,effectiveZoom:pixelWidth/tile.unitWidth,scopeCount:scope?scope.counts.get(id)??0:null,contextOnly:Boolean(scope&&(!tile.sourceId||!scope.elements.has(tile.sourceId)))}); active.add(id);
    if(tile.sourceId&&(!scope||scope.elements.has(tile.sourceId))){visibleElementIds.add(tile.sourceId);const list=occurrences.get(tile.sourceId)??[];list.push(tile.id);occurrences.set(tile.sourceId,list);}
    if(detail && !canExpand && tile.sourceId) for(const field of byId.get(tile.sourceId)?.properties ?? []) if(!scope||scope.elements.has(field.sourceElementId))visibleElementIds.add(field.sourceElementId);
    if(canExpand) for(const child of tile.children) visit(child);
  }
  for(const id of atlas.roots) visit(id,true);
  function representative(source:string) {
    const occurrence=occurrences.get(source)?.find(id=>intersects(atlas.tiles[id].bounds,view));
    if(occurrence)return occurrence;
    let id=atlas.elementTiles[source];
    while(id && !active.has(id)) id=atlas.tiles[id].parent!;
    // An expanded frame is context, not a substitute endpoint for every
    // off-screen descendant. Collapsed packages still aggregate their links.
    if(id && expanded.has(id) && atlas.tiles[id].sourceId!==source)return undefined;
    return id;
  }
  const bundles = new Map<string,VisibleLink>();
  const erRecords=new Set(er?.relationships.map(r=>r.sourceRecordId)??[]);
  for(const relation of er?.relationships??[]){
    if(scope&&!scope.relationships.has(relation.sourceRecordId))continue;
    const source=atlas.elementTiles[relation.source],target=atlas.elementTiles[relation.target];
    if(!source||!target||!active.has(source)||!active.has(target)||atlas.tiles[source].notation!=='erEntity'||atlas.tiles[target].notation!=='erEntity')continue;
    const key=JSON.stringify(['er',{...relation,sourceRecordId:undefined}]);
    const bundle=bundles.get(key)??{id:key,source,target,kind:'association' as const,label:relation.relationshipType,recordIds:[],er:relation};
    bundle.recordIds.push(relation.sourceRecordId);bundles.set(key,bundle);
  }
  // Process control flow remains context even when its parent or one task is
  // selected. It is independent of the budget/filter for cross-aspect traces.
  const conditions=new Map<string,Set<string>>();
  for(const process of bpmn?.processes??[]){
    if(!expanded.has(atlas.elementTiles[process.id]))continue;
    for(const flow of process.flows){
      if(scope&&!scope.relationships.has(flow.sourceRecordId))continue;
      const source=atlas.elementTiles[flow.source],target=atlas.elementTiles[flow.target];
      if(!active.has(source)||!active.has(target))continue;
      const key=JSON.stringify(['bpmn',process.id,source,target]);
      const bundle=bundles.get(key)??{id:key,source,target,kind:'controlFlow' as const,label:'Sequence flow',recordIds:[],notation:'bpmn' as const};
      if(flow.condition){const labels=conditions.get(key)??new Set<string>();labels.add(flow.condition);conditions.set(key,labels);bundle.label=['Sequence flow',...labels].join(' · ');}
      bundle.recordIds.push(flow.sourceRecordId);bundles.set(key,bundle);
    }
  }
  for(const relation of uml.relationships) {
    if(erRecords.has(relation.sourceRecordId))continue;
    if(er&&byId.get(relation.source)?.aspect==='data_entities'&&byId.get(relation.target)?.aspect==='data_entities')continue;
    if(scope&&!scope.relationships.has(relation.sourceRecordId))continue;
    if(relation.kind==='controlFlow'&&(atlas.tiles[atlas.elementTiles[relation.source]]?.notation==='bpmnTask'||atlas.tiles[atlas.elementTiles[relation.target]]?.notation==='bpmnTask'))continue;
    // The step's own scenario is already its process context. Its membership/
    // refinement traces remain in the dock, avoiding arrows through task labels.
    if(atlas.tiles[atlas.elementTiles[relation.source]]?.processId===relation.target||atlas.tiles[atlas.elementTiles[relation.target]]?.processId===relation.source)continue;
    if(selectedId&&relation.source!==selectedId&&relation.target!==selectedId)continue;
    const source=representative(relation.source), target=representative(relation.target);
    if(!source || !target || (source===target && relation.source!==relation.target)) continue;
    // Nesting carries containment. A diamond would add lifetime semantics.
    if(relation.kind==='containment') continue;
    const s=atlas.tiles[source],t=atlas.tiles[target];
    const originalEndpoints=s.sourceId===relation.source && t.sourceId===relation.target;
    // Focused traces use visible endpoints, never an unrelated package proxy.
    // Off-screen/collapsed endpoints remain available through the connection dock.
    if(selectedId&&(!originalEndpoints||!intersects(s.bounds,view)||!intersects(t.bounds,view)))continue;
    const kind=originalEndpoints ? relation.kind : 'dependency';
    const key=JSON.stringify([source,target,kind,relation.label]);
    const bundle=bundles.get(key) ?? {id:key,source,target,kind,label:relation.label,recordIds:[]};
    bundle.recordIds.push(relation.sourceRecordId);bundles.set(key,bundle);
  }
  const eligible=[...bundles.values()].filter(link=>intersects(atlas.tiles[link.source].bounds,view)||intersects(atlas.tiles[link.target].bounds,view))
    .sort((a,b)=>b.recordIds.length-a.recordIds.length);
  const erLinks=eligible.filter(link=>link.er).sort((a,b)=>Number(b.er!.sourceEndpointId===selectedId||b.er!.targetEndpointId===selectedId)-Number(a.er!.sourceEndpointId===selectedId||a.er!.targetEndpointId===selectedId)).slice(0,240);
  const others=eligible.filter(link=>!link.er);
  const links=[...erLinks,...(selectedId?others:[...others.filter(link=>link.notation==='bpmn'),...others.filter(link=>link.notation!=='bpmn').slice(0,expanded.size?32:12)])];
  return {tiles,links,expanded,detailed,visibleElementIds,bundles:bundles.size};
}

export function umlTitle(element:UmlElement) {
  if(element.kind==='interface') return '«interface»';
  if(element.stereotype) return `«${element.stereotype}»`;
  if(['component','artifact','activity'].includes(element.kind)) return `«${element.kind}»`;
  return '';
}
