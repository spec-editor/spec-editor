import type { Aspect, BpmnDocument, ErDocument, CodeLocation, UmlElement, UmlKind, Point } from '../contracts';
import {routeBpmn} from '../projections/bpmn-routes';
import { layoutProcess } from '../projections/bpmn';
import {layoutEr,erWidth,erHeight} from '../projections/er';
import {routeEr} from '../projections/er-routes';
import {reconcileTiles} from './reconcile';
import {routeQuality} from '../layout/route-quality';

export interface Bounds extends Point { width: number; height: number }
export interface AtlasTile {
  id: string; sourceId: string | null; aspect: string; name: string; kind: UmlKind;
  parent: string | null; children: string[]; depth: number; count: number; viewGroup: boolean;
  bounds: Bounds; unitWidth: number; unitHeight: number;
  groupKind?: 'directory' | 'file' | 'category' | 'package'; filePath?: string;
  codeLocation?: CodeLocation; primary?: boolean;
  codeAvailability?: CodeLocation['availability'];
  notation?:'bpmnProcess'|'bpmnTask'|'erEntity'; status?:string; processId?:string; diagramNote?:string;
}
export interface Atlas {
  sourceRevision?:string;baseBounds?:Record<string,Bounds>; tiles: Record<string, AtlasTile>; roots: string[]; elementTiles: Record<string, string>; bounds: Bounds;erRoutes?:Record<string,Point[]>;erRouteFailures?:number;
  bpmnRoutes?:Record<string,Point[]>;bpmnRouteFailures?:number;
  erAssociationCounts?:Record<string,number>;
  erRegions?:{id:'connected'|'unassociated';bounds:Bounds;entityIds:string[]}[];
  erRouteQuality?:ReturnType<typeof routeQuality>;
}
export interface AtlasRequest { sourceRevision?:string;generic?:boolean;previous?:Atlas|null; pins?:Record<string,Point>; jobId: number; aspects: Aspect[]; elements: UmlElement[]; relationships?:{source:string;target:string}[]; bpmn?:BpmnDocument; er?:ErDocument; viewport: { width: number; height: number } }
export interface AtlasResult { jobId: number; atlas: Atlas; durationMs: number }

export function buildAtlas(data: AtlasRequest): Atlas {
  const tiles: Record<string, AtlasTile> = {};
  const elementTiles: Record<string, string> = {};
  const elements = new Map(data.elements.map(e => [e.id, e]));
  const erEntities=new Map(data.er?.entities.map(e=>[e.id,e])??[]);
  const erLayout=data.er&&erEntities.size?layoutEr(data.er):null;
  const processes=new Map((data.bpmn?.processes??[]).filter(p=>p.tasks.length).map(p=>[p.id,p]));
  const processLayouts=new Map([...processes].map(([id,process])=>[id,layoutProcess(process)]));
  const tasks=new Map([...processes.values()].flatMap(p=>p.tasks.map(t=>[t.id,{...t,processId:p.id}] as const)));
  for(const [id,task] of tasks){const element=elements.get(id);if(element)elements.set(id,{...element,parent:task.processId});}
  const children = new Map<string, string[]>();
  const byAspect = new Map<string, UmlElement[]>();
  for (const e of elements.values()) {
    if (e.kind !== 'property') {
      let aspectList = byAspect.get(e.aspect);
      if (!aspectList) { aspectList = []; byAspect.set(e.aspect, aspectList); }
      aspectList.push(e);
    }
    if (e.parent && e.kind !== 'property') {
      let list = children.get(e.parent);
      if (!list) { list = []; children.set(e.parent, list); }
      list.push(e.id);
    }
  }
  const relNeighbors = new Map<string, string[]>();
  for (const r of data.relationships ?? []) {
    if (r.source === r.target) continue;
    let list = relNeighbors.get(r.source);
    if (!list) { list = []; relNeighbors.set(r.source, list); }
    list.push(r.target);
  }
  const GROUP_THRESHOLD = 20;
  /**
   * Nested UML packages for an opened module frame with more than 20 direct components: by common code folder, then by dependency cluster named after the largest member; 20 or fewer stay a flat grid.
   * @implements REQ-413
   * @implements REQ-414
   */
  function groupComponents(ids: string[], parent: string, depth: number, aspect: string): string[] {
    if (aspect !== 'modules' || ids.length <= GROUP_THRESHOLD) return addMembers(ids, parent, depth, aspect);
    const folder = (id: string) => { const loc = elements.get(id)?.codeLocations.find(l => l.availability === 'present') ?? elements.get(id)?.codeLocations[0]; return loc ? loc.path.split('/').slice(0, -1) : []; };
    const makePackage = (key: string, name: string, members: string[], build: (pkg: string, d: number) => string[]): string => {
      const id = `@package:${parent}:${key}`;
      const group: AtlasTile = { id, sourceId: null, aspect, name, kind: 'package', parent, children: [], depth, count: 0, viewGroup: true, groupKind: 'package',
        bounds: { x: 0, y: 0, width: 0, height: 0 }, unitWidth: 280, unitHeight: 180 };
      tiles[id] = group;
      group.children = build(id, depth + 1);
      group.count = group.children.reduce((sum, child) => sum + tiles[child].count, 0);
      return id;
    };
    const byFolder = (members: string[], level: number, owner: string, d: number): string[] | null => {
      const paths = new Map(members.map(id => [id, folder(id)] as const));
      const withFolder = members.filter(id => paths.get(id)!.length > level);
      let at = level;
      while (withFolder.length && withFolder.every(id => paths.get(id)!.length > at + 1 && paths.get(id)![at] === paths.get(withFolder[0])![at])) at++;
      const groups = new Map<string, string[]>();
      for (const id of withFolder) { const key = paths.get(id)![at]; let list = groups.get(key); if (!list) { list = []; groups.set(key, list); } list.push(id); }
      if (groups.size < 2) return null;
      const withFolderSet = new Set(withFolder);
      const loose = members.filter(id => !withFolderSet.has(id));
      const result = [...groups].map(([key, list]) => makePackage(`dir:${[...paths.get(list[0])!.slice(0, at + 1)].join('/')}`, key, list,
        (pkg, nested) => list.length > GROUP_THRESHOLD ? (byFolder(list, at + 1, pkg, nested) ?? addMembers(list, pkg, nested, aspect)) : addMembers(list, pkg, nested, aspect)));
      return [...result, ...(loose.length ? byCluster(loose, owner, d) : [])];
    };
    const byCluster = (members: string[], owner: string, d: number): string[] => {
      const set = new Set(members), root = new Map<string, string>(members.map(id => [id, id])), degree = new Map<string, number>(members.map(id => [id, 0]));
      const find = (id: string): string => { while (root.get(id) !== id) { root.set(id, root.get(root.get(id)!)!); id = root.get(id)!; } return id; };
      for (const u of members) {
        const targets = relNeighbors.get(u);
        if (!targets) continue;
        for (const v of targets) if (set.has(v)) {
          root.set(find(u), find(v)); degree.set(u, degree.get(u)! + 1); degree.set(v, degree.get(v)! + 1);
        }
      }
      const clusters = new Map<string, string[]>();
      for (const id of members) { const key = find(id); let list = clusters.get(key); if (!list) { list = []; clusters.set(key, list); } list.push(id); }
      if (clusters.size === 1) return addMembers(members, owner, d, aspect);
      const out: string[] = [], singles: string[] = [];
      for (const list of clusters.values()) {
        if (list.length < 2) { singles.push(...list); continue; }
        const largest = [...list].sort((a, b) => degree.get(b)! - degree.get(a)! || a.localeCompare(b))[0];
        out.push(makePackage(`cluster:${largest}`, elements.get(largest)!.name, list, (pkg, nested) => addMembers(list, pkg, nested, aspect)));
      }
      return [...out, ...addMembers(singles, owner, d, aspect)];
    };
    return byFolder(ids, 0, parent, depth) ?? byCluster(ids, parent, depth);
  }
  /** @implements REQ-184 — up to 200 members are shown directly; larger packages are grouped by id range labelled with the member count. */
  function addMembers(ids: string[], parent: string, depth: number, aspect: string): string[] {
    if (ids.length <= 200) return ids.map(id => addElement(id, parent, depth));
    const bucketSize = Math.ceil(ids.length / Math.min(12, Math.ceil(ids.length / 20)));
    const groups: string[] = [];
    for (let start = 0; start < ids.length; start += bucketSize) {
      const members = ids.slice(start, start + bucketSize);
      const id = `@view:${parent}:${members[0]}`;
      const group: AtlasTile = { id, sourceId:null, aspect, name:`${members[0]} … ${members.at(-1)} (${members.length})`, kind:'package', parent, children:[], depth,
        count:0, viewGroup:true, bounds:{x:0,y:0,width:0,height:0},unitWidth:280,unitHeight:180 };
      tiles[id] = group;
      group.children = addMembers(members, id, depth + 1, aspect);
      group.count = group.children.reduce((sum, child) => sum + tiles[child].count, 0);
      groups.push(id);
    }
    return groups;
  }
  function addElement(id: string, parent: string, depth: number, codeLocation?:CodeLocation): string {
    const e = elements.get(id)!;
    const tileId=elementTiles[id] ? `@occurrence:${JSON.stringify([codeLocation?.path,id])}` : id;
    const rows = e.properties.length + Math.min(e.operations.length, 20);
    const process=processes.get(id), processLayout=processLayouts.get(id),task=tasks.get(id);
    const tile: AtlasTile = { id:tileId, sourceId:id, aspect:e.aspect, name:e.name, kind:e.kind, parent, children:[], depth,
      count:1 + e.properties.length, viewGroup:false, bounds:{x:0,y:0,width:0,height:0},unitWidth:280,
      codeLocation,primary:!elementTiles[id],
      unitHeight: e.kind === 'action' || e.kind === 'useCase' ? 125 : Math.max(175, 130 + rows * 23) };
    if(process&&processLayout){
      tile.notation='bpmnProcess';tile.unitWidth=processLayout.width;tile.unitHeight=processLayout.height;
      tile.diagramNote=`${process.tasks.length} tasks · ${process.flows.length} sequence-flow records${process.diagnostics.length?' · '+process.diagnostics.map(d=>d.message).join(' · '):''}`;
    }
    if(task){tile.notation='bpmnTask';tile.status=task.status;tile.processId=task.processId;tile.unitWidth=360;tile.unitHeight=150;}
    const entity=erEntities.get(id);
    if(entity){tile.notation='erEntity';tile.unitWidth=erWidth;tile.unitHeight=erHeight(entity.fields.length);tile.status=entity.status;}
    tiles[tileId] = tile; elementTiles[id] ??= tileId;
    for (const field of e.properties) elementTiles[field.sourceElementId] ??= tileId;
    // Implementation uses file-location references. Logical parent links remain
    // in the UML/canonical documents and the connection browser.
    tile.children = !data.generic&&e.aspect==='implementation'||entity ? [] : process ? (children.get(id)??[]).map(child=>addElement(child,tileId,depth+1)) : groupComponents(children.get(id) ?? [], tileId, depth + 1, e.aspect);
    tile.count += tile.children.reduce((sum, child) => sum + tiles[child].count, 0);
    return tileId;
  }
  function implementationMembers(parent:string, depth:number):string[] {
    type Directory={directories:Map<string,Directory>;files:Map<string,{id:string;location:CodeLocation}[]>};
    const tree=():Directory=>({directories:new Map(),files:new Map()});
    const root=tree();const categories=new Map<string,string[]>();
    for(const e of data.elements.filter(e=>e.aspect==='implementation'&&e.kind!=='property')){
      if(e.codeLocations.length){
        const paths=new Set<string>();
        for(const location of e.codeLocations){
          if(paths.has(location.path))continue;paths.add(location.path);
          const parts=location.path.split('/');const filename=parts.pop()!;let directory=root;
          for(const part of parts){if(!directory.directories.has(part))directory.directories.set(part,tree());directory=directory.directories.get(part)!;}
          const list=directory.files.get(filename)??[];list.push({id:e.id,location});directory.files.set(filename,list);
        }
      }else{
        const category=e.stereotype==='spec::changeRequest'?'Change requests':e.kind==='node'||e.stereotype==='spec::deploymentRecord'?'Runtime & deployment':e.stereotype==='spec::testCase'?'Tests without a code location':'Code without a declared location';
        const members=categories.get(category)??[];members.push(e.id);categories.set(category,members);
      }
    }
    function group(id:string,name:string,owner:string,level:number,kind:'directory'|'file'|'category',path?:string):AtlasTile{
      const tile:AtlasTile={id,sourceId:null,aspect:'implementation',name,kind:kind==='file'?'artifact':'package',parent:owner,children:[],depth:level,count:0,viewGroup:true,groupKind:kind,filePath:path,
        bounds:{x:0,y:0,width:0,height:0},unitWidth:280,unitHeight:kind==='category'?220:180};tiles[id]=tile;return tile;
    }
    function folder(directory:Directory,owner:string,level:number,prefix:string):string[]{
      const members:string[]=[];
      for(const [name,child] of [...directory.directories].sort(([a],[b])=>a.localeCompare(b))){
        const path=prefix?prefix+'/'+name:name;
        const tile=group('@directory:implementation:'+path,name+'/',owner,level,'directory',path);
        tile.children=folder(child,tile.id,level+1,path);tile.count=tile.children.reduce((sum,id)=>sum+tiles[id].count,0);members.push(tile.id);
      }
      for(const [name,references] of [...directory.files].sort(([a],[b])=>a.localeCompare(b))){
        const path=prefix?prefix+'/'+name:name;
        const tile=group('@file:implementation:'+path,name,owner,level,'file',path);
        tile.codeAvailability=references[0].location.availability;
        tile.children=references.map(ref=>addElement(ref.id,tile.id,level+1,ref.location));
        tile.count=tile.children.reduce((sum,id)=>sum+tiles[id].count,0);members.push(tile.id);
      }
      return members;
    }
    const members=folder(root,parent,depth,'');
    for(const [name,ids] of categories){
      const tile=group('@implementation:'+name,name,parent,depth,'category');
      tile.children=addMembers(ids,tile.id,depth+1,'implementation');tile.count=ids.length;members.push(tile.id);
    }
    return members;
  }
  const roots = data.aspects.map(a => {
    const id = `@aspect:${a.id}`;
    const tile: AtlasTile = { id, sourceId:null, aspect:a.id, name:a.title, kind:'package', parent:null, children:[], depth:0,count:a.elementCount,viewGroup:false,
      bounds:{x:0,y:0,width:420,height:300},unitWidth:340,unitHeight:243 };
    tiles[id] = tile;
    const members = (byAspect.get(a.id) ?? []).filter(e => (a.id==='data_entities'&&erLayout||!e.parent || !elements.has(e.parent))).map(e => e.id);
    tile.children = !data.generic&&a.id==='implementation' ? implementationMembers(id,1) : addMembers(members, id, 1, a.id);
    return id;
  });
  function placeChildren(id: string) {
    const tile = tiles[id]; if (!tile.children.length) return;
    const processLayout=processLayouts.get(tile.sourceId??'');
    if(tile.notation==='bpmnProcess'&&processLayout){
      const scale=tile.bounds.width/tile.unitWidth;
      for(const childId of tile.children){
        const child=tiles[childId],point=processLayout.positions[child.sourceId??''];
        if(!point)continue;
        child.bounds={x:tile.bounds.x+(point.x+20)*scale,y:tile.bounds.y+(point.y+200)*scale,width:processLayout.taskWidth*scale,height:processLayout.taskHeight*scale};
        placeChildren(childId);
      }
      return;
    }
    const area = { x:tile.bounds.x + tile.bounds.width * .05, y:tile.bounds.y + tile.bounds.height * .24, width:tile.bounds.width * .9,height:tile.bounds.height * .71 };
    if(tile.id==='@aspect:data_entities'&&erLayout&&!tile.children.some(id=>tiles[id].viewGroup)){
      area.y=tile.bounds.y+tile.bounds.height*.14;area.height=tile.bounds.height*.8;
      const extras=tile.children.filter(id=>!erEntities.has(tiles[id].sourceId??''));
      const totalHeight=erLayout.height+(extras.length?200:0),scale=Math.min(area.width/erLayout.width,area.height/totalHeight);
      const offsetX=area.x+(area.width-erLayout.width*scale)/2;
      tile.children.forEach((id,i)=>{const child=tiles[id],point=erLayout.positions[child.sourceId??'']??{x:(i%4)*350,y:erLayout.height+30};child.bounds={x:offsetX+point.x*scale,y:area.y+point.y*scale,width:child.unitWidth*scale,height:child.unitHeight*scale};});
      return;
    }
    const gap = Math.min(area.width, area.height) * .035;
    const columns = Math.max(1, Math.ceil(Math.sqrt(tile.children.length * area.width / area.height / 1.5)));
    const rows = Math.ceil(tile.children.length / columns);
    const cellWidth = (area.width - (columns - 1) * gap) / columns;
    const cellHeight = (area.height - (rows - 1) * gap) / rows;
    tile.children.forEach((childId, i) => {
      const child = tiles[childId];
      const scale = Math.min(cellWidth / child.unitWidth, cellHeight / child.unitHeight);
      const width = child.unitWidth * scale; const height = child.unitHeight * scale;
      child.bounds = {x:area.x + (i % columns) * (cellWidth + gap) + (cellWidth - width) / 2,
        y:area.y + Math.floor(i / columns) * (cellHeight + gap) + (cellHeight - height) / 2,width,height};
      placeChildren(childId);
    });
  }
  const columns = Math.max(1, Math.round(Math.sqrt(roots.length * data.viewport.width / Math.max(1, data.viewport.height) * 380 / 500)));
  roots.forEach((id, i) => { tiles[id].bounds = {x:(i % columns) * 500,y:Math.floor(i / columns) * 440,width:420,height:300}; placeChildren(id); });
  const bounds = {x:0,y:0,width:Math.min(columns, roots.length) * 500 - 80,height:Math.ceil(roots.length / columns) * 440 - 140};
  if(data.previous)reconcileTiles(tiles,roots,data.previous);
  const baseBounds=Object.fromEntries(Object.entries(tiles).map(([id,tile])=>[id,{...tile.bounds}]));
  function translate(id:string,dx:number,dy:number){const tile=tiles[id];tile.bounds={...tile.bounds,x:tile.bounds.x+dx,y:tile.bounds.y+dy};for(const child of tile.children)translate(child,dx,dy);}
  for(const tile of Object.values(tiles).sort((a,b)=>a.depth-b.depth)){const pin=tile.sourceId?data.pins?.[tile.sourceId]:null;if(pin&&Number.isFinite(pin.x)&&Number.isFinite(pin.y))translate(tile.id,pin.x-tile.bounds.x,pin.y-tile.bounds.y);}
  const {bpmnRoutes,bpmnRouteFailures}=routeBpmn(data.bpmn,tiles,elementTiles);
  const {erRoutes,erRouteFailures}=routeEr(data.er,tiles,elementTiles);
  const erAssociationCounts:Record<string,number>={};
  for(const entity of data.er?.entities??[])erAssociationCounts[entity.id]=0;
  for(const r of data.er?.relationships??[]){erAssociationCounts[r.source]++;if(r.source!==r.target)erAssociationCounts[r.target]++;}
  const erRegions:NonNullable<Atlas['erRegions']>=[];
  if(erLayout&&!tiles['@aspect:data_entities']?.children.some(id=>tiles[id].viewGroup))for(const id of ['connected','unassociated'] as const){
    const entityIds=[...erEntities.keys()].filter(key=>id==='connected'?erAssociationCounts[key]>0:erAssociationCounts[key]===0);
    if(!entityIds.length)continue;
    const rectangles=entityIds.map(key=>tiles[elementTiles[key]].bounds),padding=rectangles[0].width/erWidth*40;
    const x=Math.min(...rectangles.map(r=>r.x))-padding,y=Math.min(...rectangles.map(r=>r.y))-padding;
    erRegions.push({id,entityIds,bounds:{x,y,width:Math.max(...rectangles.map(r=>r.x+r.width))+padding-x,height:Math.max(...rectangles.map(r=>r.y+r.height))+padding-y}});
  }
  let minX = bounds.x, minY = bounds.y, maxX = bounds.x + bounds.width, maxY = bounds.y + bounds.height;
  for (const t of Object.values(tiles)) {
    const b = t.bounds;
    if (b.x < minX) minX = b.x;
    if (b.y < minY) minY = b.y;
    if (b.x + b.width > maxX) maxX = b.x + b.width;
    if (b.y + b.height > maxY) maxY = b.y + b.height;
  }
  const extents = { x: minX, y: minY, width: maxX - minX, height: maxY - minY };
  return {sourceRevision:data.sourceRevision,baseBounds,tiles,roots,elementTiles,bounds:extents,bpmnRoutes,bpmnRouteFailures,erRoutes,erRouteFailures,erAssociationCounts,erRegions,erRouteQuality:routeQuality(erRoutes)};
}
