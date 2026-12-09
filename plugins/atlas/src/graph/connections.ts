import type { CodeLocation, ElementSummary, Relationship, Snapshot, UmlDocument, UmlRelationshipKind,ErDocument,ErRelationship } from '../contracts';
import type { GraphIndex } from './index';

export type Direction='outgoing'|'incoming'|'self';
export interface Connection {
  record:Relationship; otherId:string; other:ElementSummary|null; direction:Direction;
  aspectId:string; aspectTitle:string; crossAspect:boolean; kind:UmlRelationshipKind|ErRelationship['kind'];
  codeLocations:CodeLocation[];
}
export interface ConnectionGroup {
  id:string; aspectId:string; aspectTitle:string; crossAspect:boolean; direction:Direction;
  type:string; kind:Connection['kind']; rows:Connection[]; targetIds:string[];
}
export interface ConnectionModel {
  elementId:string; rows:Connection[]; groups:ConnectionGroup[];
  incoming:number; outgoing:number; self:number; crossAspect:number;
}
export interface ConnectionFilters { direction:string; aspect:string; type:string; query:string }
export const allConnections:ConnectionFilters={direction:'all',aspect:'all',type:'all',query:''};

export function connectionsFor(snapshot:Snapshot,index:GraphIndex,uml:UmlDocument,elementId:string,er?:ErDocument):ConnectionModel {
  const selected=index.byId.get(elementId);
  const aspects=new Map(snapshot.aspects.map(a=>[a.id,a.title]));
  const semantics=new Map<string,Connection['kind']>(uml.relationships.map(r=>[r.sourceRecordId,r.kind]));
  for(const r of er?.relationships??[])semantics.set(r.sourceRecordId,r.kind);
  const elements=new Map(uml.elements.map(e=>[e.id,e]));
  const records=[...(index.outgoing.get(elementId)??[]),...(index.incoming.get(elementId)??[]).filter(r=>r.source!==elementId)];
  const rows:Connection[]=records.map(record=>{
    const direction:Direction=record.source===record.target?'self':record.source===elementId?'outgoing':'incoming';
    const otherId=direction==='incoming'?record.source:record.target;
    const other=index.byId.get(otherId)??null;
    return {record,otherId,other,direction,aspectId:other?.aspect??'@unresolved',aspectTitle:aspects.get(other?.aspect??'')??'Unresolved elements',
      crossAspect:other!==null&&other.aspect!==selected?.aspect,kind:semantics.get(record.id)??'dependency',codeLocations:elements.get(otherId)?.codeLocations??[]};
  });
  const groups=new Map<string,ConnectionGroup>();
  const targets=new Map<string,Set<string>>();
  for(const row of rows){
    const id=JSON.stringify([row.aspectId,row.direction,row.record.relationshipType,row.kind]);
    const group=groups.get(id)??{id,aspectId:row.aspectId,aspectTitle:row.aspectTitle,crossAspect:row.crossAspect,direction:row.direction,type:row.record.relationshipType,kind:row.kind,rows:[],targetIds:[]};
    const seen=targets.get(id)??new Set<string>();
    group.rows.push(row);if(!seen.has(row.otherId)){group.targetIds.push(row.otherId);seen.add(row.otherId);}groups.set(id,group);targets.set(id,seen);
  }
  const sorted=[...groups.values()].sort((a,b)=>Number(b.crossAspect)-Number(a.crossAspect)||a.aspectTitle.localeCompare(b.aspectTitle)||a.direction.localeCompare(b.direction)||a.type.localeCompare(b.type));
  return {elementId,rows,groups:sorted,incoming:rows.filter(r=>r.direction==='incoming').length,outgoing:rows.filter(r=>r.direction==='outgoing').length,self:rows.filter(r=>r.direction==='self').length,crossAspect:rows.filter(r=>r.crossAspect).length};
}

export function filterConnections(rows:Connection[],filter:ConnectionFilters):Connection[] {
  const query=filter.query.trim().toLocaleLowerCase();
  return rows.filter(row=>(filter.direction==='all'||row.direction===filter.direction)&&(filter.aspect==='all'||row.aspectId===filter.aspect)&&(filter.type==='all'||row.record.relationshipType===filter.type)
    &&(!query||[row.otherId,row.other?.title,row.aspectTitle,row.record.relationshipType,row.record.role,...row.codeLocations.map(l=>l.path)].join(' ').toLocaleLowerCase().includes(query)));
}

export const directionArrow=(direction:Direction)=>direction==='incoming'?'←':direction==='outgoing'?'→':'↻';
