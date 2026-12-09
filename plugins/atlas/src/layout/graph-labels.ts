import type {Point} from '../contracts';
import type {Rectangle} from './orthogonal';
import type {LabelRequest} from './er-labels';
const overlaps=(a:Rectangle,b:Rectangle)=>a.x<b.x+b.width-1e-7&&a.x+a.width>b.x+1e-7&&a.y<b.y+b.height-1e-7&&a.y+a.height>b.y+1e-7;
/** Screen-sized labels use free gutters rather than disappearing underneath
 * packages. A displaced label retains a leader to its actual connector. */
export function placeGraphLabels(requests:LabelRequest[],obstacles:Rectangle[],gap:number,boundary?:Rectangle){
  const occupied:Rectangle[]=[],positions=new Map<string,Point>();
  for(const request of requests){
    const middle=request.points[Math.floor(request.points.length/2)];if(!middle)continue;
    const half=request.height/2+gap;
    const candidates=[...request.points,...obstacles.flatMap(box=>[
      ...[box.x+request.width/2,box.x+box.width/2,box.x+box.width-request.width/2].flatMap(x=>[
        {x,y:box.y-half},{x,y:box.y+box.height+half},
      ]),
      ...[box.y+half,box.y+box.height/2,box.y+box.height-half].flatMap(y=>[
        {x:box.x-request.width/2-gap,y},{x:box.x+box.width+request.width/2+gap,y},
      ]),
    ])].sort((a,b)=>Math.hypot(a.x-middle.x,a.y-middle.y)-Math.hypot(b.x-middle.x,b.y-middle.y));
    for(const p of candidates){
      const box={x:p.x-request.width/2-gap,y:p.y-request.height/2-gap,width:request.width+gap*2,height:request.height+gap*2};
      if(boundary&&(box.x<boundary.x||box.y<boundary.y||box.x+box.width>boundary.x+boundary.width||box.y+box.height>boundary.y+boundary.height))continue;
      if(obstacles.some(r=>overlaps(box,r))||occupied.some(r=>overlaps(box,r)))continue;
      positions.set(request.id,p);occupied.push(box);break;
    }
  }
  return positions;
}
