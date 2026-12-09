import {afterEach,beforeEach,expect,test,vi} from 'vitest';
import {loadBrowserCore} from './core';
import {moduleWorker} from '../workers/create-worker';
import {loadMainThreadCore} from './main-core';
import type {HostSnapshot} from '../contracts';
import type {WasmCore} from './main-core';
vi.mock('../workers/create-worker',()=>({moduleWorker:vi.fn()}));
vi.mock('./main-core',()=>({loadMainThreadCore:vi.fn()}));
const metrics={wasmBytes:10,downloadMs:1,initializationMs:1,executionMode:'worker' as const,startupMs:2};
function worker(reply:(message:any)=>any){const port:any={terminate:vi.fn(),postMessage(message:any){queueMicrotask(()=>{const response=reply(message);if(response==='crash')port.onerror({preventDefault(){},message:'Worker crashed'});else port.onmessage({data:{id:message.id,metrics,...response}});});}};return port;}
beforeEach(()=>vi.resetAllMocks());afterEach(()=>vi.restoreAllMocks());
test('worker semantic failures reject without compiling on the main thread',async()=>{
  vi.mocked(moduleWorker).mockReturnValue(worker(m=>m.operation==='init'?{}:{error:'Invalid graph'}));const core=await loadBrowserCore(new URL('http://plugin/core.wasm'));
  await expect(core.compile({} as HostSnapshot)).rejects.toThrow('Invalid graph');expect(core.metrics.executionMode).toBe('worker');expect(loadMainThreadCore).not.toHaveBeenCalled();
});
test('a transport failure replays the pending projection once through the cached fallback',async()=>{
  const port=worker(m=>m.operation==='init'?{}:'crash');vi.mocked(moduleWorker).mockReturnValue(port);
  const compile=vi.fn().mockResolvedValue({snapshot:{revision:'recovered'}});vi.mocked(loadMainThreadCore).mockResolvedValue({metrics:{...metrics,executionMode:'main-thread'},compile} as unknown as WasmCore);
  const core=await loadBrowserCore(new URL('http://plugin/core.wasm'));expect(core.metrics.executionMode).toBe('worker');const startup=core.metrics.startupMs;const packet={} as HostSnapshot;
  expect(await core.compile(packet)).toEqual({snapshot:{revision:'recovered'}});await core.compile(packet);expect(compile).toHaveBeenCalledTimes(2);expect(loadMainThreadCore).toHaveBeenCalledTimes(1);expect(port.terminate).toHaveBeenCalledTimes(1);expect(core.metrics.executionMode).toBe('main-thread');expect(core.metrics.fallbackReason).toBe('Worker crashed');expect(core.metrics.startupMs).toBe(startup);
});
