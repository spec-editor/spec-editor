import type {ErDocument,ErRelationship,Point} from '../contracts';
import type {AtlasTile,Bounds} from '../atlas/model';
import {orthogonalRoute,simplify,crossesInterior} from '../layout/orthogonal';
import {segments,segmentContact} from '../layout/route-quality';
import {erWidth} from './er';

type Side='left'|'right'|'top'|'bottom';
const sides:Side[]=['left','right','top','bottom'];
const center=(r:Bounds)=>({x:r.x+r.width/2,y:r.y+r.height/2});
export function routeEr(document:ErDocument|undefined,tiles:Record<string,AtlasTile>,elementTiles:Record<string,string>){
  const erRoutes:Record<string,Point[]>={};let erRouteFailures=0;
  const entities=new Map(document?.entities.map(e=>[e.id,e])??[]),obstacles=Object.values(tiles).filter(t=>t.notation==='erEntity').map(t=>t.bounds);
  const grouped=new Map<string,ErRelationship[]>();
  for(const record of document?.relationships??[]){const key=JSON.stringify({...record,sourceRecordId:undefined}),records=grouped.get(key)??[];records.push(record);grouped.set(key,records);}
  const groups=[...grouped.values()].filter(([r])=>tiles[elementTiles[r.source]]&&tiles[elementTiles[r.target]]).sort(([a],[b])=>a.sourceRecordId.localeCompare(b.sourceRecordId));
  const representatives=groups.slice(0,240),paths=new Map<string,Point[]>();
  // Port ordering uses all incident records, including reciprocal references.
  // Distinct connectors get distinct boundary ports; field references retain
  // their declared row and exact source endpoint identity.
  const ports=new Map<string,Point>();
  function port(r:ErRelationship,source:boolean,side:Side){
    const key=r.sourceRecordId+':'+source+':'+side,cached=ports.get(key);if(cached)return cached;
    const id=source?r.source:r.target,endpoint=source?r.sourceEndpointId:r.targetEndpointId,rect=tiles[elementTiles[id]].bounds,scale=rect.width/erWidth;
    const horizontal=side==='left'||side==='right',row=entities.get(id)?.fields.findIndex(f=>f.id===endpoint)??-1;
    const incident=representatives.flatMap(([edge])=>[...(edge.source===id?[{r:edge,source:true,other:edge.target}]:[]),...(edge.target===id?[{r:edge,source:false,other:edge.source}]:[])])
      .sort((a,b)=>{const ca=center(tiles[elementTiles[a.other]].bounds),cb=center(tiles[elementTiles[b.other]].bounds);return (horizontal?ca.y-cb.y:ca.x-cb.x)||a.r.sourceRecordId.localeCompare(b.r.sourceRecordId)||Number(a.source)-Number(b.source);});
    const index=incident.findIndex(e=>e.r===r&&e.source===source),fraction=.2+.6*(index+.5)/incident.length;
    const point=horizontal?{x:rect.x+(side==='right'?rect.width:0),y:rect.y+(row>=0?(112+row*32)*scale:rect.height*fraction)}:{x:rect.x+rect.width*fraction,y:rect.y+(side==='bottom'?rect.height:0)};
    ports.set(key,point);return point;
  }
  function facing(a:Bounds,b:Bounds):Side{const ca=center(a),cb=center(b),dx=cb.x-ca.x,dy=cb.y-ca.y;return Math.abs(dx)/(a.width+b.width)>Math.abs(dy)/(a.height+b.height)?dx>=0?'right':'left':dy>=0?'bottom':'top';}
  const outward=(p:Point,side:Side,distance:number)=>({x:p.x+(side==='left'?-distance:side==='right'?distance:0),y:p.y+(side==='top'?-distance:side==='bottom'?distance:0)});
  const ordered=[...representatives].sort(([a],[b])=>{const distance=(r:ErRelationship)=>{const ac=center(tiles[elementTiles[r.source]].bounds),bc=center(tiles[elementTiles[r.target]].bounds);return Math.abs(ac.x-bc.x)+Math.abs(ac.y-bc.y);};return distance(a)-distance(b)||a.sourceRecordId.localeCompare(b.sourceRecordId);});
  // Greedy routing followed by one bounded rip-up/reroute pass. Existing
  // connectors contribute crossing, shared-path and proximity penalties.
  for(let pass=0;pass<(representatives.length>16?1:2);pass++)for(const [r] of ordered){
    const a=tiles[elementTiles[r.source]].bounds,b=tiles[elementTiles[r.target]].bounds,scale=Math.min(a.width,b.width)/erWidth,gap=18*scale,clearance=30*scale,exit=clearance+gap;
    const fieldSource=entities.get(r.source)?.fields.some(f=>f.id===r.sourceEndpointId),fieldTarget=entities.get(r.target)?.fields.some(f=>f.id===r.targetEndpointId);
    const preferred:[Side,Side]=[facing(a,b),facing(b,a)];
    const choices:[Side,Side][]=[preferred];
    // Alternative boundary sides let cyclic/diagonal associations route around
    // the cluster instead of repeatedly crossing its central channel.
    for(const s of sides)for(const t of sides){if(fieldSource&&s!=='left'&&s!=='right'||fieldTarget&&t!=='left'&&t!=='right')continue;if(!choices.some(([x,y])=>s===x&&t===y))choices.push([s,t]);}
    const middle={x:(center(a).x+center(b).x)/2,y:(center(a).y+center(b).y)/2};
    const occupied=[...paths].filter(([id])=>id!==r.sourceRecordId).flatMap(([,points])=>segments(points)).sort((s,t)=>{
      const distance=(segment:typeof s)=>Math.abs((segment.a.x+segment.b.x)/2-middle.x)+Math.abs((segment.a.y+segment.b.y)/2-middle.y);
      return distance(s)-distance(t);
    }).slice(0,96);
    let best=paths.get(r.sourceRecordId),bestScore=Infinity;
    const score=(points:Point[])=>{let cost=Math.max(0,points.length-2)*gap;for(const segment of segments(points)){cost+=Math.abs(segment.a.x-segment.b.x)+Math.abs(segment.a.y-segment.b.y);for(const other of occupied){const contact=segmentContact(segment,other);cost+=contact.overlap*100+(contact.crossing?gap*160:0)+(contact.distance<gap*.95?contact.near*8:0);}}return cost;};
    if(best)bestScore=score(best);
    // Dense windows use fewer side candidates; the route budget remains explicit.
    for(const [s,t] of choices.slice(0,representatives.length>40?2:representatives.length>16?4:16)){
      if(fieldSource&&s!=='left'&&s!=='right'||fieldTarget&&t!=='left'&&t!=='right')continue;
      const start=port(r,true,s),end=port(r,false,t);
      const route=orthogonalRoute(outward(start,s,exit),outward(end,t,exit),obstacles,clearance,{segments:occupied,gap});
      const points=route?simplify([start,...route,end]):null;
      if(!points||points.some((p,i)=>i>0&&obstacles.some(rect=>crossesInterior(points[i-1],p,rect))))continue;
      const value=score(points);if(value<bestScore){best=points;bestScore=value;}
    }
    if(best)paths.set(r.sourceRecordId,best);
  }
  for(const records of groups){const path=paths.get(records[0].sourceRecordId);if(path)for(const r of records)erRoutes[r.sourceRecordId]=path;else erRouteFailures++;}
  return {erRoutes,erRouteFailures};
}
