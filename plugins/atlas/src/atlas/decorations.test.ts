import {describe,it,expect} from 'vitest';
import {aggregateOverlay,sumBadges,tileMembership} from './decorations';
import {mergeOverlays,type DiagramOverlay} from '../embedding/overlays';
import type {Atlas} from './model';
import type {UmlDocument} from '../contracts';

describe('canonical overlay decoration',()=>{
  const overlays:DiagramOverlay[]=['swarm','changes','breakpoints'].map(id=>({id,useDiagramOverlay:()=>({})}));
  it('merges each field in registration order, preserves variants, and ignores removed overlays',()=>{
    const results={swarm:{visuals:new Map([['A',{ringColor:'blue',label:'agent'}]])},changes:{visuals:new Map([['A',{ringColor:'orange',ringDashed:true,sourceId:'code'}]])},breakpoints:{visuals:new Map([['A',{badge:'🐞 3',badgeTip:'three breakpoints'}]])}};
    const {visuals,ringRanks}=mergeOverlays(overlays,results);
    expect(visuals.get('A')).toEqual({ringColor:'orange',ringDashed:true,label:'agent',badge:'🐞 3',badgeTip:'three breakpoints',sourceId:'breakpoints'});
    expect(ringRanks.get('A')).toBe(1);
    expect(mergeOverlays(overlays.slice(0,1),results).visuals.get('A')).toEqual({ringColor:'blue',label:'agent',sourceId:'swarm'});
  });
  it('counts marked canonical descendants once, sums numeric badges and uses the last overlay ring across children',()=>{
    const visuals=new Map([['A',{ringColor:'blue',badge:'🐞 2'}],['B',{ringColor:'orange',ringDashed:true,badge:'🐞 3'}],['C',{badge:'🐞 4'}]]);
    const marker=aggregateOverlay(['A','B','B','C'],'A',visuals,new Map([['A',0],['B',1]]))!;
    expect(marker.visual.ringColor).toBe('orange');expect(marker.visual.ringDashed).toBe(true);expect(marker.visual.badge).toBe('🐞 9');expect(marker.markedChildren).toBe(2);
    expect(marker.visual.badgeTip).toContain('C: 🐞 4');expect(marker.ids).toEqual(['A','B','C']);
    expect(aggregateOverlay(['A'],'A',visuals,new Map())?.markedChildren).toBe(0);
    expect(sumBadges([['A',{badge:'hot'}],['B',{badge:'blocked'}]])).toBe('2 badges');
  });
  it('includes compartment fields, deduplicates file occurrences and honors scope in folded membership',()=>{
    const atlas={roots:['root'],tiles:{root:{sourceId:null,children:['first','second']},first:{sourceId:'A',children:['child']},second:{sourceId:'A',children:[]},child:{sourceId:'B',children:[]}}} as unknown as Atlas;
    const uml={elements:[{id:'A',properties:[{sourceElementId:'FIELD'}]},{id:'B',properties:[]}]} as unknown as UmlDocument;
    expect([...tileMembership(atlas,uml).get('root')!].sort()).toEqual(['A','B','FIELD']);
    expect([...tileMembership(atlas,uml,new Set(['FIELD'])).get('root')!]).toEqual(['FIELD']);
  });
});
