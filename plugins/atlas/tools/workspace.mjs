import {execFileSync} from 'node:child_process';
import {dirname,resolve} from 'node:path';

export const atlasRoot=resolve(import.meta.dirname,'..');
export const metadata=JSON.parse(execFileSync('cargo',['metadata','--format-version','1','--no-deps','--locked'],{cwd:atlasRoot,encoding:'utf8',maxBuffer:10*1024*1024}));
export const workspaceRoot=metadata.workspace_root;
export const targetDirectory=metadata.target_directory;
export const standaloneRoot=resolve(workspaceRoot,'standalone');
export function crateRoot(name){
  const crates=metadata.packages.filter(pkg=>pkg.name===name);
  if(crates.length!==1)throw new Error(`Expected one Cargo package named ${name}, found ${crates.length}`);
  return dirname(crates[0].manifest_path);
}
