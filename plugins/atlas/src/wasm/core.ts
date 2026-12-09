import workerAsset from '../workers/core.worker.ts?worker&url';
import {moduleWorker} from '../workers/create-worker';
import {loadMainThreadCore,type WasmCore} from './main-core';
import type {WasmMetrics} from './metrics';
import type {CoreOperation,CoreResponse} from './protocol';
export type {WasmCore} from './main-core';
export type {WasmMetrics} from './metrics';
class WorkerTransportError extends Error {}
export async function loadBrowserCore(url:URL):Promise<WasmCore>{
  const started=performance.now();
  let worker:Worker|undefined,sequence=0,failed:Error|undefined,fallback:Promise<WasmCore>|undefined,fallbackStartupMs:number|undefined;
  const metrics={} as WasmMetrics;
  const pending=new Map<number,{resolve:(value:unknown)=>void;reject:(error:Error)=>void;timer:ReturnType<typeof setTimeout>}>();
  const fail=(error:Error)=>{failed=error;worker?.terminate();worker=undefined;for(const item of pending.values()){clearTimeout(item.timer);item.reject(error);}pending.clear();};
  const mainThread=async(reason:Error)=>{const core=await(fallback??=loadMainThreadCore(url));Object.assign(metrics,core.metrics,{fallbackReason:reason.message,startupMs:fallbackStartupMs??=metrics.startupMs??performance.now()-started});return core;};
  const request=(operation:CoreOperation)=>new Promise<unknown>((resolve,reject)=>{
    if(failed||!worker){reject(failed??new WorkerTransportError('Projection worker unavailable'));return;}
    const id=++sequence,timer=setTimeout(()=>fail(new WorkerTransportError('Projection worker timed out')),30_000);
    pending.set(id,{resolve,reject,timer});
    try{worker.postMessage({...operation,id});}catch(error){fail(new WorkerTransportError(String(error)));}
  });
  try{
    worker=moduleWorker(new URL(workerAsset,import.meta.url));
    worker.onmessage=(event:MessageEvent<CoreResponse>)=>{const response=event.data,item=pending.get(response.id);if(!item)return;pending.delete(response.id);clearTimeout(item.timer);if(response.metrics)Object.assign(metrics,response.metrics,{startupMs:metrics.startupMs??response.metrics.startupMs});if(response.error)item.reject(new Error(response.error));else item.resolve(response.value);};
    worker.onerror=event=>{event.preventDefault();fail(new WorkerTransportError(event.message||'Projection worker failed to load'));};
    worker.onmessageerror=()=>fail(new WorkerTransportError('Projection worker response could not be decoded'));
    await request({operation:'init',url:url.href});metrics.startupMs=performance.now()-started;
  }catch(error){fail(new WorkerTransportError(error instanceof Error?error.message:String(error)));await mainThread(failed!);}
  const invoke=async<T>(operation:CoreOperation,local:(core:WasmCore)=>Promise<T>):Promise<T>=>{
    if(failed){const core=await mainThread(failed);const result=await local(core);Object.assign(metrics,core.metrics,{startupMs:fallbackStartupMs!});return result;}
    try{return await request(operation) as T;}catch(error){if(!(error instanceof WorkerTransportError))throw error;const core=await mainThread(error);const result=await local(core);Object.assign(metrics,core.metrics,{startupMs:fallbackStartupMs!});return result;}
  };
  return {metrics,
    compile:packet=>invoke({operation:'compile',packet},core=>core.compile(packet)),
    validatePrepared:(snapshot,value)=>invoke({operation:'validatePrepared',snapshot,value},core=>core.validatePrepared(snapshot,value)),
    trace:(snapshot,query)=>invoke({operation:'trace',snapshot,query},core=>core.trace(snapshot,query)),
    coverage:(snapshot,view)=>invoke({operation:'coverage',snapshot,view},core=>core.coverage(snapshot,view)),
  };
}
