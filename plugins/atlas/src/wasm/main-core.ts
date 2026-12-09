import init,{compile_host,validate_prepared,trace_query,coverage_query} from '../../.local/wasm/viz_core.js';
import type {HostSnapshot,Snapshot} from '../contracts';
import type {BrowserCorePort,CompiledModel} from '../sources/host-source';
import type {WasmMetrics} from './metrics';
export interface WasmCore extends BrowserCorePort {metrics:WasmMetrics;trace(snapshot:Snapshot,query:unknown):Promise<unknown>;coverage(snapshot:Snapshot,view:unknown):Promise<unknown>;}
export async function loadMainThreadCore(url:URL):Promise<WasmCore>{
  const start=performance.now(),response=await fetch(url);if(!response.ok)throw new Error(`Core download failed (${response.status})`);
  const bytes=await response.arrayBuffer(),loaded=performance.now();
  // Supplying bytes to bindgen invokes WebAssembly.instantiate; it never needs
  // streaming or a particular server MIME type.
  await init({module_or_path:bytes});
  const metrics:WasmMetrics={wasmBytes:bytes.byteLength,downloadMs:loaded-start,initializationMs:performance.now()-loaded,executionMode:'main-thread',startupMs:performance.now()-start};
  return {metrics,
    async compile(packet:HostSnapshot){const start=performance.now();const model=JSON.parse(compile_host(JSON.stringify(packet))) as CompiledModel;metrics.compilationMs=performance.now()-start;return model;},
    async validatePrepared(snapshot,value){return JSON.parse(validate_prepared(JSON.stringify(snapshot),JSON.stringify(value)));},
    trace:async(snapshot,query)=>JSON.parse(trace_query(JSON.stringify(snapshot),JSON.stringify(query))),
    coverage:async(snapshot,view)=>JSON.parse(coverage_query(JSON.stringify(snapshot),JSON.stringify(view))),
  };
}
