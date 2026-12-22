import {createContext,useContext,useEffect,useRef,useState} from 'react';
import type {HostSnapshot,WriteAcknowledgement,Point,Snapshot,ElementSummary} from '../contracts';
import type {WriteElementRequest,RelationshipRequest,Pins} from '../embedding/host-api';
import type {KnowledgeSource} from '../sources/knowledge-source';
import type {HostKnowledgeSource} from '../sources/host-source';
import {projectionInputs} from '../embedding/projection-inputs';
import {allowedRelationships,createTypes} from './methodology';
const hostSource=(source:KnowledgeSource):HostKnowledgeSource|null=>'host' in source&&'applySnapshot' in source?source as HostKnowledgeSource:null;
const summary=(packet:HostSnapshot,id:string)=>packet.snapshot.elements.find(e=>e.id===id);
function synchronize(packet:HostSnapshot){for(const aspect of packet.snapshot.aspects)aspect.elementCount=packet.snapshot.elements.filter(e=>e.aspect===aspect.id).length;return packet;}
function samePins(a:Record<string,Point>,b:Record<string,Point>){const keys=Object.keys(a);if(keys.length!==Object.keys(b).length)return false;for(const k of keys){const p=a[k],q=b[k];if(!q||p.x!==q.x||p.y!==q.y)return false;}return true;}
export interface StaleRefusal {changed:{id:string;title:string}[];repeat():Promise<boolean>;}
/** @implements COM-2212 -- a stale_revision refusal reloads the touched elements, adopts their revision and offers a one-click repeat. */
export function useCanvasEditing(source:KnowledgeSource,snapshot:Snapshot,navigationVersion:()=>number=()=>0,enabled=true){
  const adapter=hostSource(source),port=adapter?.host.editing;
  const [pending,setPending]=useState(false),[error,setError]=useState(''),[pins,setPins]=useState<Record<string,Point>>({}),[created,setCreated]=useState<{id:string;navigation:number}|null>(null),[deletedId,setDeletedId]=useState<string|null>(null),[stale,setStale]=useState<StaleRefusal|null>(null);
  const locked=useRef(false),pinRef=useRef(pins);pinRef.current=pins;
  useEffect(()=>{let active=true;if(port)port.loadPins({profile:'atlas',scope:'project'}).then(value=>{if(active)setPins(prev=>samePins(prev,value.positions)?prev:value.positions);}).catch(e=>{if(active)setError('Pins could not be loaded: '+String(e));});return()=>{active=false;};},[port]);
  if(!adapter||!port)return {controller:null,pins};
  const run=async(patch:(packet:HostSnapshot)=>void,send:(base:HostSnapshot)=>Promise<WriteAcknowledgement>):Promise<boolean>=>{
    setStale(null);return attempt(patch,send);
  };
  const attempt=async(patch:(packet:HostSnapshot)=>void,send:(base:HostSnapshot)=>Promise<WriteAcknowledgement>)=>{
    if(locked.current)return false;locked.current=true;setPending(true);setError('');let before:HostSnapshot|undefined;
    try{before=await adapter.packet();const optimistic=structuredClone(before);patch(optimistic);await adapter.applyOptimistic(synchronize(optimistic));
      const acknowledged=await send(before);
      await adapter.applyPatch(acknowledged.basedOnRevision,acknowledged.patch);return true;
    }catch(e){if(before)await adapter.rollback(before.snapshot.revision);
      const refusal=e as {code?:string;changedElements?:string[]};
      if(refusal.code==='stale_revision'){
        try{const fresh=await adapter.host.loadSnapshot();await adapter.applySnapshot(fresh);
          const changed=(refusal.changedElements??[]).map(id=>({id,title:fresh.snapshot.elements.find(x=>x.id===id)?.title??id}));
          setStale({changed,repeat:()=>run(patch,send)});
          setError('Refused: '+(changed.length?changed.map(c=>c.id).join(', ')+' changed':'the model changed')+' after you loaded it. The view has been reloaded.');return false;
        }catch{/* reload failed: report the refusal as any other error */}
      }
      setError(e instanceof Error?e.message:String(e));return false;}
    finally{locked.current=false;setPending(false);}
  };
  const controller={pending,error,stale,pins,createdId:created?.id??null,createdAtNavigation:created?.navigation??0,deletedId,clearError:()=>{setError('');setStale(null);},
    async create(input:Omit<WriteElementRequest,'id'|'intent'|'expectedRevision'>){
      const requestedNavigation=navigationVersion();
      const parent=input.parent?snapshot.elements.find(e=>e.id===input.parent)??null:null;
      if(!createTypes(snapshot,input.aspect,parent).some(t=>t.name===input.elementType)){setError('The methodology does not allow this element type under that parent');return null;}
      if(locked.current)return null;locked.current=true;setPending(true);
      let id:string;try{id=await port.allocateId({aspect:input.aspect,elementType:input.elementType});}catch(e){setError(String(e));setPending(false);return null;}finally{locked.current=false;}
      const ok=await run(packet=>{const element:ElementSummary={id,aspect:input.aspect,elementType:input.elementType,title:input.title,status:input.status,parent:input.parent,children:[],tags:input.tags,sourcePath:'pending/'+id};packet.snapshot.elements.push(element);packet.elements.push({id,projection:projectionInputs(input.attributes)});if(input.parent){const p=summary(packet,input.parent);if(p)p.children=[...p.children,id];packet.snapshot.relationships.push({id:'@atlas:parent:'+id,source:id,target:input.parent,relationshipType:'parent',role:'parent',origin:'parent',sourceRef:'pending/'+id,metadata:{},unresolved:false});}},before=>port.writeElement({...input,id,intent:'create',expectedRevision:before.snapshot.revision}));if(ok)setCreated({id,navigation:requestedNavigation});return ok?id:null;
    },
    async update(input:Omit<WriteElementRequest,'intent'|'expectedRevision'>){return run(packet=>{const el=summary(packet,input.id),data=packet.elements.find(e=>e.id===input.id);if(!el||!data)throw new Error('Element is no longer loaded');el.title=input.title;el.status=input.status;el.tags=input.tags;data.projection=projectionInputs(input.attributes,{er:data.projection});},before=>port.writeElement({...input,intent:'update',expectedRevision:before.snapshot.revision}));},
    async connect(input:Omit<RelationshipRequest,'expectedRevision'>){const a=snapshot.elements.find(e=>e.id===input.source),b=snapshot.elements.find(e=>e.id===input.target);if(!a||!b){setError('Both endpoints must be loaded');return false;}const allowed=allowedRelationships(snapshot,a,b);if(!allowed.types.some(t=>t.name===input.relationshipType)){setError(allowed.refusal);return false;}return run(packet=>{packet.snapshot.relationships.push({id:'@atlas:link:'+crypto.randomUUID(),source:input.source,target:input.target,relationshipType:input.relationshipType,role:input.role,metadata:input.metadata as never,origin:'relationship',sourceRef:'pending relationship',unresolved:false});},before=>port.addRelationship({...input,expectedRevision:before.snapshot.revision}));},
    remove(recordId:string){return run(packet=>{packet.snapshot.relationships=packet.snapshot.relationships.filter(r=>r.id!==recordId);},before=>port.removeRelationship({recordId,expectedRevision:before.snapshot.revision}));},
    async delete(id:string){const ok=await run(packet=>{packet.snapshot.elements=packet.snapshot.elements.filter(e=>e.id!==id);packet.elements=packet.elements.filter(e=>e.id!==id);packet.snapshot.relationships=packet.snapshot.relationships.filter(r=>r.source!==id&&r.target!==id);for(const e of packet.snapshot.elements){e.children=e.children.filter(c=>c!==id);if(e.parent===id)e.parent=null;}},before=>port.deleteElement({id,expectedRevision:before.snapshot.revision}));if(ok)setDeletedId(id);return ok;},
    async pin(id:string,point:Point){if(locked.current)return;locked.current=true;setPending(true);setError('');const before=pinRef.current,next={...before,[id]:point};setPins(next);try{const value:Pins={profile:'atlas',scope:'project',positions:next};await port.savePins(value);}catch(e){setPins(before);setError('Pin not saved: '+String(e));}finally{locked.current=false;setPending(false);}},
  };
  return {controller:enabled?controller:null,pins};
}
export type EditingController=NonNullable<ReturnType<typeof useCanvasEditing>['controller']>;
export const EditingContext=createContext<EditingController|null>(null);
export const useEditing=()=>useContext(EditingContext);
