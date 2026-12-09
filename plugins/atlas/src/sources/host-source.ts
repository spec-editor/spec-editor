import {configuredSpeech} from '../voice/configured-provider';
import {applyHostPatch} from '../embedding/patch';
import type {HostSnapshot,HostPatch,Snapshot,UmlDocument,BpmnDocument,ErDocument,PreparedValidation} from '../contracts';
import type {AtlasHostApi} from '../embedding/host-api';
import type {KnowledgeSource} from './knowledge-source';
export interface CompiledModel {snapshot:Snapshot;uml:UmlDocument;bpmn:BpmnDocument;er:ErDocument;}
export interface BrowserCorePort {
  compile(snapshot:HostSnapshot):Promise<CompiledModel>;
  validatePrepared(snapshot:Snapshot,value:unknown):Promise<PreparedValidation>;
}
export interface HostKnowledgeSource extends KnowledgeSource {
  host:AtlasHostApi;
  packet():Promise<HostSnapshot>;
  applySnapshot(snapshot:HostSnapshot):Promise<void>;
  applyPatch(basedOnRevision:string,patch:HostPatch):Promise<void>;
  applyOptimistic(snapshot:HostSnapshot):Promise<void>;
  rollback(basedOnRevision:string):Promise<void>;
  subscribe(listener:()=>void):()=>void;
}
// Authoritative data and the optimistic display are separate. Ordered patch
// events compile atomically; a mismatch recovers through the host snapshot API.
export function createHostSource(host:AtlasHostApi,core:BrowserCorePort):HostKnowledgeSource {
  let authoritative:Promise<HostSnapshot>|undefined,packet:Promise<HostSnapshot>|undefined,compiled:Promise<CompiledModel>|undefined,authoritativeModel:Promise<CompiledModel>|undefined;
  const listeners=new Set<()=>void>();
  let fullGeneration=0,lastError:string|null=null,unsubscribeHost:(()=>void)|undefined,queue=Promise.resolve();
  const notify=()=>{for(const listener of listeners)listener();};
  const getAuthoritative=()=>authoritative??=host.loadSnapshot();
  const getPacket=()=>packet??=getAuthoritative();
  const model=()=>compiled??=authoritativeModel??=getPacket().then(value=>core.compile(value));
  const enqueue=(operation:()=>Promise<void>)=>{const pending=queue.then(operation);queue=pending.catch(()=>{});return pending;};
  const publish=(next:HostSnapshot,value:CompiledModel,optimistic=false)=>{packet=Promise.resolve(next);compiled=Promise.resolve(value);if(!optimistic){authoritative=packet;authoritativeModel=compiled;}lastError=null;notify();};
  const compile=async(next:HostSnapshot,generation:number,optimistic=false)=>{const previous=await getAuthoritative();
    if(next.snapshot.sourcePath!==previous.snapshot.sourcePath)throw new Error('A different model requires a new KnowledgeSource');
    const value=await core.compile(next);if(generation===fullGeneration)publish(next,value,optimistic);};
  const guarded=(operation:()=>Promise<void>)=>enqueue(async()=>{try{await operation();}catch(error){lastError=error instanceof Error?error.message:String(error);notify();throw error;}});
  const source:HostKnowledgeSource={host,updateError:()=>lastError,speech:configuredSpeech(host.speech),discuss:host.discuss,packet:getPacket,
    snapshot:()=>model().then(m=>m.snapshot),uml:()=>model().then(m=>m.uml),bpmn:()=>model().then(m=>m.bpmn),er:()=>model().then(m=>m.er),
    element:(id,signal)=>host.loadElement(id,signal),
    prepared:async signal=>host.loadPrepared?host.loadPrepared(signal):{schemaVersion:1,projectId:(await model()).snapshot.sourcePath,projectName:(await model()).snapshot.projectName,sourceRevision:(await model()).snapshot.revision,fixtures:[]},
    validatePrepared:async value=>core.validatePrepared((await model()).snapshot,value),
    applySnapshot(next){const generation=++fullGeneration;return guarded(async()=>{if(generation===fullGeneration)await compile(next,generation);});},
    applyPatch(basedOnRevision,patch){const generation=fullGeneration;return guarded(async()=>{if(generation!==fullGeneration)return;const base=await getAuthoritative();
      const next=base.snapshot.revision===basedOnRevision?applyHostPatch(base,patch):await host.loadSnapshot();await compile(next,generation);});},
    applyOptimistic(next){const generation=fullGeneration;return guarded(async()=>{if(generation!==fullGeneration)return;const base=await getAuthoritative();if(next.snapshot.revision!==base.snapshot.revision)throw new Error('Model changed before the edit preview');await compile(next,generation,true);});},
    rollback(basedOnRevision){return enqueue(async()=>{const base=await getAuthoritative();if(base.snapshot.revision!==basedOnRevision)return;const value=await(authoritativeModel??=core.compile(base));publish(base,value);});},
    subscribe(listener){listeners.add(listener);if(listeners.size===1)unsubscribeHost=host.subscribe?.(next=>{void ('patch' in next?source.applyPatch(next.basedOnRevision,next.patch):source.applySnapshot(next)).catch(()=>{});});
      return()=>{listeners.delete(listener);if(!listeners.size){unsubscribeHost?.();unsubscribeHost=undefined;}};},
  };
  return source;
}
