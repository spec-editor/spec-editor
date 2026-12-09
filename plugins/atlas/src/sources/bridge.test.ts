import {expect,test} from 'vitest';
import type {HostSnapshot,HostPatch,WriteAcknowledgement} from '../contracts';
import {createHostSource,type CompiledModel} from './host-source';
import example from '../../docs/embedding/snapshot.example.json';
// @implements REQ-155 — the host bridge createHostSource(host, core) against a mocked host.
const initial=()=>structuredClone(example) as unknown as HostSnapshot;
const mockedHost=()=>{const base=initial();let current=base,loads=0,listener:((p:HostSnapshot|WriteAcknowledgement)=>void)|undefined;const compiled:string[]=[];
  const source=createHostSource({async loadSnapshot(){loads++;return structuredClone(current);},async loadElement(){throw 0;},subscribe(fn){listener=fn;return()=>{listener=undefined;};}},
    {async compile(p){compiled.push(p.snapshot.revision);await new Promise(r=>setTimeout(r,p.snapshot.revision==='slow'?20:0));return {snapshot:p.snapshot} as CompiledModel;},async validatePrepared(){throw 0;}});
  return {base,source,compiled,emit:(p:HostSnapshot|WriteAcknowledgement)=>listener!(p),setCurrent:(p:HostSnapshot)=>{current=p;},get loads(){return loads;}};};
const patch=(base:HostSnapshot,revision:string,index:number,title:string):HostPatch=>({schemaVersion:2,sourcePath:base.snapshot.sourcePath,revision,upsertedSummaries:[{...base.snapshot.elements[index],title}]});
const settle=()=>new Promise(r=>setTimeout(r,40));

test('an edit preview based on another revision is refused and the model is kept',async()=>{
  const h=mockedHost();await h.source.snapshot();const stale=initial();stale.snapshot.revision='stale';stale.snapshot.elements[0].title='stale preview';
  await expect(h.source.applyOptimistic(stale)).rejects.toThrow('Model changed before the edit preview');
  expect((await h.source.snapshot()).elements[0].title).toBe(h.base.snapshot.elements[0].title);expect(h.source.updateError?.()).toBe('Model changed before the edit preview');
});

test('optimistic writes are serialized and reconciled with the acknowledged patch',async()=>{
  const h=mockedHost();await h.source.snapshot();h.compiled.length=0;
  const optimistic=initial();optimistic.snapshot.elements[0].title='optimistic';optimistic.snapshot.relationships.push({...optimistic.snapshot.relationships[0],id:'@pending'});
  const ack:WriteAcknowledgement={basedOnRevision:h.base.snapshot.revision,patch:patch(h.base,'slow',0,'acknowledged')};
  const second:WriteAcknowledgement={basedOnRevision:'slow',patch:patch(h.base,'w2',1,'second write')};
  await Promise.all([h.source.applyOptimistic(optimistic),h.source.applyPatch(ack.basedOnRevision,ack.patch),h.source.applyPatch(second.basedOnRevision,second.patch)]);
  expect(h.compiled).toEqual([h.base.snapshot.revision,'slow','w2']);
  const snapshot=await h.source.snapshot();expect(snapshot.revision).toBe('w2');expect(snapshot.elements[0].title).toBe('acknowledged');expect(snapshot.elements[1].title).toBe('second write');
  expect(snapshot.relationships.some(r=>r.id==='@pending')).toBe(false);expect(h.loads).toBe(1);
});

test('streamed patches apply in revision order and a patch on an unknown revision reloads the snapshot',async()=>{
  const h=mockedHost();await h.source.snapshot();const off=h.source.subscribe(()=>{});
  h.emit({basedOnRevision:h.base.snapshot.revision,patch:patch(h.base,'r1',0,'first')});h.emit({basedOnRevision:'r1',patch:patch(h.base,'r2',1,'second')});await settle();
  let snapshot=await h.source.snapshot();expect(snapshot.revision).toBe('r2');expect(snapshot.elements[0].title).toBe('first');expect(snapshot.elements[1].title).toBe('second');expect(h.loads).toBe(1);
  const newest=initial();newest.snapshot.revision='host-newest';h.setCurrent(newest);
  h.emit({basedOnRevision:'r9',patch:patch(h.base,'r10',0,'skipped ahead')});await settle();
  snapshot=await h.source.snapshot();expect(snapshot.revision).toBe('host-newest');expect(snapshot.elements[0].title).toBe(h.base.snapshot.elements[0].title);expect(h.loads).toBe(2);off();
});

test('a reload event replaces the model with the refetched snapshot',async()=>{
  const h=mockedHost();await h.source.snapshot();let updates=0;const off=h.source.subscribe(()=>updates++);
  const reloaded=initial();reloaded.snapshot.revision='reloaded';reloaded.snapshot.elements[0].title='after reload';h.emit(reloaded);await settle();
  const snapshot=await h.source.snapshot();expect(snapshot.revision).toBe('reloaded');expect(snapshot.elements[0].title).toBe('after reload');expect(updates).toBe(1);off();
});
