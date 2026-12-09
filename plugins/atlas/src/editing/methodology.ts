import type {ElementSummary,Snapshot} from '../contracts';
export interface Attribute {name:string;title:string;type?:string;required?:boolean;values?:string[]|null;}
export interface ElementType {name:string;title:string;parent?:string|null;attributes?:Attribute[];relationship_types?:RelationType[];}
export interface RelationType {name:string;title:string;source_aspects:string[];target_aspects:string[];source_types?:string[];target_types?:string[];cardinality?:string;}
export interface AspectDefinition {name:string;title:string;element_types:ElementType[];relationship_types?:RelationType[];}
export interface Methodology {aspects:AspectDefinition[];common_attributes?:Attribute[];relationship_types?:RelationType[];}
export const methodology=(snapshot:Snapshot)=>snapshot.methodology as unknown as Methodology;
export function attributesFor(snapshot:Snapshot,aspect:string,type:string){const m=methodology(snapshot),specific=m.aspects.find(a=>a.name===aspect)?.element_types.find(t=>t.name===type)?.attributes??[];return [...new Map([...(m.common_attributes??[]),...specific].map(a=>[a.name,a])).values()];}
export function parentType(aspect:AspectDefinition,type:ElementType){if(aspect.element_types.some(t=>Object.hasOwn(t,'parent')))return type.parent??null;const i=aspect.element_types.indexOf(type);return i>0?aspect.element_types[i-1].name:null;}
export function createTypes(snapshot:Snapshot,aspect:string,parent:ElementSummary|null){const a=methodology(snapshot).aspects.find(a=>a.name===aspect);return a?.element_types.filter(t=>parent?parentType(a,t)===parent.elementType:parentType(a,t)===null)??[];}
export function allowedRelationships(snapshot:Snapshot,source:ElementSummary,target:ElementSummary,onlyType?:string|null){
  const m=methodology(snapshot);
  const declarations=[...m.aspects.flatMap(a=>[...(a.relationship_types??[]),...a.element_types.flatMap(t=>t.relationship_types??[])]),...(m.relationship_types??[])].filter(r=>r.source_aspects.includes(source.aspect)&&(!onlyType||r.name===onlyType));
  const candidates=[...new Map(declarations.map(r=>[[r.name,[...r.target_aspects].sort().join(','),(r.source_types??[]).join(','),(r.target_types??[]).join(',')].join('::'),r])).values()],reasons:string[]=[];
  const types=candidates.filter(r=>{if(!r.source_aspects.includes(source.aspect)||!r.target_aspects.includes(target.aspect)||r.source_types?.length&&!r.source_types.includes(source.elementType)||r.target_types?.length&&!r.target_types.includes(target.elementType)){reasons.push(`${r.name} forbids these endpoint aspects/types`);return false;}
    const same=snapshot.relationships.filter(e=>e.relationshipType===r.name);
    if(r.cardinality==='1-to-1'&&same.some(e=>[source.id,target.id].includes(e.source)||[source.id,target.id].includes(e.target))){reasons.push(`${r.name}: 1-to-1 cardinality already occupied`);return false;}
    if(r.cardinality==='1-to-many'&&same.some(e=>e.target===target.id)){reasons.push(`${r.name}: target already has an incoming link`);return false;}return true;});
  return {types,refusal:types.length?'':reasons.join('; ')||`No relationship type allows ${source.aspect}/${source.elementType} → ${target.aspect}/${target.elementType}`};
}
