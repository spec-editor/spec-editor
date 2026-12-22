import type {Point} from '../contracts';
import {segmentContact,type Segment} from './route-quality';
export interface Rectangle extends Point {width:number;height:number}
const EPS=.0000001;
export function crossesInterior(a:Point,b:Point,r:Rectangle){
  if(a.x===b.x)return a.x>r.x+EPS&&a.x<r.x+r.width-EPS&&Math.max(a.y,b.y)>r.y+EPS&&Math.min(a.y,b.y)<r.y+r.height-EPS;
  return a.y>r.y+EPS&&a.y<r.y+r.height-EPS&&Math.max(a.x,b.x)>r.x+EPS&&Math.min(a.x,b.x)<r.x+r.width-EPS;
}
// Rectilinear visibility grid + A*. Called once by the atlas worker, never by
// zoom/selection. A bounded obstacle set prevents a dense aspect monopolizing
// the worker; failed routes are explicitly reported by the caller.
export function orthogonalRoute(start:Point,end:Point,obstacles:Rectangle[],clearance:number,congestion?:{segments:Segment[];gap:number}):Point[]|null{
  const middleX=(start.x+end.x)/2,middleY=(start.y+end.y)/2;
  const rectangles=[...obstacles].sort((a,b)=>Math.abs(a.x+a.width/2-middleX)+Math.abs(a.y+a.height/2-middleY)-Math.abs(b.x+b.width/2-middleX)-Math.abs(b.y+b.height/2-middleY)).slice(0,48)
    .map(r=>({x:r.x-clearance,y:r.y-clearance,width:r.width+clearance*2,height:r.height+clearance*2}));
  const occupied=congestion?.segments??[],gap=congestion?.gap??0,gapNear=gap*.95,turnCost=clearance*2;
  const occupiedLen=occupied.length;
  // Add neighboring lanes around occupied routes. A crossing penalty alone
  // cannot separate paths when the visibility grid offers no alternate lane.
  const lanes=occupied.slice(0,160);
  const xs=[...new Set([start.x,end.x,...lanes.filter(s=>s.a.x===s.b.x).flatMap(s=>[s.a.x-gap,s.a.x+gap]),...rectangles.flatMap(r=>[r.x,r.x+r.width])])].sort((a,b)=>a-b);
  const ys=[...new Set([start.y,end.y,...lanes.filter(s=>s.a.y===s.b.y).flatMap(s=>[s.a.y-gap,s.a.y+gap]),...rectangles.flatMap(r=>[r.y,r.y+r.height])])].sort((a,b)=>a-b);
  const width=xs.length,height=ys.length,totalNodes=width*height,totalStates=totalNodes*3;
  const first=ys.indexOf(start.y)*width+xs.indexOf(start.x),last=ys.indexOf(end.y)*width+xs.indexOf(end.x);
  const endX=end.x,endY=end.y;
  const rectCount=rectangles.length;
  const rx1=new Float64Array(rectCount),ry1=new Float64Array(rectCount),rx2=new Float64Array(rectCount),ry2=new Float64Array(rectCount);
  for(let i=0;i<rectCount;i++){const r=rectangles[i];rx1[i]=r.x+EPS;ry1[i]=r.y+EPS;rx2[i]=r.x+r.width-EPS;ry2[i]=r.y+r.height-EPS;}
  const distances=new Float64Array(totalStates).fill(Infinity);
  const previous=new Int32Array(totalStates).fill(-1);
  const blocked=new Uint8Array(totalNodes*2);
  const penalties=new Float64Array(totalNodes*2).fill(-1);
  const heapState:number[]=[],heapCost:number[]=[],heapPrio:number[]=[];
  let heapLen=0;
  function push(state:number,cost:number,priority:number){
    let i=heapLen++;
    while(i>0){const parent=(i-1)>>1;if(heapPrio[parent]<=priority)break;heapState[i]=heapState[parent];heapCost[i]=heapCost[parent];heapPrio[i]=heapPrio[parent];i=parent;}
    heapState[i]=state;heapCost[i]=cost;heapPrio[i]=priority;
  }
  const firstState=first*3;distances[firstState]=0;push(firstState,0,0);
  let expansions=0;
  let ax=0,ay=0,id=0,direction=0,curCost=0,curState=0;
  function step(nextId:number,nextDirection:number,bx:number,by:number,horizontal:boolean){
    const edgeIdx=(horizontal?0:totalNodes)+(id<nextId?id:nextId);
    let b=blocked[edgeIdx];
    if(b===0){
      let isBlocked=false;
      if(horizontal){
        const maxX=ax>bx?ax:bx,minX=ax<bx?ax:bx;
        for(let i=0;i<rectCount;i++){
          if((bx>rx1[i]&&bx<rx2[i]&&by>ry1[i]&&by<ry2[i])||(ay>ry1[i]&&ay<ry2[i]&&maxX>rx1[i]&&minX<rx2[i])){isBlocked=true;break;}
        }
      }else{
        const maxY=ay>by?ay:by,minY=ay<by?ay:by;
        for(let i=0;i<rectCount;i++){
          if((bx>rx1[i]&&bx<rx2[i]&&by>ry1[i]&&by<ry2[i])||(ax>rx1[i]&&ax<rx2[i]&&maxY>ry1[i]&&minY<ry2[i])){isBlocked=true;break;}
        }
      }
      b=isBlocked?2:1;blocked[edgeIdx]=b;
    }
    if(b===2)return;
    let penalty=0;
    if(occupiedLen>0){
      penalty=penalties[edgeIdx];
      if(penalty<0){
        penalty=0;
        const seg={a:{x:ax,y:ay},b:{x:bx,y:by}};
        for(let i=0;i<occupiedLen;i++){const contact=segmentContact(seg,occupied[i]);penalty+=contact.crossing?gap*80:contact.overlap*40+(contact.distance<gapNear?contact.near*8:0);}
        penalties[edgeIdx]=penalty;
      }
    }
    const cost=curCost+penalty+(ax>bx?ax-bx:bx-ax)+(ay>by?ay-by:by-ay)+(direction&&direction!==nextDirection?turnCost:0);
    const state=nextId*3+nextDirection;
    if(cost>=distances[state])return;
    distances[state]=cost;previous[state]=curState;
    push(state,cost,cost+(bx>endX?bx-endX:endX-bx)+(by>endY?by-endY:endY-by));
  }
  while(heapLen>0){
    curState=heapState[0];curCost=heapCost[0];
    heapLen--;
    if(heapLen>0){
      const ts=heapState[heapLen],tc=heapCost[heapLen],tp=heapPrio[heapLen];
      let i=0;
      while(i*2+1<heapLen){let child=i*2+1;if(child+1<heapLen&&heapPrio[child+1]<heapPrio[child])child++;if(heapPrio[child]>=tp)break;heapState[i]=heapState[child];heapCost[i]=heapCost[child];heapPrio[i]=heapPrio[child];i=child;}
      heapState[i]=ts;heapCost[i]=tc;heapPrio[i]=tp;
    }
    if(curCost!==distances[curState])continue;
    if(++expansions>12000)return null;
    id=(curState/3)|0;direction=curState%3;
    if(id===last){
      const route:Point[]=[];
      let cursor=curState;
      while(cursor!==-1){const nid=(cursor/3)|0;route.push({x:xs[nid%width],y:ys[(nid/width)|0]});cursor=previous[cursor];}
      return simplify(route.reverse());
    }
    const x=id%width,y=(id/width)|0;
    ax=xs[x];ay=ys[y];
    if(x>0)step(id-1,1,xs[x-1],ay,true);
    if(x+1<width)step(id+1,1,xs[x+1],ay,true);
    if(y>0)step(id-width,2,ax,ys[y-1],false);
    if(y+1<height)step(id+width,2,ax,ys[y+1],false);
  }
  return null;
}
export function simplify(points:Point[]){return points.filter((p,i)=>!i||i===points.length-1||!(points[i-1].x===p.x&&p.x===points[i+1].x||points[i-1].y===p.y&&p.y===points[i+1].y));}
