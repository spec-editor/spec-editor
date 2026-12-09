import {expect,test} from 'vitest';
import type {UmlElement} from '../contracts';
import {buildAtlas,type AtlasRequest} from './model';
const e=(id:string):UmlElement=>({id,name:id,aspect:'a',kind:'class',stereotype:null,parent:null,properties:[],operations:[],codeLocations:[]});
const request=(n:number):AtlasRequest=>({jobId:1,aspects:[{id:'a',title:'A',defaultDiagram:null,elementTypes:[],elementCount:n,kernelAdded:false}],elements:Array.from({length:n},(_,i)=>e('E'+i)),viewport:{width:900,height:650}});
test('live insertion across regrouping thresholds preserves all old geometry, identity and ancestry',()=>{
  for(const n of [5,24,40]){const before=buildAtlas(request(n)),after=buildAtlas({...request(n+1),previous:before});
    for(const id of Object.keys(before.tiles)){expect(after.tiles[id].bounds).toEqual(before.tiles[id].bounds);expect(after.tiles[id].parent).toBe(before.tiles[id].parent);}
    expect(after.elementTiles['E'+n]).toBe('E'+n);const added=after.tiles['E'+n],owner=after.tiles[added.parent!];expect(added.bounds.width).toBeGreaterThan(0);expect(added.bounds.x).toBeGreaterThanOrEqual(owner.bounds.x);expect(added.bounds.x+added.bounds.width).toBeLessThanOrEqual(owner.bounds.x+owner.bounds.width+.0001);
    const removed=buildAtlas({...request(n-1),previous:after});expect(removed.tiles['E'+n]).toBeUndefined();expect(removed.elementTiles['E'+n]).toBeUndefined();for(let i=0;i<n-1;i++)expect(removed.tiles['E'+i].bounds).toEqual(before.tiles['E'+i].bounds);
  }
});
test('incremental geometry remembers unpinned coordinates so pin rollback is exact',()=>{const before=buildAtlas(request(5)),pinned=buildAtlas({...request(5),previous:before,pins:{E1:{x:500,y:500}}}),rollback=buildAtlas({...request(5),previous:pinned,pins:{}});expect(pinned.tiles.E1.bounds.x).toBe(500);expect(rollback.tiles.E1.bounds).toEqual(before.tiles.E1.bounds);});
