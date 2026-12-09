import {it,expect} from 'vitest';
import {contrast,parseRgb,statusColor,statusCounts,lightStatusColors,darkStatusColors} from './status';
it('adapts host tokens to both surfaces without losing status entries',()=>{
  for(const background of ['#ffffff','#172630'])for(const color of [...Object.values(lightStatusColors),...Object.values(darkStatusColors),'#eab308','#22c55e','#ef4444','#172630','#ffffff']){
    const adjusted=parseRgb(statusColor(color,background));
    expect(contrast(adjusted,parseRgb(background))).toBeGreaterThanOrEqual(4.5);
    const wash=adjusted.map((value,index)=>value*.08+parseRgb(background)[index]*.92) as [number,number,number];
    expect(contrast(adjusted,wash)).toBeGreaterThanOrEqual(3);
  }
});
it('counts canonical fields and unknown statuses once across occurrences',()=>{
  expect(Object.fromEntries(statusCounts(['A','B','B','FIELD','OTHER'],new Map([['A','confirmed'],['B','draft'],['FIELD','reviewed'],['OTHER','custom']])))).toEqual({confirmed:1,draft:1,reviewed:1,custom:1});
});
