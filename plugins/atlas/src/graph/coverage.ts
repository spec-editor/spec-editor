import type {CoverageMapping, PreparedCoverage, Selection, Snapshot, UmlDocument} from '../contracts';

export interface CoverageTree {key:string;id:string|null;label:string;kind:string;stereotype?:string;eligible:boolean;children:CoverageTree[]}
export function indexCoverage(coverage:PreparedCoverage){
  const pairs=new Map<string,Map<string,CoverageMapping[]>>();
  const outgoing=new Map<string,CoverageMapping[]>(),incoming=new Map<string,CoverageMapping[]>();
  for(const mapping of coverage.mappings){
    let row=pairs.get(mapping.sourceId);if(!row){row=new Map();pairs.set(mapping.sourceId,row);}
    if(!row.has(mapping.targetId))row.set(mapping.targetId,[]);row.get(mapping.targetId)!.push(mapping);
    if(!outgoing.has(mapping.sourceId))outgoing.set(mapping.sourceId,[]);outgoing.get(mapping.sourceId)!.push(mapping);
    if(!incoming.has(mapping.targetId))incoming.set(mapping.targetId,[]);incoming.get(mapping.targetId)!.push(mapping);
  }
  return {pairs,outgoing,incoming,assessments:new Map(coverage.assessments.map(a=>[a.elementId,a])),sourceIds:new Set(coverage.source.elementIds),targetIds:new Set(coverage.target.elementIds)};
}
export type CoverageIndex=ReturnType<typeof indexCoverage>;
export function coverageSelection(selection:Selection,index:CoverageIndex){
  const source=new Set<string>(),target=new Set<string>();let mappings:CoverageMapping[]=[];
  if(selection?.kind==='coveragePair'){
    source.add(selection.sourceId);target.add(selection.targetId);
    mappings=index.pairs.get(selection.sourceId)?.get(selection.targetId)??[];
  }else if(selection?.kind==='element'){
    if(index.assessments.has(selection.id))source.add(selection.id);
    mappings=[...new Map([...(index.outgoing.get(selection.id)??[]),...(index.incoming.get(selection.id)??[])].map(m=>[m.id,m])).values()];
    // Unmapped code elements still get a direct selection highlight in the tree/header.
    if(index.targetIds.has(selection.id))target.add(selection.id);
    for(const mapping of mappings){source.add(mapping.sourceId);target.add(mapping.targetId);}
  }
  return {source,target,mappings,ids:new Set(mappings.map(m=>m.id))};
}

/** Canonical ownership on the source; declared file occurrences for code.
 * Context ancestors never become eligible or enter the metric denominator. */
export function coverageTree(ids:string[],snapshot:Snapshot,uml:UmlDocument):CoverageTree[]{
  const byId=new Map(snapshot.elements.map(e=>[e.id,e])),notation=new Map(uml.elements.map(e=>[e.id,e]));
  const eligible=new Set(ids),nodes=new Map<string,CoverageTree>(),roots:CoverageTree[]=[];
  const add=(key:string,label:string,kind:string,id:string|null,parent:CoverageTree|null)=>{
    let node=nodes.get(key);
    if(!node){node={key,id,label,kind,stereotype:id?notation.get(id)?.stereotype??undefined:undefined,eligible:id!==null&&eligible.has(id),children:[]};nodes.set(key,node);(parent?parent.children:roots).push(node);}
    return node;
  };
  const aspect=(id:string)=>add('@aspect:'+id,snapshot.aspects.find(a=>a.id===id)?.title??id,'package',null,null);
  const canonical=(id:string,seen=new Set<string>()):CoverageTree=>{
    const existing=nodes.get('@element:'+id);if(existing)return existing;
    const element=byId.get(id)!;seen.add(id);
    const parent=element.parent&&byId.has(element.parent)&&!seen.has(element.parent)?canonical(element.parent,seen):aspect(element.aspect);
    return add('@element:'+id,element.title,notation.get(id)?.kind??'class',id,parent);
  };
  for(const id of ids){
    const element=byId.get(id),mapped=notation.get(id);if(!element)continue;
    if(element.aspect!=='implementation'){canonical(id);continue;}
    const owner=aspect(element.aspect);
    if(!mapped?.codeLocations.length){
      const category=add('@unlocated','Without a declared code location','package',null,owner);
      add('@element:'+id,element.title,mapped?.kind??'artifact',id,category);continue;
    }
    for(const location of mapped.codeLocations){
      let parent=owner,path='';const parts=location.path.split('/');
      for(const [i,part] of parts.entries()){
        path+=(path?'/':'')+part;
        parent=add('@path:'+path,part+(i<parts.length-1?'/':''),i===parts.length-1?'artifact':'package',null,parent);
      }
      add('@occurrence:'+JSON.stringify([location.path,id]),element.title,mapped.kind,id,parent);
    }
  }
  return roots;
}

export function visibleTree(tree:CoverageTree[],eligible:Set<string>,collapsed:Set<string>){
  const rows:{node:CoverageTree;depth:number}[]=[];
  const keep=new Set<string>();
  const mark=(node:CoverageTree):boolean=>{const child=node.children.map(mark).some(Boolean);if(child||(node.id!==null&&eligible.has(node.id))){keep.add(node.key);return true;}return false;};
  tree.forEach(mark);
  const walk=(node:CoverageTree,depth:number)=>{if(!keep.has(node.key))return;rows.push({node,depth});if(!collapsed.has(node.key))node.children.forEach(child=>walk(child,depth+1));};
  tree.forEach(node=>walk(node,0));return rows;
}
export function ancestorsOf(tree:CoverageTree[],ids:Set<string>){
  const keys=new Set<string>();
  const visit=(node:CoverageTree):boolean=>{const child=node.children.map(visit).some(Boolean);if(child)keys.add(node.key);return child||(node.id!==null&&ids.has(node.id));};
  tree.forEach(visit);return keys;
}
