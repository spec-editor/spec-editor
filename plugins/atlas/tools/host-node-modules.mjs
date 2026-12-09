import {statSync} from 'node:fs';
import {resolve} from 'node:path';

const atlasRoot=resolve(import.meta.dirname,'..');
const isDirectory=path=>{try{return statSync(path).isDirectory();}catch{return false;}};

export function resolveHostNodeModules(env=process.env,root=atlasRoot){
  const candidates=[resolve(root,'../../packages/frontend/node_modules'),resolve(root,'../../../spec-editor2/packages/frontend/node_modules')];
  const override=env.VIZ_HOST_NODE_MODULES??(env.VIZ_HOST_FRONTEND===undefined?undefined:resolve(env.VIZ_HOST_FRONTEND,'node_modules'));
  if(override!==undefined){
    const path=resolve(override);
    if(!override.trim()||!isDirectory(path))throw new Error(`Host node_modules override does not exist: ${JSON.stringify(override)}. Set VIZ_HOST_NODE_MODULES to an installed host dependency directory.`);
    return path;
  }
  const path=candidates.find(isDirectory);
  if(path)return path;
  throw new Error(`Host node_modules not found. Tried:\n${candidates.join('\n')}\nInstall the host frontend dependencies or set VIZ_HOST_NODE_MODULES.`);
}
