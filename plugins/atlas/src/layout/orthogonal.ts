import type {Point} from '../contracts';
import {segmentContact,type Segment} from './route-quality';
export interface Rectangle extends Point {width:number;height:number}
const inside=(p:Point,r:Rectangle)=>p.x>r.x+.0000001&&p.x<r.x+r.width-.0000001&&p.y>r.y+.0000001&&p.y<r.y+r.height-.0000001;
export function crossesInterior(a:Point,b:Point,r:Rectangle){
  if(a.x===b.x)return a.x>r.x+.0000001&&a.x<r.x+r.width-.0000001&&Math.max(a.y,b.y)>r.y+.0000001&&Math.min(a.y,b.y)<r.y+r.height-.0000001;
  return a.y>r.y+.0000001&&a.y<r.y+r.height-.0000001&&Math.max(a.x,b.x)>r.x+.0000001&&Math.min(a.x,b.x)<r.x+r.width-.0000001;
}
// Rectilinear visibility grid + A*. Called once by the atlas worker, never by
// zoom/selection. A bounded obstacle set prevents a dense aspect monopolizing
// the worker; failed routes are explicitly reported by the caller.
export function orthogonalRoute(start:Point,end:Point,obstacles:Rectangle[],clearance:number,congestion?:{segments:Segment[];gap:number}):Point[]|null{
  const middle={x:(start.x+end.x)/2,y:(start.y+end.y)/2};
  const rectangles=[...obstacles].sort((a,b)=>Math.abs(a.x+a.width/2-middle.x)+Math.abs(a.y+a.height/2-middle.y)-Math.abs(b.x+b.width/2-middle.x)-Math.abs(b.y+b.height/2-middle.y)).slice(0,48)
    .map(r=>({x:r.x-clearance,y:r.y-clearance,width:r.width+clearance*2,height:r.height+clearance*2}));
  const occupied=congestion?.segments??[],gap=congestion?.gap??0;
  // Add neighboring lanes around occupied routes. A crossing penalty alone
  // cannot separate paths when the visibility grid offers no alternate lane.
  const lanes=occupied.slice(0,160);
  const xs=[...new Set([start.x,end.x,...lanes.filter(s=>s.a.x===s.b.x).flatMap(s=>[s.a.x-gap,s.a.x+gap]),...rectangles.flatMap(r=>[r.x,r.x+r.width])])].sort((a,b)=>a-b),ys=[...new Set([start.y,end.y,...lanes.filter(s=>s.a.y===s.b.y).flatMap(s=>[s.a.y-gap,s.a.y+gap]),...rectangles.flatMap(r=>[r.y,r.y+r.height])])].sort((a,b)=>a-b);
  const width=xs.length,point=(id:number)=>({x:xs[id%width],y:ys[Math.floor(id/width)]});
  const first=ys.indexOf(start.y)*width+xs.indexOf(start.x),last=ys.indexOf(end.y)*width+xs.indexOf(end.x);
  const distances=new Map<number,number>(),previous=new Map<number,number>();
  type Entry={state:number;cost:number;priority:number};const heap:Entry[]=[];
  function push(entry:Entry){heap.push(entry);let i=heap.length-1;while(i){const parent=(i-1)>>1;if(heap[parent].priority<=entry.priority)break;heap[i]=heap[parent];i=parent;}heap[i]=entry;}
  function pop(){const entry=heap[0],tail=heap.pop()!;if(heap.length){let i=0;while(i*2+1<heap.length){let child=i*2+1;if(child+1<heap.length&&heap[child+1].priority<heap[child].priority)child++;if(heap[child].priority>=tail.priority)break;heap[i]=heap[child];i=child;}heap[i]=tail;}return entry;}
  const firstState=first*3;distances.set(firstState,0);push({state:firstState,cost:0,priority:0});
  const blocked=new Map<string,boolean>(),penalties=new Map<string,number>();
  let expansions=0;
  while(heap.length){const current=pop();if(current.cost!==distances.get(current.state))continue;
    if(++expansions>12000)return null;
    const id=Math.floor(current.state/3),direction=current.state%3,a=point(id);
    if(id===last){const route:Point[]=[];let cursor:number|undefined=current.state;while(cursor!==undefined){route.push(point(Math.floor(cursor/3)));cursor=previous.get(cursor);}return simplify(route.reverse());}
    const x=id%width,y=Math.floor(id/width);
    for(const [nextId,nextDirection] of [[x>0?id-1:-1,1],[x+1<width?id+1:-1,1],[y>0?id-width:-1,2],[y+1<ys.length?id+width:-1,2]]){
      if(nextId<0)continue;const b=point(nextId),key=id<nextId?id+':'+nextId:nextId+':'+id;
      if(!blocked.has(key))blocked.set(key,rectangles.some(r=>inside(b,r)||crossesInterior(a,b,r)));
      if(blocked.get(key))continue;
      if(!penalties.has(key)){let penalty=0;for(const segment of occupied){const contact=segmentContact({a,b},segment);penalty+=contact.crossing?gap*80:contact.overlap*40+(contact.distance<gap*.95?contact.near*8:0);}penalties.set(key,penalty);}
      const cost=current.cost+(penalties.get(key)??0)+Math.abs(a.x-b.x)+Math.abs(a.y-b.y)+(direction&&direction!==nextDirection?clearance*2:0),state=nextId*3+nextDirection;
      if(cost>=(distances.get(state)??Infinity))continue;
      distances.set(state,cost);previous.set(state,current.state);push({state,cost,priority:cost+Math.abs(b.x-end.x)+Math.abs(b.y-end.y)});
    }
  }
  return null;
}
export function simplify(points:Point[]){return points.filter((p,i)=>!i||i===points.length-1||!(points[i-1].x===p.x&&p.x===points[i+1].x||points[i-1].y===p.y&&p.y===points[i+1].y));}
