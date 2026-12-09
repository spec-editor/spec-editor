import {hostColor} from '../embedding/palette';
import {canvasGeometry} from '../renderers/geometry';
import type { Camera, Selection, UmlDocument,ErDocument } from '../contracts';
import type { Atlas } from './model';
import type { Visibility } from './visibility';
import type { UmlCanvasNode } from '../renderers/UmlNode';
import type { UmlCanvasEdge } from '../renderers/UmlEdge';
import type { LensMark, ScopeIndex } from '../graph/scope';
import type {selectionReferences} from '../graph/investigations';
import {placeGraphLabels} from '../layout/graph-labels';
import {umlPath} from '../renderers/uml-path';
import {placeErLabels} from '../layout/er-labels';

const colors=[hostColor('#087f8c'),hostColor('#5867b4'),hostColor('#a45b3a'),hostColor('#8660a0'),hostColor('#3e7e60'),hostColor('#9a752d'),hostColor('#4c7390'),hostColor('#8a6170'),hostColor('#577869')];
export function renderScene(atlas:Atlas,uml:UmlDocument,visible:Visibility,camera:Camera,selection:Selection,open:(id:string)=>void,selectMember:(id:string)=>void,inspectLinks:(ids:string[])=>void,scope?:ScopeIndex|null,lens:Map<string,LensMark>=new Map(),references?:ReturnType<typeof selectionReferences>,er?:ErDocument,dataNotation:'crowFoot'|'uml'='crowFoot',viewport?:{width:number;height:number}) {
  const byId=new Map(uml.elements.map(e=>[e.id,e]));
  const erEntities=new Map(er?.entities.map(e=>[e.id,e])??[]);
  const selectedIds=new Set(references?.elementIds??[]);
  const nodes:UmlCanvasNode[]=visible.tiles.map(({tile,expanded,detail,effectiveZoom,scopeCount,contextOnly})=>({
    id:tile.id,type:'uml',position:{x:tile.bounds.x,y:tile.bounds.y},...canvasGeometry(tile.bounds),
    zIndex:tile.depth*2,
    selected:tile.sourceId!==null&&selectedIds.has(tile.sourceId)||(selection?.kind==='element'?selection.id===tile.sourceId:selection?.kind==='coveragePair'?selection.sourceId===tile.sourceId||selection.targetId===tile.sourceId:selection?.kind==='links'?selection.anchorId===tile.sourceId:selection?.kind==='aspect'?tile.parent===null&&selection.id===tile.aspect:selection?.kind==='group'?selection.id===tile.id:false),
    style:{width:tile.bounds.width,height:tile.bounds.height,pointerEvents:expanded?'none':'auto'},
    data:{tile,element:tile.sourceId?byId.get(tile.sourceId)??null:null,erEntity:tile.sourceId?erEntities.get(tile.sourceId):undefined,erAssociationCount:tile.sourceId?atlas.erAssociationCounts?.[tile.sourceId]:undefined,erRegions:tile.id==='@aspect:data_entities'?atlas.erRegions:undefined,dataNotation,expanded,detail,effectiveZoom,scopeCount,contextOnly,eligibleElements:scope?.elements,lensMark:tile.sourceId?lens.get(tile.sourceId):undefined,lens,selectedIds,color:colors[Math.max(0,atlas.roots.findIndex(id=>atlas.tiles[id].aspect===tile.aspect))%colors.length],selection,open:()=>open(tile.id),selectMember},
  }));
  const selectedRecords=new Set(references?.relationshipIds??(selection?.kind==='links'?selection.ids:[]));
  const pairs=new Map<string,string[]>();for(const link of visible.links.filter(l=>l.er)){const key=[link.source,link.target].sort().join('|'),siblings=pairs.get(key)??[];siblings.push(link.id);pairs.set(key,siblings);}
  const detailTiles=new Set(visible.tiles.filter(t=>t.detail).map(t=>t.tile.id));
  const fieldRow=(entity:string,id:string,tile:string)=>detailTiles.has(tile)?erEntities.get(entity)?.fields.filter(f=>!scope||scope.elements.has(f.id)).findIndex(f=>f.id===id):undefined;
  const compact=(link:Visibility['links'][number])=>Math.min(atlas.tiles[link.source].bounds.width,atlas.tiles[link.target].bounds.width)*camera.zoom<180;
  const labels=placeErLabels(visible.links.filter(l=>l.er&&atlas.erRoutes?.[l.recordIds[0]]).map(link=>({id:link.id,points:atlas.erRoutes![link.recordIds[0]],width:(compact(link)?28:Math.max(28,link.label.length*6+14+(link.recordIds.length>1?24:0)))/camera.zoom,height:28/camera.zoom})),visible.tiles.filter(t=>t.tile.notation==='erEntity').map(t=>t.tile.bounds),2/camera.zoom);
  const bpmnLabels=placeErLabels(visible.links.filter(l=>l.notation==='bpmn'&&atlas.bpmnRoutes?.[l.recordIds[0]]).map(link=>({id:link.id,points:atlas.bpmnRoutes![link.recordIds[0]],width:Math.max(90,(link.label.length+ (link.recordIds.length>1?12:0))*6+14)/camera.zoom,height:24/camera.zoom})),visible.tiles.filter(t=>t.tile.notation==='bpmnTask').map(t=>t.tile.bounds),2/camera.zoom);
  const graphLinks=visible.links.filter(link=>!link.er&&link.notation!=='bpmn');
  const graphPaths=new Map(graphLinks.map(link=>[link.id,umlPath(atlas.tiles[link.source].bounds,atlas.tiles[link.target].bounds)]));
  const graphLabels=placeGraphLabels(graphLinks.map(link=>({id:link.id,points:graphPaths.get(link.id)!.points,width:(link.label.length*6+14+(link.recordIds.length>1?(String(link.recordIds.length).length+11)*6:0))/camera.zoom,height:(selection?.kind==='element'||selection?.kind==='links'?32:20)/camera.zoom})),visible.tiles.filter(t=>!t.expanded).map(t=>{
    const b=t.tile.bounds,tab=18*b.width/t.tile.unitWidth;return t.tile.kind==='package'?{...b,y:b.y-tab,height:b.height+tab}:b;
  }),4/camera.zoom,viewport?{x:-camera.x/camera.zoom,y:-camera.y/camera.zoom,width:viewport.width/camera.zoom,height:viewport.height/camera.zoom}:undefined);
  const graphLabelAnchors=new Map([...graphLabels].map(([id,label])=>[id,graphPaths.get(id)!.points.reduce((best,p)=>Math.hypot(p.x-label.x,p.y-label.y)<Math.hypot(best.x-label.x,best.y-label.y)?p:best)]));
  const edges:UmlCanvasEdge[]=visible.links.map(link=>({id:link.id,type:'uml',source:link.source,target:link.target,selected:link.recordIds.some(id=>selectedRecords.has(id)),
    label:`${link.label}${link.recordIds.length>1?` · ${link.recordIds.length} records`:''}`,
    zIndex:link.notation==='bpmn'||link.er?atlas.tiles[link.source].depth*2+1:0,
    data:{relationshipIds:link.recordIds,kind:link.kind,notation:link.notation,er:link.er,dataNotation,
      route:link.er?atlas.erRoutes?.[link.recordIds[0]]:link.notation==='bpmn'?atlas.bpmnRoutes?.[link.recordIds[0]]:undefined,
      labelPoint:link.notation==='bpmn'?bpmnLabels.get(link.id):link.er?labels.get(link.id):graphLabels.get(link.id),
      labelAnchor:graphLabelAnchors.get(link.id),
      labelHidden:link.notation==='bpmn'?Boolean(atlas.bpmnRoutes?.[link.recordIds[0]]&&!bpmnLabels.has(link.id)):link.er?Boolean(atlas.erRoutes?.[link.recordIds[0]]&&!labels.has(link.id)):!graphLabels.has(link.id),
      sourceFieldRow:link.er?fieldRow(link.er.source,link.er.sourceEndpointId,link.source):undefined,targetFieldRow:link.er?fieldRow(link.er.target,link.er.targetEndpointId,link.target):undefined,
      offset:link.er?((pairs.get([link.source,link.target].sort().join('|'))!.indexOf(link.id))-(pairs.get([link.source,link.target].sort().join('|'))!.length-1)/2)*12/camera.zoom:undefined,
      compactLabel:link.er?compact(link):undefined,
      from:atlas.tiles[link.source].bounds,to:atlas.tiles[link.target].bounds,zoom:camera.zoom,interactive:link.notation==='bpmn'||Boolean(link.er)||selection?.kind==='element'||(selection?.kind==='links'&&Boolean(selection.anchorId)),inspect:()=>inspectLinks(link.recordIds)},
  }));
  return {nodes,edges};
}
