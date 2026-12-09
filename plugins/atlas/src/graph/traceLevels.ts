import type {ElementSummary,Relationship,Snapshot,UmlElement} from '../contracts';

/** @implements WID-130 — the level columns of the Traces screen and the gaps between them. */
export const LEVELS=['source','requirement','component','code','test'] as const;
export type Level=typeof LEVELS[number];
export const LEVEL_TITLES:Record<Level,string>={source:'Source',requirement:'Requirement',component:'Component',code:'Code',test:'Test'};

/** A link an item must have; any one of the listed levels satisfies it. */
export interface Slot {levels:Level[];label:string;}
const slot=(...levels:Level[]):Slot=>({levels,label:levels.map(l=>LEVEL_TITLES[l].toLowerCase()).join(' or ')});
/** Deprecated elements are left out of the scope, the columns and the score; any relationship, whatever its origin (including code bindings), counts as a link. */
/** Links the methodology requires per level: a requirement has a source, reaches code and a test; a component reaches code and a test. */
const REQUIRED:Record<Level,Slot[]>={
  source:[slot('requirement')],
  requirement:[slot('source'),slot('component','code'),slot('test')],
  component:[slot('code'),slot('test')],
  code:[slot('requirement','component')],
  test:[slot('requirement','component')],
};

export const isDeprecated=(element:ElementSummary)=>element.status==='deprecated';
export function levelOf(element:ElementSummary):Level|null{
  if(element.aspect==='sources')return 'source';
  if(element.aspect==='modules')return 'component';
  if(element.aspect==='implementation')return element.elementType==='test_case'?'test':'code';
  return 'requirement';
}
/** Written by the host when a link's endpoint changed after it was confirmed. */
export const isSuspect=(record:Relationship)=>Boolean(record.metadata&&typeof record.metadata==='object'&&!Array.isArray(record.metadata)&&(record.metadata as Record<string,unknown>).suspect===true);

export interface TraceItem {id:string;title:string;status:string;level:Level;missing:Slot[];present:number;required:number;suspect:boolean;gap:boolean;}
export interface LevelScore {level:Level;present:number;required:number;percent:number|null;gaps:number;}
export interface TraceModel {items:Record<Level,TraceItem[]>;scores:LevelScore[];total:LevelScore;}

/** Position in the chain; code and test share the last step, so a chain never runs from code to a test. */
const RANK:Record<Level,number>={source:0,requirement:1,component:2,code:3,test:3};

/**
 * The scope named by the view: the selected element (or the elements of an aspect, or the whole project) and its direct chain
 * source → requirement → component → code/test, walked upstream and downstream only, never back and forth through several hops.
 */
export function scopeIds(snapshot:Snapshot,label:string,anchors?:readonly string[]):Set<string>{
  const byId=new Map(snapshot.elements.map(e=>[e.id,e])),level=new Map<string,Level>();
  for(const e of snapshot.elements){const l=isDeprecated(e)?null:levelOf(e);if(l)level.set(e.id,l);}
  const root=anchors??(byId.has(label)?[label]:snapshot.aspects.some(a=>a.id===label)?snapshot.elements.filter(e=>e.aspect===label).map(e=>e.id):null);
  if(!root)return new Set(level.keys());
  const links=new Map<string,string[]>();
  for(const r of snapshot.relationships){if(r.unresolved||!level.has(r.source)||!level.has(r.target))continue;(links.get(r.source)??links.set(r.source,[]).get(r.source)!).push(r.target);(links.get(r.target)??links.set(r.target,[]).get(r.target)!).push(r.source);}
  const start=root.filter(id=>level.has(id)),seen=new Set(start);
  for(const direction of [-1,1]){
    const walked=new Set(start);let frontier=start;
    while(frontier.length){const next:string[]=[];for(const id of frontier)for(const other of links.get(id)??[]){
      if(walked.has(other)||Math.sign(RANK[level.get(other)!]-RANK[level.get(id)!])!==direction)continue;
      walked.add(other);seen.add(other);next.push(other);
    }frontier=next;}
  }
  return seen;
}

/** A binding in a test directory or a test-named file supplies test evidence. */
function bindingLevel(path:string):Level{
  return /(?:^|\/)(?:tests?|__tests__|e2e|specs?)(?:\/|$)|(?:^|\/)(?:test_[^/]+|[^/]+(?:[._-](?:test|spec)|Test)\.[^/]+)$/.test(path.replaceAll('\\','/'))?'test':'code';
}

/** Required-link coverage from model records and captured bindings. @implements WID-131 */
export function buildTraceModel(snapshot:Snapshot,ids:Set<string>,implementations:Pick<UmlElement,'id'|'codeLocations'>[]=[]):TraceModel{
  const byId=new Map(snapshot.elements.map(e=>[e.id,e])),level=new Map<string,Level>();
  for(const e of snapshot.elements){const l=isDeprecated(e)?null:levelOf(e);if(l)level.set(e.id,l);}
  const links=new Map<string,Relationship[]>();
  for(const r of snapshot.relationships){if(r.unresolved||!level.has(r.source)||!level.has(r.target))continue;(links.get(r.source)??links.set(r.source,[]).get(r.source)!).push(r);(links.get(r.target)??links.set(r.target,[]).get(r.target)!).push(r);}
  // The host supplies real @implements markers as code locations, separately
  // from model relationships. Several markers still fill a required slot once.
  const bindings=new Map(implementations.map(e=>[e.id,new Set(e.codeLocations.filter(l=>l.origin==='binding'&&!l.inferred&&l.availability==='present').map(l=>bindingLevel(l.path)))]));
  const items:Record<Level,TraceItem[]>={source:[],requirement:[],component:[],code:[],test:[]};
  for(const id of ids){
    const element=byId.get(id),own=level.get(id);if(!element||!own)continue;
    const mine=links.get(id)??[],missing:Slot[]=[];let suspect=false;
    for(const s of REQUIRED[own]){
      const found=mine.filter(r=>s.levels.includes(level.get(r.source===id?r.target:r.source)!));
      if(!found.length&&!s.levels.some(l=>bindings.get(id)?.has(l)))missing.push(s);
      if(found.some(isSuspect))suspect=true;
    }
    const required=REQUIRED[own].length;
    items[own].push({id,title:element.title,status:element.status,level:own,missing,present:required-missing.length,required,suspect,gap:missing.length>0});
  }
  for(const l of LEVELS)items[l].sort((a,b)=>Number(b.gap)-Number(a.gap)||a.id.localeCompare(b.id,undefined,{numeric:true}));
  const score=(level:Level,list:TraceItem[]):LevelScore=>{const present=list.reduce((n,i)=>n+i.present,0),required=list.reduce((n,i)=>n+i.required,0);return {level,present,required,percent:required?Math.round(present*100/required):null,gaps:list.filter(i=>i.gap).length};};
  const scores=LEVELS.map(l=>score(l,items[l])),all=LEVELS.flatMap(l=>items[l]);
  return {items,scores,total:score('source',all)};
}

export interface VerifyResult {result:string;at?:string;}
/** Rows of the matrix are requirements; a requirement reaches a code or test element directly or through a component. */
export function reaches(snapshot:Snapshot,from:string,to:string):boolean{
  const neighbours=(id:string)=>snapshot.relationships.filter(r=>!r.unresolved&&(r.source===id||r.target===id)).map(r=>r.source===id?r.target:r.source);
  const direct=neighbours(from);if(direct.includes(to))return true;
  const levelById=new Map(snapshot.elements.map(e=>[e.id,levelOf(e)]));
  return direct.some(id=>levelById.get(id)==='component'&&neighbours(id).includes(to));
}
