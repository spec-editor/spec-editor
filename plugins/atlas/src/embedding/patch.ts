import type {HostPatch,HostSnapshot,WriteAcknowledgement} from '../contracts';
function unique(values:string[],label:string){if(new Set(values).size!==values.length)throw new Error(`Duplicate ${label} in patch`);}
export function applyHostPatch(base:HostSnapshot,patch:HostPatch):HostSnapshot {
  if(patch.schemaVersion!==2)throw new Error('Unsupported host patch version');
  if(patch.sourcePath!==base.snapshot.sourcePath)throw new Error('A different model requires a new KnowledgeSource');
  if(!patch.revision||patch.revision===base.snapshot.revision)throw new Error('A patch requires a new revision');
  const summaries=patch.upsertedSummaries??[],projections=patch.upsertedProjections??[],added=patch.addedRelationships??[],removed=new Set(patch.removedElementIds??[]),removedRecords=new Set(patch.removedRelationshipIds??[]);
  for(const [items,label] of [[summaries,'summary'],[projections,'projection'],[added,'record']] as const)unique(items.map(v=>v.id),label);
  unique(patch.removedElementIds??[],'removed element');unique(patch.removedRelationshipIds??[],'removed record');
  if([...summaries,...projections].some(e=>removed.has(e.id)))throw new Error('An element cannot be removed and upserted in one patch');
  const replace=<T extends {id:string}>(old:T[],upserts:T[],removed:Set<string>)=>{const values=new Map(old.filter(v=>!removed.has(v.id)).map(v=>[v.id,v]));for(const v of upserts)values.set(v.id,structuredClone(v));return [...values.values()];};
  const elements=replace(base.snapshot.elements,summaries,removed),relationships=replace(base.snapshot.relationships,added,removedRecords);
  // Records are explicitly removed by id. A host omission is rejected instead
  // of quietly deleting evidence or inferring a change to unresolved endpoints.
  return {...base,elements:replace(base.elements,projections,removed),snapshot:{...base.snapshot,revision:patch.revision,elements,relationships,
    aspects:base.snapshot.aspects.map(a=>({...a,elementCount:elements.filter(e=>e.aspect===a.id).length})),diagnostics:patch.diagnostics??base.snapshot.diagnostics}};
}
export function diffHostSnapshots(before:HostSnapshot,after:HostSnapshot):WriteAcknowledgement {
  const changed=<T extends {id:string}>(a:T[],b:T[])=>{const index=new Map(a.map(v=>[v.id,JSON.stringify(v)]));return b.filter(v=>index.get(v.id)!==JSON.stringify(v));};
  const removed=<T extends {id:string}>(a:T[],b:T[])=>{const known=new Set(b.map(v=>v.id));return a.filter(v=>!known.has(v.id)).map(v=>v.id);};
  const patch:HostPatch={schemaVersion:2,sourcePath:after.snapshot.sourcePath,revision:after.snapshot.revision};
  const entries={upsertedSummaries:changed(before.snapshot.elements,after.snapshot.elements),upsertedProjections:changed(before.elements,after.elements),removedElementIds:removed(before.snapshot.elements,after.snapshot.elements),addedRelationships:changed(before.snapshot.relationships,after.snapshot.relationships),removedRelationshipIds:removed(before.snapshot.relationships,after.snapshot.relationships)};
  for(const [key,values] of Object.entries(entries))if(values.length)Object.assign(patch,{[key]:values});
  if(JSON.stringify(before.snapshot.diagnostics)!==JSON.stringify(after.snapshot.diagnostics))patch.diagnostics=after.snapshot.diagnostics;
  return {basedOnRevision:before.snapshot.revision,patch};
}
