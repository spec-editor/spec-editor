import {test} from 'node:test';
import assert from 'node:assert/strict';
import {mkdtemp,mkdir,writeFile} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join,resolve} from 'node:path';
import {resolveHostNodeModules} from '../host-node-modules.mjs';

test('host dependencies resolve in receiving and sibling layouts, in that order',async t=>{
  const folder=await mkdtemp(join(tmpdir(),'atlas-host-path-'));
  t.after(async()=>{const {rm}=await import('node:fs/promises');await rm(folder,{recursive:true,force:true});});
  const atlas=join(folder,'viz/plugins/atlas'),receiving=resolve(atlas,'../../packages/frontend/node_modules'),sibling=resolve(atlas,'../../../spec-editor2/packages/frontend/node_modules');
  assert.throws(()=>resolveHostNodeModules({},atlas),error=>error.message.includes(receiving)&&error.message.includes(sibling)&&error.message.includes('VIZ_HOST_NODE_MODULES'));
  await mkdir(sibling,{recursive:true});assert.equal(resolveHostNodeModules({},atlas),sibling);
  await mkdir(receiving,{recursive:true});assert.equal(resolveHostNodeModules({},atlas),receiving);
});

test('explicit host dependency override wins and an invalid override fails',async t=>{
  const folder=await mkdtemp(join(tmpdir(),'atlas-host-override-'));
  t.after(async()=>{const {rm}=await import('node:fs/promises');await rm(folder,{recursive:true,force:true});});
  const modules=join(folder,'custom modules');await mkdir(modules);
  assert.equal(resolveHostNodeModules({VIZ_HOST_NODE_MODULES:modules,VIZ_HOST_FRONTEND:'/unused'},folder),modules);
  await mkdir(join(folder,'node_modules'));
  assert.equal(resolveHostNodeModules({VIZ_HOST_FRONTEND:folder},folder),join(folder,'node_modules'));
  for(const override of ['', ' ', join(folder,'missing')])assert.throws(()=>resolveHostNodeModules({VIZ_HOST_NODE_MODULES:override},folder),/VIZ_HOST_NODE_MODULES/);
  const file=join(folder,'file');await writeFile(file,'fixture');
  assert.throws(()=>resolveHostNodeModules({VIZ_HOST_NODE_MODULES:file},folder),/override does not exist/);
});
