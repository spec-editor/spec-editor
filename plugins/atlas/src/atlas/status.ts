export const lifecycleStatuses=['draft','reviewed','confirmed','blocked','deprecated'] as const;
export const lightStatusColors:Record<string,string>={draft:'#8a5a00',reviewed:'#235fa4',confirmed:'#267044',blocked:'#b02f3c',deprecated:'#626c78',other:'#626c78'};
export const darkStatusColors:Record<string,string>={draft:'#f0bd55',reviewed:'#7eb9fa',confirmed:'#74d49a',blocked:'#ff939d',deprecated:'#b7c1ce',other:'#b7c1ce'};
export type Rgb=[number,number,number];
export function parseRgb(color:string):Rgb{
  if(/^#[\da-f]{6}$/i.test(color))return [1,3,5].map(index=>parseInt(color.slice(index,index+2),16)) as Rgb;
  const numbers=color.match(/[\d.]+/g);return numbers&&numbers.length>=3?numbers.slice(0,3).map(Number) as Rgb:[255,255,255];
}
function luminance(color:Rgb){return color.map(value=>{const n=value/255;return n<=.04045?n/12.92:((n+.055)/1.055)**2.4;}).reduce((sum,value,index)=>sum+value*[.2126,.7152,.0722][index],0);}
export function contrast(a:Rgb,b:Rgb){const x=luminance(a),y=luminance(b);return (Math.max(x,y)+.05)/(Math.min(x,y)+.05);}
/** Preserve host hue where possible; adapt low-contrast tokens. 4.5:1 leaves
 * margin for the decorative 8% status wash behind the opaque stripe. */
export function statusColor(candidate:string,background:string):string{
  const color=parseRgb(candidate),bg=parseRgb(background);
  const toward:Rgb=contrast([0,0,0],bg)>contrast([255,255,255],bg)?[0,0,0]:[255,255,255];
  let result=color;
  for(let amount=0;contrast(result,bg)<4.5&&amount<=100;amount++)result=color.map((value,index)=>Math.round(value+(toward[index]-value)*amount/100)) as Rgb;
  return `rgb(${result.join(', ')})`;
}
export function statusCounts(ids:Iterable<string>,statuses:Map<string,string>){
  const counts=new Map<string,number>();for(const id of new Set(ids)){const status=statuses.get(id);if(status)counts.set(status,(counts.get(status)??0)+1);}return counts;
}
export function dominantStatus(counts:Map<string,number>){return [...counts].sort(([a,x],[b,y])=>y-x||a.localeCompare(b))[0]?.[0];}
