import {expect,test} from 'vitest';
import {applyHostPatch,diffHostSnapshots} from './patch';
import type {HostSnapshot} from '../contracts';
import example from '../../docs/embedding/snapshot.example.json';
const initial=()=>structuredClone(example) as unknown as HostSnapshot;
test('patch round trip handles complete replacements, deletion, exact parallel records and diagnostics',()=>{
  const before=initial(),after=initial(),removed=after.snapshot.elements.pop()!;after.elements=after.elements.filter(e=>e.id!==removed.id);after.snapshot.relationships=after.snapshot.relationships.filter(r=>r.source!==removed.id&&r.target!==removed.id);after.snapshot.elements[0].title='Renamed';after.elements[0].projection={table_name:'renamed'};
  const sibling={...after.snapshot.relationships[0],id:'new-parallel',role:'different-role'};after.snapshot.relationships.push(sibling);const record=after.snapshot.relationships[0].id;after.snapshot.relationships=after.snapshot.relationships.filter(r=>r.id!==record);after.snapshot.revision='next';after.snapshot.diagnostics=[];
  const ack=diffHostSnapshots(before,after),applied=applyHostPatch(before,ack.patch);
  expect(applied.snapshot.elements).toEqual(after.snapshot.elements);expect(applied.elements).toEqual(after.elements);expect(applied.snapshot.relationships).toEqual(after.snapshot.relationships);expect(applied.snapshot.relationships.find(r=>r.id===sibling.id)).toEqual(sibling);expect(before.snapshot.elements[0].title).not.toBe('Renamed');
  expect(ack.patch.upsertedSummaries).toHaveLength(1);expect(ack.patch.upsertedProjections).toHaveLength(1);expect(ack.patch.removedElementIds).toEqual([removed.id]);
});
test('rename acknowledgement includes only its summary and revision, and malformed patches are rejected',()=>{
  const base=initial(),after=initial();after.snapshot.elements[0].title='Renamed';after.snapshot.revision='new';const ack=diffHostSnapshots(base,after);
  expect(Object.keys(ack.patch).sort()).toEqual(['revision','schemaVersion','sourcePath','upsertedSummaries']);
  expect(JSON.stringify(ack).length).toBeLessThan(1500);
  expect(()=>applyHostPatch(base,{...ack.patch,sourcePath:'foreign'})).toThrow('different model');
  expect(()=>applyHostPatch(base,{...ack.patch,upsertedSummaries:[base.snapshot.elements[0],base.snapshot.elements[0]]})).toThrow('Duplicate');
  expect(()=>applyHostPatch(base,{...ack.patch,removedElementIds:[base.snapshot.elements[0].id]})).toThrow('removed and upserted');
});
