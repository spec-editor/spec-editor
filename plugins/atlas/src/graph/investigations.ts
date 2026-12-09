import type {PreparedTraces,PreparedView,PreparedWork,Selection,Snapshot} from '../contracts';

export function selectionReferences(selection:Selection,view:PreparedView|null){
  let elementIds:string[]=[],relationshipIds:string[]=[],traceIds:string[]=[],workItemIds:string[]=[];
  if(selection?.kind==='element')elementIds=[selection.id];
  if(selection?.kind==='links'){elementIds=selection.anchorId?[selection.anchorId]:[];relationshipIds=selection.ids;}
  if(selection?.kind==='coveragePair')elementIds=[selection.sourceId,selection.targetId];
  if(selection?.kind==='trace'){
    const path=view?.traces?.paths.find(p=>p.id===selection.pathId);
    if(path){traceIds=[path.id];elementIds=selection.hop===null?path.elementIds:path.elementIds.slice(selection.hop,selection.hop+2);relationshipIds=selection.hop===null?path.relationshipIds:path.relationshipIds.slice(selection.hop,selection.hop+1);}
  }
  if(selection?.kind==='workItem'){
    const item=view?.work?.items.find(i=>i.id===selection.id);if(item){workItemIds=[item.id];elementIds=item.elementIds;}
  }
  return {elementIds:[...new Set(elementIds)],relationshipIds:[...new Set(relationshipIds)],traceIds,workItemIds};
}

export function indexTraces(traces:PreparedTraces,snapshot:Snapshot){
  const records=new Map(snapshot.relationships.map(r=>[r.id,r]));
  const byId=new Map(traces.paths.map(path=>[path.id,path]));
  const byElement=new Map<string,Set<string>>(),byRecord=new Map<string,Set<string>>();
  for(const path of traces.paths){
    for(const id of path.elementIds){if(!byElement.has(id))byElement.set(id,new Set());byElement.get(id)!.add(path.id);}
    for(const id of path.relationshipIds){if(!byRecord.has(id))byRecord.set(id,new Set());byRecord.get(id)!.add(path.id);}
  }
  const hops=(id:string)=>{
    const path=byId.get(id);return path?.relationshipIds.map((recordId,i)=>({index:i,from:path.elementIds[i],to:path.elementIds[i+1],record:records.get(recordId)!,reverse:records.get(recordId)!.source!==path.elementIds[i]}))??[];
  };
  return {byId,byElement,byRecord,records,hops};
}

/** Bounded diagram window. Navigation order positions the nodes; arrows retain
 * canonical direction. No missing continuation or inferred edge is added. */
export function traceWindow(traces:PreparedTraces,pathIds:string[],hopStart=0,maxNodes=160,maxRecords=240){
  const byId=new Map(traces.paths.map(p=>[p.id,p]));
  const elementIds=new Set<string>(),relationshipIds=new Set<string>();
  const constraints:{source:string;target:string;id:string}[]=[];
  let omitted=0;
  for(const id of pathIds){
    const path=byId.get(id);if(!path)continue;
    if(path.elementIds.length===1&&elementIds.size<maxNodes)elementIds.add(path.elementIds[0]);
    for(let i=hopStart;i<path.relationshipIds.length;i++){
      const a=path.elementIds[i],b=path.elementIds[i+1],record=path.relationshipIds[i];
      const additions=Number(!elementIds.has(a))+Number(a!==b&&!elementIds.has(b));
      if(elementIds.size+additions>maxNodes||(!relationshipIds.has(record)&&relationshipIds.size>=maxRecords)){omitted++;continue;}
      elementIds.add(a);elementIds.add(b);if(!relationshipIds.has(record))constraints.push({id:record,source:a,target:b});relationshipIds.add(record);
    }
  }
  return {elementIds:[...elementIds],relationshipIds:[...relationshipIds],constraints,omitted};
}

export function indexWork(work:PreparedWork){
  const byId=new Map(work.items.map(item=>[item.id,item]));
  const ranks=new Map(work.priorityOrder.map((id,i)=>[id,i+1]));
  return {byId,ranks,ordered:work.priorityOrder.map(id=>byId.get(id)!)};
}
