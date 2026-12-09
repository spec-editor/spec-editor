import type {BpmnDocument,BpmnSequenceFlow,Point} from '../contracts';
import type {AtlasTile,Bounds} from '../atlas/model';
import {orthogonalRoute,simplify,crossesInterior} from '../layout/orthogonal';
import {segments,segmentContact} from '../layout/route-quality';
type Side='top'|'bottom'|'left'|'right';
const center=(r:Bounds)=>({x:r.x+r.width/2,y:r.y+r.height/2});
// Route after spatial reconciliation/pins, so a new branch never routes through
// a task's former layout position. Record aliases share one endpoint-pair path.
export function routeBpmn(document:BpmnDocument|undefined,tiles:Record<string,AtlasTile>,elementTiles:Record<string,string>){
  const bpmnRoutes:Record<string,Point[]>={};let bpmnRouteFailures=0;
  for(const process of document?.processes??[]){
    const frame=tiles[elementTiles[process.id]]?.bounds;if(!frame)continue;
    const grouped=new Map<string,BpmnSequenceFlow[]>();
    for(const flow of process.flows){if(!tiles[elementTiles[flow.source]]||!tiles[elementTiles[flow.target]])continue;const key=JSON.stringify([flow.source,flow.target]),group=grouped.get(key)??[];group.push(flow);grouped.set(key,group);}
    const groups=[...grouped.values()].sort(([a],[b])=>a.source.localeCompare(b.source)||a.target.localeCompare(b.target)),flows=groups.map(g=>g[0]);
    const obstacles=process.tasks.flatMap(t=>tiles[elementTiles[t.id]]?[tiles[elementTiles[t.id]].bounds]:[]),paths=new Map<string,Point[]>();
    const scale=Math.min(...obstacles.map(r=>r.width/360));if(!Number.isFinite(scale)||scale<=0)continue;
    const gap=10*scale,clearance=12*scale,exit=clearance+gap;
    const rect=(id:string)=>tiles[elementTiles[id]].bounds;
    const port=(flow:BpmnSequenceFlow,source:boolean,side:Side)=>{
      const id=source?flow.source:flow.target,r=rect(id),horizontal=side==='top'||side==='bottom';
      const incident=flows.flatMap(f=>[...(f.source===id?[{f,source:true,other:f.target}]:[]),...(f.target===id?[{f,source:false,other:f.source}]:[])])
        .filter(e=>!horizontal||e.source===source)
        .sort((a,b)=>{const ca=center(rect(a.other)),cb=center(rect(b.other));return (horizontal?ca.x-cb.x:ca.y-cb.y)||a.f.sourceRecordId.localeCompare(b.f.sourceRecordId)||Number(a.source)-Number(b.source);});
      const index=incident.findIndex(e=>e.f===flow&&e.source===source),fraction=.2+.6*(index+.5)/incident.length;
      return horizontal?{x:r.x+r.width*fraction,y:r.y+(side==='bottom'?r.height:0)}:{x:r.x+(side==='right'?r.width:0),y:r.y+r.height*fraction};
    };
    const outward=(p:Point,side:Side)=>({x:p.x+(side==='left'?-exit:side==='right'?exit:0),y:p.y+(side==='top'?-exit:side==='bottom'?exit:0)});
    const ordered=[...flows].sort((a,b)=>{const distance=(f:BpmnSequenceFlow)=>{const x=center(rect(f.source)),y=center(rect(f.target));return Math.abs(x.x-y.x)+Math.abs(x.y-y.y);};return distance(a)-distance(b)||a.sourceRecordId.localeCompare(b.sourceRecordId);});
    for(let pass=0;pass<2;pass++)for(const flow of ordered){
      const a=rect(flow.source),b=rect(flow.target),forward=b.y>=a.y+a.height;
      const sides:[Side,Side][]=forward?[['bottom','top'],['right','left'],['left','right'],['right','right'],['left','left']]:[['right','right'],['left','left'],['bottom','top'],['right','left'],['left','right']];
      const occupied=[...paths].filter(([id])=>id!==flow.sourceRecordId).flatMap(([,p])=>segments(p));
      const score=(points:Point[])=>{let cost=Math.max(0,points.length-2)*gap;for(const s of segments(points)){cost+=Math.abs(s.a.x-s.b.x)+Math.abs(s.a.y-s.b.y);for(const other of occupied){const c=segmentContact(s,other);cost+=c.overlap*1000+(c.crossing?gap*160:0);}}return cost;};
      let best=paths.get(flow.sourceRecordId),bestScore=best?score(best):Infinity;
      for(const [s,t] of sides){const start=port(flow,true,s),end=port(flow,false,t),middle=orthogonalRoute(outward(start,s),outward(end,t),obstacles,clearance,{segments:occupied,gap});if(!middle)continue;
        const points=simplify([start,...middle,end]);
        if(points.some((p,i)=>i>0&&obstacles.some(r=>crossesInterior(points[i-1],p,r))))continue;
        const outside=points.some(p=>p.x<frame.x||p.y<frame.y||p.x>frame.x+frame.width||p.y>frame.y+frame.height);
        const value=score(points)+(outside?frame.width*100:0);if(value<bestScore){best=points;bestScore=value;}
      }
      if(best)paths.set(flow.sourceRecordId,best);
    }
    for(const records of groups){const path=paths.get(records[0].sourceRecordId);if(path)for(const r of records)bpmnRoutes[r.sourceRecordId]=path;else bpmnRouteFailures++;}
  }
  return {bpmnRoutes,bpmnRouteFailures};
}
