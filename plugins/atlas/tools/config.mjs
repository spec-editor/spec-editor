import {dirname,resolve} from 'node:path';
import {resolveHostNodeModules} from './host-node-modules.mjs';

// Browser tooling only needs paths; Cargo metadata belongs to Rust build tools.
const atlasRoot=resolve(import.meta.dirname,'..');

export function readConfig(env=process.env){
  function port(name,fallback){
    const value=env[name]??String(fallback);
    if(!/^\d+$/.test(value)||Number(value)<1||Number(value)>65535)throw new Error(`${name} must be an integer from 1 to 65535`);
    return Number(value);
  }
  const harnessPort=port('VIZ_HARNESS_PORT',5401),pluginPort=port('VIZ_PLUGIN_PORT',5402),webPort=port('VIZ_WEB_PORT',5174);
  if(new Set([harnessPort,pluginPort,webPort]).size!==3)throw new Error('Harness, plugin and web ports must be distinct');
  const host=new URL('http://'+(env.VIZ_BIND??'127.0.0.1:4317'));
  if(host.hostname==='0.0.0.0')host.hostname='127.0.0.1';
  if(host.hostname==='[::]')host.hostname='[::1]';
  return {harnessPort,pluginPort,webPort,hostOrigin:host.origin,
    get hostNodeModules(){return resolveHostNodeModules(env);},
    get hostFrontend(){return dirname(resolveHostNodeModules(env));},
    harnessOrigin:`http://127.0.0.1:${harnessPort}`,pluginOrigin:`http://127.0.0.1:${pluginPort}`,webOrigin:`http://127.0.0.1:${webPort}`,
    snapshotPath:resolve(atlasRoot,env.VIZ_SNAPSHOT_PATH??'.local/embedding-real.snapshot.json'),
    detailsPath:resolve(atlasRoot,env.VIZ_DETAILS_PATH??'.local/embedding-real.details.json')};
}
