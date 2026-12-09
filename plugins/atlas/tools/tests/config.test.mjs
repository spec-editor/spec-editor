import {test} from 'node:test';
import assert from 'node:assert/strict';
import {createServer} from 'node:net';
import {execFileSync,spawn} from 'node:child_process';
import {once} from 'node:events';
import {mkdtemp,mkdir,writeFile,rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {fileURLToPath} from 'node:url';
import {readConfig} from '../config.mjs';

test('harness configuration loads without invoking Cargo',()=>{
  const url=new URL('../config.mjs',import.meta.url).href;
  const result=execFileSync(process.execPath,['--input-type=module','-e',`import {readConfig} from ${JSON.stringify(url)};process.stdout.write(readConfig().harnessOrigin);`],
    {env:{...process.env,PATH:''},encoding:'utf8',timeout:5000});
  assert.equal(result,readConfig().harnessOrigin);
});

test('ports, paths and host origin respect the environment',()=>{
  const config=readConfig({VIZ_HARNESS_PORT:'5541',VIZ_PLUGIN_PORT:'5542',VIZ_WEB_PORT:'5274',VIZ_BIND:'0.0.0.0:4417',VIZ_SNAPSHOT_PATH:'/tmp/custom.snapshot.json',VIZ_DETAILS_PATH:'/tmp/custom.details.json'});
  assert.equal(config.harnessOrigin,'http://127.0.0.1:5541');assert.equal(config.pluginOrigin,'http://127.0.0.1:5542');assert.equal(config.webOrigin,'http://127.0.0.1:5274');assert.equal(config.hostOrigin,'http://127.0.0.1:4417');
  assert.equal(config.snapshotPath,'/tmp/custom.snapshot.json');assert.equal(config.detailsPath,'/tmp/custom.details.json');
  assert.equal(readConfig({VIZ_BIND:'[::]:4417'}).hostOrigin,'http://[::1]:4417');
});
test('invalid and conflicting ports fail before starting a server',()=>{
  for(const key of ['VIZ_HARNESS_PORT','VIZ_PLUGIN_PORT','VIZ_WEB_PORT'])for(const value of ['','0','65536','-1','1.5','abc','5401suffix'])assert.throws(()=>readConfig({[key]:value}),new RegExp(key));
  assert.throws(()=>readConfig({VIZ_HARNESS_PORT:'5555',VIZ_PLUGIN_PORT:'5555'}),/distinct/);
});
test('standalone configuration does not require the harness host dependencies',()=>{
  const config=readConfig({VIZ_HOST_NODE_MODULES:'/missing-atlas-host-dependencies'});
  assert.equal(config.webPort,5174);assert.equal(config.hostOrigin,'http://127.0.0.1:4317');
  assert.throws(()=>config.hostNodeModules,/VIZ_HOST_NODE_MODULES/);
  assert.throws(()=>config.hostFrontend,/VIZ_HOST_NODE_MODULES/);
});
test('harness runtime config, CORS and custom captures work on dynamically allocated ports',async()=>{
  async function freePort(){const server=createServer();server.listen(0,'127.0.0.1');await once(server,'listening');const port=server.address().port;await new Promise(resolve=>server.close(resolve));return String(port);}
  const ports=new Set();while(ports.size<3)ports.add(await freePort());
  const [harness,plugin,web]=[...ports],folder=await mkdtemp(join(tmpdir(),'atlas-config-'));
  let child;
  try{
    const snapshot=join(folder,'capture.json'),details=join(folder,'detail.json');
    await writeFile(snapshot,JSON.stringify({capture:'custom snapshot'}));await writeFile(details,JSON.stringify({capture:'custom details'}));
    await mkdir(join(folder,'dist-harness'));await mkdir(join(folder,'dist-plugin'));
    await writeFile(join(folder,'dist-harness/index.html'),'<html>Harness fixture</html>');
    for(const name of ['atlas.js','atlas.css','viz_core_bg.wasm','manifest.json'])await writeFile(join(folder,'dist-plugin',name),'fixture');
    const env={...process.env,VIZ_HARNESS_PORT:harness,VIZ_PLUGIN_PORT:plugin,VIZ_WEB_PORT:web,VIZ_SNAPSHOT_PATH:snapshot,VIZ_DETAILS_PATH:details},config=readConfig(env);
    child=spawn(process.execPath,[fileURLToPath(new URL('../serve-harness.mjs',import.meta.url))],{cwd:folder,env,stdio:['ignore','pipe','pipe']});
    let ready='',errors='';child.stderr.on('data',chunk=>errors+=chunk);
    await new Promise((resolve,reject)=>{const timeout=setTimeout(()=>reject(new Error('Harness startup timed out: '+errors)),5000);child.stdout.on('data',chunk=>{ready+=chunk;if(ready.includes('dist-harness')&&ready.includes('dist-plugin')){clearTimeout(timeout);resolve();}});child.once('exit',code=>{clearTimeout(timeout);reject(new Error('Harness exited '+code+': '+errors));});});
    assert.deepEqual(await(await fetch(config.harnessOrigin+'/harness-config.json')).json(),{pluginOrigin:config.pluginOrigin});
    assert.equal(await(await fetch(config.harnessOrigin)).text(),'<html>Harness fixture</html>');
    assert.deepEqual(await(await fetch(config.harnessOrigin+'/snapshot.json')).json(),{capture:'custom snapshot'});
    assert.deepEqual(await(await fetch(config.harnessOrigin+'/details.json')).json(),{capture:'custom details'});
    const response=await fetch(config.pluginOrigin+'/missing.js');assert.equal(response.status,404);assert.equal(response.headers.get('access-control-allow-origin'),config.harnessOrigin);
  }finally{
    if(child&&child.exitCode===null){const exited=once(child,'exit');child.kill('SIGTERM');await exited;}
    await rm(folder,{recursive:true,force:true});
  }
});
