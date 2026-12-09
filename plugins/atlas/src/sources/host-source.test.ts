import {expect,test} from 'vitest';
import type {HostSnapshot,WriteAcknowledgement} from '../contracts';
import {createHostSource,type CompiledModel} from './host-source';
import example from '../../docs/embedding/snapshot.example.json';
const initial=()=>structuredClone(example) as unknown as HostSnapshot;
const compiled=(p:HostSnapshot)=>({snapshot:p.snapshot} as CompiledModel);
test('host updates subscribe once, reject another model, and publish latest successful compilation',async()=>{
  const p=initial();let listener:((p:HostSnapshot|WriteAcknowledgement)=>void)|undefined,detached=0,loads=0;
  const source=createHostSource({async loadSnapshot(){loads++;return p;},async loadElement(){throw 0;},subscribe(fn){listener=fn;return()=>{detached++;};}},{async compile(p){if(p.snapshot.revision==='slow')await new Promise(r=>setTimeout(r,25));return compiled(p);},async validatePrepared(){throw 0;}});
  await source.snapshot();let updates=0;const a=source.subscribe(()=>updates++),b=source.subscribe(()=>updates++);
  const slow=initial();slow.snapshot.revision='slow';const fast=initial();fast.snapshot.revision='fast';await Promise.all([source.applySnapshot(slow),source.applySnapshot(fast)]);expect((await source.snapshot()).revision).toBe('fast');expect(updates).toBe(2);
  const foreign=initial();foreign.snapshot.sourcePath='/other';await expect(source.applySnapshot(foreign)).rejects.toThrow('different model');expect((await source.snapshot()).revision).toBe('fast');expect(loads).toBe(1);
  const external=initial();external.snapshot.revision='external';listener!(external);await new Promise(r=>setTimeout(r,0));expect((await source.snapshot()).revision).toBe('external');a();expect(detached).toBe(0);b();expect(detached).toBe(1);
});

test('patch acknowledgements replace optimistic state, ordered external patches are preserved, mismatch reloads',async()=>{
  const base=initial();let current=base,loads=0;
  const source=createHostSource({async loadSnapshot(){loads++;return current;},async loadElement(){throw 0;}},{async compile(p){if(p.snapshot.revision==='p1')await new Promise(r=>setTimeout(r,15));return compiled(p);},async validatePrepared(){throw 0;}});
  await source.snapshot();
  const optimistic=initial();optimistic.snapshot.elements[0].title='temporary';optimistic.snapshot.relationships.push({...optimistic.snapshot.relationships[0],id:'@temporary'});await source.applyOptimistic(optimistic);
  const patch={schemaVersion:2,sourcePath:base.snapshot.sourcePath,revision:'p1',upsertedSummaries:[{...base.snapshot.elements[0],title:'authoritative'}]};
  const second={...patch,revision:'p2',upsertedSummaries:[{...base.snapshot.elements[1],title:'second change'}]};
  await Promise.all([source.applyPatch(base.snapshot.revision,patch),source.applyPatch('p1',second)]);
  expect((await source.snapshot()).revision).toBe('p2');expect((await source.snapshot()).elements[0].title).toBe('authoritative');expect((await source.snapshot()).elements[1].title).toBe('second change');expect((await source.snapshot()).relationships.some(r=>r.id==='@temporary')).toBe(false);expect(loads).toBe(1);
  current=initial();current.snapshot.revision='host-newest';await source.applyPatch('missing-base',{...patch,revision:'untrusted-delta'});expect((await source.snapshot()).revision).toBe('host-newest');expect(loads).toBe(2);
  await source.rollback(base.snapshot.revision);expect((await source.snapshot()).revision).toBe('host-newest');
});
test('failed patch compilation is atomic, rollback retains external writes and a rejected fallback retains the model',async()=>{
  const base=initial();let refuseFetch=false;
  const source=createHostSource({async loadSnapshot(){if(refuseFetch)throw new Error('Host unavailable');return base;},async loadElement(){throw 0;}},{async compile(p){if(p.snapshot.revision==='invalid')throw new Error('Invalid graph');return compiled(p);},async validatePrepared(){throw 0;}});
  await source.snapshot();const patch={schemaVersion:2,sourcePath:base.snapshot.sourcePath,revision:'invalid'};
  await expect(source.applyPatch(base.snapshot.revision,patch)).rejects.toThrow('Invalid graph');expect((await source.snapshot()).revision).toBe(base.snapshot.revision);
  const optimistic=initial();optimistic.snapshot.elements[0].title='temporary';await source.applyOptimistic(optimistic);await source.rollback(base.snapshot.revision);expect((await source.snapshot()).elements[0].title).toBe(base.snapshot.elements[0].title);
  await source.applyPatch(base.snapshot.revision,{...patch,revision:'external'});await source.rollback(base.snapshot.revision);expect((await source.snapshot()).revision).toBe('external');
  refuseFetch=true;await expect(source.applyPatch('stale',{...patch,revision:'ignored'})).rejects.toThrow('Host unavailable');expect((await source.snapshot()).revision).toBe('external');
});
