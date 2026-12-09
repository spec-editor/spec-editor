import type {CoverageAssessment,PreparedView,Snapshot} from '../contracts';

/** The existing coverage_divergence JSON result. Optional fields deliberately
 * retain the distinction between an empty, loaded section and absent data. */
export interface CoverageDivergence {
  dead_paths?:Record<string,string[]>;
  confirmed_without_implements?:string[];
  dangling_implements?:string[];
  implements_share?:Record<string,[number,number]>;
  /** Number of acceptance criteria per element, supplied from host element_attributes. */
  acceptance_counts?:Record<string,number>;
  error?:string;
}
export type LoadCoverage=(aspect?:string,signal?:AbortSignal)=>Promise<CoverageDivergence>;
export const coverageColumns=['implemented','tested','acceptance passed','open defects','stale paths','sensors','alerts'] as const;
export type HostCoverageColumn=typeof coverageColumns[number];
export type HostCoverageCell={state:'known';ids:string[];recordIds?:string[];kind:'missing'|'stale'|'declared'|'count';explanation:string}|{state:'notLoaded';explanation:string};
export interface HostCoverageRow {id:string;cells:Record<HostCoverageColumn,HostCoverageCell>;}
export interface HostCoverageReport {view:PreparedView;rows:HostCoverageRow[];data:CoverageDivergence;aspect?:string;}

export function validateDivergence(raw:unknown):CoverageDivergence{
  const value=raw as CoverageDivergence;
  if(!value||typeof value!=='object'||Array.isArray(value))throw new Error('Coverage result must be an object');
  if(value.error)throw new Error(String(value.error));
  const strings=(list:unknown):list is string[]=>Array.isArray(list)&&list.every(id=>typeof id==='string');
  for(const key of ['confirmed_without_implements','dangling_implements'] as const)if(value[key]!==undefined&&!strings(value[key]))throw new Error(`Invalid coverage section: ${key}`);
  for(const key of ['dead_paths','implements_share'] as const){const section=value[key];if(section===undefined)continue;
    if(!section||typeof section!=='object'||Array.isArray(section))throw new Error(`Invalid coverage section: ${key}`);
    for(const item of Object.values(section))if(key==='dead_paths'?!strings(item):!Array.isArray(item)||item.length!==2||!item.every(number=>Number.isInteger(number)&&number>=0)||Number(item[0])>Number(item[1]))throw new Error(`Invalid coverage entry: ${key}`);
  }
  if(value.acceptance_counts!==undefined){
    const counts=value.acceptance_counts;
    if(!counts||typeof counts!=='object'||Array.isArray(counts)||Object.values(counts).some(count=>!Number.isSafeInteger(count)||count<0))throw new Error('Invalid coverage section: acceptance_counts');
  }
  return value;
}

export function adaptHostCoverage(value:unknown,snapshot:Snapshot,aspect?:string,id='host-coverage'):HostCoverageReport{
  const data=validateDivergence(value),byId=new Map(snapshot.elements.map(element=>[element.id,element]));
  const children=new Map<string,Set<string>>();
  for(const element of snapshot.elements){const ids=children.get(element.id)??new Set<string>();for(const child of element.children)if(byId.has(child))ids.add(child);children.set(element.id,ids);if(element.parent&&byId.has(element.parent)){const siblings=children.get(element.parent)??new Set<string>();siblings.add(element.id);children.set(element.parent,siblings);}}
  const subtree=(id:string)=>{const seen=new Set<string>(),queue=[id];while(queue.length){const current=queue.pop()!;if(seen.has(current))continue;seen.add(current);queue.push(...children.get(current)??[]);}return [...seen];};
  const missing=new Set(data.confirmed_without_implements),dead=new Set(Object.keys(data.dead_paths??{}));
  // The same declared bug-source delivery rule used by CoverageMatrix today.
  const derived=new Map<string,string[]>();
  for(const record of snapshot.relationships)if(record.relationshipType==='derived_from'){const ids=derived.get(record.target)??[];ids.push(record.source);derived.set(record.target,ids);}
  const open=new Set(snapshot.elements.filter(element=>element.id.startsWith('SRC-BUG-')&&element.status!=='deprecated'&&(!(derived.get(element.id)?.length)||derived.get(element.id)!.some(id=>!['confirmed','deprecated'].includes(byId.get(id)?.status??'')))).map(element=>element.id));
  const roots=snapshot.elements.filter(element=>element.elementType==='requirement'&&!element.parent&&(!aspect||element.aspect===aspect));
  const known=(ids:string[],kind:'missing'|'stale'|'declared'|'count',explanation:string,recordIds?:string[]):HostCoverageCell=>({state:'known',ids,kind,explanation,recordIds});
  const unloaded=(explanation:string):HostCoverageCell=>({state:'notLoaded',explanation});
  const rows=roots.map(root=>{
    const ids=subtree(root.id),members=new Set(ids),leaves=new Set(ids.filter(id=>!children.get(id)?.size));
    const isMissing=missing.has(root.id);
    const tested=ids.filter(id=>(data.acceptance_counts?.[id]??0)>0);
    const acceptanceUnloaded='Acceptance criterion counts have not been loaded from host element_attributes.';
    const observations=(type:string)=>snapshot.relationships.filter(record=>record.relationshipType==='measures'&&leaves.has(record.target)&&byId.get(record.source)?.elementType===type);
    const defects=snapshot.relationships.filter(record=>record.relationshipType==='violates'&&members.has(record.target)&&open.has(record.source));
    const measured=(type:string)=>{const records=observations(type);return known(records.map(record=>record.source),'declared','Declared measures records to leaves in this subtree; parallel records are counted separately. This does not prove runtime execution.',records.map(record=>record.id));};
    return {id:root.id,cells:{
      implemented:data.confirmed_without_implements===undefined?unloaded('The indexer’s confirmed_without_implements findings have not been loaded.'):known(isMissing?[]:[root.id],isMissing?'missing':'count',isMissing?'Spec Editor report rule: 0 implemented because this top-level requirement is listed in confirmed_without_implements. This is a missing annotation finding, not proof that code does not exist.':'Spec Editor report rule: 1 implemented because this top-level requirement is absent from confirmed_without_implements. The indexer checks every supported marker form; this cell uses its finding, not a second code scan.'),
      tested:data.acceptance_counts===undefined?unloaded(acceptanceUnloaded):known(tested,'count','Elements of this requirement subtree with at least one acceptance criterion in host element_attributes. Each element counts once, regardless of its number of criteria.'),
      'acceptance passed':data.acceptance_counts===undefined?unloaded(acceptanceUnloaded):known(tested.filter(id=>byId.get(id)?.status==='confirmed'),'count','Subtree elements with acceptance criteria and status confirmed. In Spec Editor, confirmed means implemented, tests passed; this is the product’s acceptance-passed rule.'),
      'open defects':known(defects.map(record=>record.source),'declared','Declared violates records from open bug sources to this requirement subtree; parallel records count separately.',defects.map(record=>record.id)),
      'stale paths':data.dead_paths===undefined?unloaded('Missing-file findings have not been loaded.'):known(ids.filter(id=>dead.has(id)),'stale','Elements in this subtree explicitly referencing missing files; this does not establish all evidence freshness.'),
      sensors:measured('gauge'),alerts:measured('alert'),
    }};
  });
  const assessments:CoverageAssessment[]=rows.map(row=>{const missing=row.cells.implemented,stale=row.cells['stale paths'];const isMissing=missing.state==='known'&&missing.kind==='missing',isStale=stale.state==='known'&&stale.ids.length>0;
    return {elementId:row.id,status:isMissing?'gap':'unknown',evidenceState:isStale?'stale':isMissing?'current':'unloaded',explanation:isMissing?missing.explanation:isStale?stale.explanation:'No full implementation coverage conclusion supplied.',evidence:isMissing?[{kind:'element',id:row.id}]:[]};
  });
  const title='Host coverage'+(aspect?' · '+(snapshot.aspects.find(a=>a.id===aspect)?.title??aspect):' · Whole project');
  const definition='Top-level requirements and their canonical subtrees. Columns use Spec Editor report rules: implementation from indexer findings, tested from acceptance criteria, acceptance passed from confirmed tested elements. Absent inputs remain Not loaded.';
  const view:PreparedView={schemaVersion:1,id,title,summary:definition,projectId:snapshot.sourcePath,sourceRevision:snapshot.revision,requestId:null,producer:{name:'Host coverage_divergence',kind:'external',description:'Host-supplied model/code divergence; no additional scan or inferred coverage.'},scope:{label:'Whole captured project',description:'Coverage row filter does not restrict map navigation. Unresolved records remain in the canonical model, outside this validated coverage context.',completeness:'complete',elementIds:snapshot.elements.map(element=>element.id),relationshipIds:snapshot.relationships.filter(record=>byId.has(record.source)&&byId.has(record.target)).map(record=>record.id)},lenses:[],findings:[],initialFocus:null,traces:null,work:null,narration:null,
    coverage:{title,definition,source:{title:'Requirements',elementIds:roots.map(root=>root.id)},target:{title:'Implementation bindings not supplied',elementIds:[]},assessments,mappings:[],metric:{covered:0,eligible:roots.length,definition:'No positive full-coverage assessments are supplied by this divergence contract. Zero means none established, not all requirements missing.'}}};
  return {view,rows,data,aspect};
}
