import {test} from 'node:test';
import assert from 'node:assert/strict';
import {mkdtempSync,mkdirSync,writeFileSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {checkHarnessFiles,missingHarnessFiles} from '../harness-files.mjs';

test('missing harness outputs and captures fail before the server starts',()=>{
  const root=mkdtempSync(join(tmpdir(),'atlas-harness-'));
  const config={harnessRoot:join(root,'dist-harness'),pluginRoot:join(root,'dist-plugin'),snapshotPath:join(root,'snapshot.json'),detailsPath:join(root,'details.json')};
  mkdirSync(config.harnessRoot);mkdirSync(config.pluginRoot);
  assert.equal(missingHarnessFiles(config).length,7);
  assert.throws(()=>checkHarnessFiles(config),error=>{
    for(const text of ['index.html','atlas.js','atlas.css','viz_core_bg.wasm','manifest.json','snapshot.json','details.json','npm run build:harness'])assert.match(error.message,new RegExp(text.replaceAll('.','\\.')));
    return true;
  });
  for(const name of ['atlas.js','atlas.css','viz_core_bg.wasm','manifest.json'])writeFileSync(join(config.pluginRoot,name),'fixture');
  writeFileSync(join(config.harnessRoot,'index.html'),'<html></html>');
  writeFileSync(config.snapshotPath,'{}');
  assert.throws(()=>checkHarnessFiles(config),/details\.json/);
  writeFileSync(config.detailsPath,'{}');
  assert.doesNotThrow(()=>checkHarnessFiles(config));
  assert.deepEqual(missingHarnessFiles(config),[]);
});
