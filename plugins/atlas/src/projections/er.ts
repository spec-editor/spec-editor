import type {ErDocument,Point} from '../contracts';
import {Layout} from 'webcola';
import {layoutPositions} from '../layout/dagre';

export const erWidth=320;
export const erHeight=(fields:number)=>Math.max(170,136+fields*32);
// Associations are undirected placement constraints. Reciprocal/parallel source
// records must not become extra forces or artificial dependency ranks. Geometry
// is deterministic and calculated once per capture, independently of the camera.
export function layoutEr(document:ErDocument){
  const byId=new Map(document.entities.map(e=>[e.id,e])),adjacency=new Map(document.entities.map(e=>[e.id,new Set<string>()]));
  for(const r of document.relationships){if(r.source===r.target)continue;adjacency.get(r.source)?.add(r.target);adjacency.get(r.target)?.add(r.source);}
  const visited=new Set<string>(),isolated:string[]=[];
  const components:{ids:string[];positions:Record<string,Point>;width:number;height:number}[]=[];
  for(const entity of [...document.entities].sort((a,b)=>a.id.localeCompare(b.id))){
    if(visited.has(entity.id))continue;
    const ids:string[]=[],queue=[entity.id];
    while(queue.length){const id=queue.pop()!;if(visited.has(id))continue;visited.add(id);ids.push(id);queue.push(...(adjacency.get(id)??[]));}
    ids.sort();const members=new Set(ids),pairs=new Map<string,{source:string;target:string}>();
    for(const r of document.relationships)if(members.has(r.source)&&members.has(r.target)&&r.source!==r.target){const [source,target]=[r.source,r.target].sort();pairs.set(source+'|'+target,{source,target});}
    if(ids.length===1&&!document.relationships.some(r=>r.source===ids[0]||r.target===ids[0])){isolated.push(ids[0]);continue;}
    let positions:Record<string,Point>={};
    // Stress minimization is bounded; larger components keep the existing
    // layered fallback until a hierarchical ER layout is introduced.
    if(ids.length<=80){
      const nodes=ids.map((id,i)=>({x:Math.cos(i*2*Math.PI/ids.length)*650,y:Math.sin(i*2*Math.PI/ids.length)*650,width:erWidth+160,height:erHeight(byId.get(id)!.fields.length)+160}));
      const links=[...pairs.values()].sort((a,b)=>a.source.localeCompare(b.source)||a.target.localeCompare(b.target)).map(r=>({source:ids.indexOf(r.source),target:ids.indexOf(r.target)}));
      new Layout().nodes(nodes).links(links).handleDisconnected(false).avoidOverlaps(true).linkDistance(620).convergenceThreshold(.01).start(30,0,80,0,false,false);
      const minX=Math.min(...nodes.map(n=>n.x-erWidth/2)),minY=Math.min(...nodes.map((n,i)=>n.y-erHeight(byId.get(ids[i])!.fields.length)/2));
      nodes.forEach((n,i)=>{positions[ids[i]]={x:n.x-erWidth/2-minX+100,y:n.y-erHeight(byId.get(ids[i])!.fields.length)/2-minY+100};});
    }else positions=layoutPositions({jobId:0,direction:'LR',nodes:ids.map(id=>({id,width:erWidth,height:erHeight(byId.get(id)!.fields.length)})),edges:[...pairs.values()].map((r,i)=>({id:String(i),...r}))}).positions;
    components.push({ids,positions,width:Math.max(...ids.map(id=>positions[id].x+erWidth))+100,height:Math.max(...ids.map(id=>positions[id].y+erHeight(byId.get(id)!.fields.length)))+100});
  }
  components.sort((a,b)=>b.width*b.height-a.width*a.height||a.ids[0].localeCompare(b.ids[0]));
  const rowWidth=Math.max(erWidth,...components.map(c=>c.width),Math.sqrt(components.reduce((n,c)=>n+(c.width+80)*(c.height+80),0))*1.4);
  let x=0,y=0,rowHeight=0,width=0;const positions:Record<string,Point>={};
  for(const c of components){if(x&&x+c.width>rowWidth){x=0;y+=rowHeight+80;rowHeight=0;}for(const id of c.ids)positions[id]={x:x+c.positions[id].x,y:y+c.positions[id].y};x+=c.width+80;rowHeight=Math.max(rowHeight,c.height);width=Math.max(width,x-80);}
  let height=components.length?y+rowHeight:0;
  // Keep unassociated entities in a separate, stable shelf. Do not mix them
  // into routing corridors or manufacture domain links from knowledge traces.
  if(isolated.length){
    const candidates=([false,true] as const).flatMap(beside=>Array.from({length:Math.min(6,isolated.length)},(_,i)=>{
      const columns=i+1,shelf:Record<string,Point>={};let top=60;
      for(let offset=0;offset<isolated.length;offset+=columns){let row=0;for(const [column,id] of isolated.slice(offset,offset+columns).entries()){shelf[id]={x:40+column*(erWidth+80),y:top};row=Math.max(row,erHeight(byId.get(id)!.fields.length));}top+=row+80;}
      const shelfWidth=columns*(erWidth+80),shelfHeight=top,dx=beside&&width?width+100:0,dy=!beside&&height?height+100:0;
      const w=Math.max(width,dx+shelfWidth),h=Math.max(height,dy+shelfHeight);
      return {shelf,dx,dy,w,h,score:Math.sqrt(w*h)*(1+Math.abs(Math.log(w/h/1.45))*.6)};
    })).sort((a,b)=>a.score-b.score);
    const best=candidates[0];for(const id of isolated)positions[id]={x:best.shelf[id].x+best.dx,y:best.shelf[id].y+best.dy};width=best.w;height=best.h;
  }
  return {positions,width:Math.max(erWidth,width),height:Math.max(150,height),isolated};
}
