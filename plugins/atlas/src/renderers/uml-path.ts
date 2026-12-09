import type {Bounds} from '../atlas/model';
import type {Point} from '../contracts';
/** Shared connector geometry keeps label anchors on the rendered curve. */
export function umlPath(a:Bounds,b:Bounds){
  let start={x:a.x+a.width,y:a.y+a.height/2},end={x:b.x,y:b.y+b.height/2};
  let c1:Point,c2:Point;
  if(a===b||(a.x===b.x&&a.y===b.y)){
    start={x:a.x+a.width,y:a.y+a.height*.35};end={x:a.x+a.width,y:a.y+a.height*.65};
    c1={x:start.x+a.width*.45,y:start.y-a.height*.3};c2={x:end.x+a.width*.45,y:end.y+a.height*.3};
  }else if(Math.abs(a.x-b.x)>Math.abs(a.y-b.y)){
    if(a.x>b.x){start.x=a.x;end.x=b.x+b.width;}
    const middle=(start.x+end.x)/2;c1={x:middle,y:start.y};c2={x:middle,y:end.y};
  }else{
    start={x:a.x+a.width/2,y:a.y+(a.y<b.y?a.height:0)};end={x:b.x+b.width/2,y:b.y+(a.y<b.y?0:b.height)};
    const middle=(start.y+end.y)/2;c1={x:start.x,y:middle};c2={x:end.x,y:middle};
  }
  const points=Array.from({length:17},(_,i)=>{const t=i/16,u=1-t;return {x:u**3*start.x+3*u*u*t*c1.x+3*u*t*t*c2.x+t**3*end.x,y:u**3*start.y+3*u*u*t*c1.y+3*u*t*t*c2.y+t**3*end.y};});
  return {start,end,points,path:`M${start.x},${start.y} C${c1.x},${c1.y} ${c2.x},${c2.y} ${end.x},${end.y}`};
}
