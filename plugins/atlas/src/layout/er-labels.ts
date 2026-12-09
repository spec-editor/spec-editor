import type {Point} from '../contracts';
import type {Rectangle} from './orthogonal';
export interface LabelRequest {id:string;points:Point[];width:number;height:number}
const overlaps=(a:Rectangle,b:Rectangle)=>a.x<b.x+b.width&&a.x+a.width>b.x&&a.y<b.y+b.height&&a.y+a.height>b.y;
// Labels can adapt to screen size without moving entities or connector routes.
// Crowded labels defer to the path/connection inspector until zoom makes room.
export function placeErLabels(requests:LabelRequest[],obstacles:Rectangle[],gap:number){
  const occupied:Rectangle[]=[],positions=new Map<string,Point>();
  const ordered=[...requests].sort((a,b)=>a.points.reduce((n,p,i)=>n+(i?Math.abs(p.x-a.points[i-1].x)+Math.abs(p.y-a.points[i-1].y):0),0)-b.points.reduce((n,p,i)=>n+(i?Math.abs(p.x-b.points[i-1].x)+Math.abs(p.y-b.points[i-1].y):0),0));
  for(const request of ordered){
    const segments=request.points.slice(1).map((b,i)=>({a:request.points[i],b,length:Math.abs(b.x-request.points[i].x)+Math.abs(b.y-request.points[i].y)})).sort((a,b)=>b.length-a.length);
    let found=false;
    for(const segment of segments){
      for(const fraction of [.5,.25,.75,.125,.875,.375,.625]){
        const p={x:segment.a.x+(segment.b.x-segment.a.x)*fraction,y:segment.a.y+(segment.b.y-segment.a.y)*fraction};
        const box={x:p.x-request.width/2-gap,y:p.y-request.height/2-gap,width:request.width+gap*2,height:request.height+gap*2};
        if(obstacles.some(r=>overlaps(box,r))||occupied.some(r=>overlaps(box,r)))continue;
        positions.set(request.id,p);occupied.push(box);found=true;break;
      }if(found)break;
    }
  }
  return positions;
}
