import {readConfig} from './config.mjs';
const config=readConfig();
import fs from 'node:fs';
import {execFileSync} from 'node:child_process';
import assert from 'node:assert/strict';
import {cpus,platform,arch} from 'node:os';
import {resolve} from 'node:path';
import {test} from 'node:test';
const defaultPath=process.argv[2]??config.snapshotPath;
// @implements REQ-501 -- load generated glue only when every output exists.
const missing=['.local/wasm/viz_core.js','.local/wasm/viz_core_bg.wasm',defaultPath].filter(path=>{try{return !fs.statSync(path).isFile();}catch(error){if(error.code==='ENOENT'||error.code==='ENOTDIR')return true;throw error;}});
test('native and WASM projection parity',{skip:missing.length?'Missing WASM test inputs: '+missing.join(', ')+'; run npm run build:wasm and provide a snapshot':false},async()=>{
const {default:init,compile_host,validate_prepared,trace_query,coverage_query}=await import('../.local/wasm/viz_core.js');
const {crateRoot}=await import('./workspace.mjs');
const bytes=fs.readFileSync('.local/wasm/viz_core_bg.wasm'),start=performance.now();await init({module_or_path:bytes});const initializationMs=performance.now()-start;
function check(path){
  const packet=JSON.parse(fs.readFileSync(path,'utf8'));
  const native=JSON.parse(execFileSync('cargo',['run','-q','-p','viz-core','--example','wasm_parity','--',path],{encoding:'utf8',maxBuffer:100*1024*1024}));
  const compileStart=performance.now(),model=JSON.parse(compile_host(JSON.stringify(packet))),compilationMs=performance.now()-compileStart;
  assert.deepEqual(model,native.model);
  const snapshot=JSON.stringify(packet.snapshot);
  assert.deepEqual(JSON.parse(validate_prepared(snapshot,'{}')),native.invalid);
  assert.deepEqual(JSON.parse(trace_query(snapshot,JSON.stringify(native.query))),native.trace);
  if(native.coverageView)assert.deepEqual(JSON.parse(coverage_query(snapshot,JSON.stringify(native.coverageView))),native.coverage);
  return {packet,model,compilationMs};
}
const {packet,model,compilationMs}=check(defaultPath);
const fixture=check(resolve(crateRoot('viz-core'),'fixtures/bpmn-branches.snapshot.json'));
assert.equal(fixture.model.bpmn.processes[0].flows.length,7);assert.deepEqual(fixture.model.bpmn.processes[0].diagnostics,[]);
const report={measuredAt:new Date().toISOString(),environment:'Node '+process.version,machine:{platform:platform(),arch:arch(),cpu:cpus()[0].model},build:'Rust wasm32-unknown-unknown release, wasm-bindgen 0.2.129',sourceRevision:packet.snapshot.revision,wasmBytes:bytes.byteLength,initializationMs,compilationMs,elements:model.snapshot.elements.length,records:model.snapshot.relationships.length,branchJoinFixture:{elements:fixture.packet.snapshot.elements.length,records:fixture.packet.snapshot.relationships.length,flows:fixture.model.bpmn.processes[0].flows.length,compilationMs:fixture.compilationMs,parity:'all projections, validation and trace match native Rust'},parity:'all projections, validation, trace and supplied coverage match native Rust'};
fs.writeFileSync('docs/embedding/wasm-metrics.json',JSON.stringify(report,null,2)+'\n');console.log(report);
});
