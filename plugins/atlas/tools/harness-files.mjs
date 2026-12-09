import {statSync} from 'node:fs';
import {resolve} from 'node:path';

/** @implements REQ-501 -- share the exact missing inputs with browser tests. */
export function missingHarnessFiles({snapshotPath,detailsPath,harnessRoot='dist-harness',pluginRoot='dist-plugin'}){
  const required=[
    resolve(harnessRoot,'index.html'),
    ...['atlas.js','atlas.css','viz_core_bg.wasm','manifest.json'].map(name=>resolve(pluginRoot,name)),
    snapshotPath,detailsPath,
  ];
  return required.filter(path=>{try{return !statSync(path).isFile();}catch(error){if(error.code==='ENOENT'||error.code==='ENOTDIR')return true;throw error;}});
}

export function checkHarnessFiles(config){
  const missing=missingHarnessFiles(config);
  if(missing.length)throw new Error('Atlas harness inputs are missing:\n'+missing.join('\n')+'\nRun npm run build:plugin and npm run build:harness; set VIZ_SNAPSHOT_PATH and VIZ_DETAILS_PATH to a matching capture pair.');
}
