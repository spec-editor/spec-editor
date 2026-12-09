import type {Point} from '../contracts';
export interface Segment {a:Point;b:Point}
export const segments=(points:Point[]):Segment[]=>points.slice(1).map((b,i)=>({a:points[i],b}));
const epsilon=1e-7;
const between=(n:number,a:number,b:number)=>n>=Math.min(a,b)-epsilon&&n<=Math.max(a,b)+epsilon;
export function segmentContact(a:Segment,b:Segment){
  const ah=Math.abs(a.a.y-a.b.y)<epsilon,bh=Math.abs(b.a.y-b.b.y)<epsilon;
  if(ah===bh){const distance=Math.abs(ah?a.a.y-b.a.y:a.a.x-b.a.x),overlap=Math.max(0,Math.min(ah?Math.max(a.a.x,a.b.x):Math.max(a.a.y,a.b.y),ah?Math.max(b.a.x,b.b.x):Math.max(b.a.y,b.b.y))-Math.max(ah?Math.min(a.a.x,a.b.x):Math.min(a.a.y,a.b.y),ah?Math.min(b.a.x,b.b.x):Math.min(b.a.y,b.b.y)));return {overlap:distance<epsilon?overlap:0,near:overlap,distance,crossing:false};}
  const h=ah?a:b,v=ah?b:a;
  return {overlap:0,near:0,distance:Infinity,crossing:between(v.a.x,h.a.x,h.b.x)&&between(h.a.y,v.a.y,v.b.y)};
}
// Counts geometric contacts (including T junctions) separately from node
// obstacle failures. Identical paths are audited once: record aliases are not
// connector congestion. Lengths use the coordinate space supplied by caller.
export function routeQuality(routes:Record<string,Point[]>){
  const unique=[...new Map(Object.values(routes).map(p=>[JSON.stringify(p),p])).values()];
  let overlapLength=0,crossings=0,length=0,bends=0;
  for(let i=0;i<unique.length;i++){const current=segments(unique[i]);bends+=Math.max(0,current.length-1);for(const s of current)length+=Math.abs(s.a.x-s.b.x)+Math.abs(s.a.y-s.b.y);
    for(let j=0;j<i;j++){const contacts=new Set<string>();for(const a of current)for(const b of segments(unique[j])){const contact=segmentContact(a,b);overlapLength+=contact.overlap;if(contact.crossing){const h=a.a.y===a.b.y?a:b,v=a.a.y===a.b.y?b:a;contacts.add(v.a.x.toFixed(6)+':'+h.a.y.toFixed(6));}}crossings+=contacts.size;}
  }
  return {paths:unique.length,overlapLength,crossings,length,bends};
}
