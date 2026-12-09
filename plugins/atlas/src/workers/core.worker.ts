import {loadMainThreadCore,type WasmCore} from '../wasm/main-core';
import type {CoreRequest,CoreResponse} from '../wasm/protocol';
let runtime:Promise<WasmCore>|undefined;
self.onmessage=async(event:MessageEvent<CoreRequest>)=>{
  const request=event.data;
  try{
    if(request.operation==='init')runtime??=loadMainThreadCore(new URL(request.url));
    if(!runtime)throw new Error('Core worker has not initialized');
    const core=await runtime;
    let value:unknown;
    switch(request.operation){
      case 'init':break;
      case 'compile':value=await core.compile(request.packet);break;
      case 'validatePrepared':value=await core.validatePrepared(request.snapshot,request.value);break;
      case 'trace':value=await core.trace(request.snapshot,request.query);break;
      case 'coverage':value=await core.coverage(request.snapshot,request.view);break;
    }
    self.postMessage({id:request.id,value,metrics:{...core.metrics,executionMode:'worker'}} satisfies CoreResponse);
  }catch(error){self.postMessage({id:request.id,error:error instanceof Error?error.message:String(error)} satisfies CoreResponse);}
};
