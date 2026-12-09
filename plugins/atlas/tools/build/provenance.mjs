import {execFileSync} from 'node:child_process';
import {existsSync,readFileSync,realpathSync} from 'node:fs';
import {resolve,relative} from 'node:path';

// @implements COM-1666 -- a copied tree records the PROVENANCE.md commit, which
// promotion compares with the manifest; Git HEAD applies only without one.
export function buildProvenance(pluginRoot=process.cwd(),env=process.env,now=new Date()){
  pluginRoot=realpathSync(resolve(pluginRoot));
  const provenance=resolve(pluginRoot,'PROVENANCE.md');
  const copied=existsSync(provenance)?readFileSync(provenance,'utf8').match(/at commit\s+`([0-9a-f]{40})`/i)?.[1]:undefined;
  let gitRoot,head;
  try{
    gitRoot=execFileSync('git',['rev-parse','--show-toplevel'],{cwd:pluginRoot,encoding:'utf8',stdio:['ignore','pipe','ignore']}).trim();
    head=execFileSync('git',['rev-parse','HEAD'],{cwd:pluginRoot,encoding:'utf8'}).trim();
  }catch{}
  const sourceCommit=env.ATLAS_SOURCE_COMMIT??copied??head;
  if(!sourceCommit||!/^[0-9a-f]{40}$/i.test(sourceCommit))throw new Error('Atlas build needs a full source revision: Git HEAD, PROVENANCE.md at commit, or ATLAS_SOURCE_COMMIT');
  // A receiving copy has no original Git index with which to verify its files.
  // Preserve its declared origin and explicitly mark its content as unverified.
  const verifiedGit=Boolean(gitRoot&&head===sourceCommit.toLowerCase()&&!copied);
  const dirty=verifiedGit?Boolean(execFileSync('git',['status','--porcelain=v1','--untracked-files=all','--',relative(gitRoot,pluginRoot),'crates/viz-core','Cargo.toml','Cargo.lock'],{cwd:gitRoot,encoding:'utf8'}).trim()):true;
  return {sourceCommit:sourceCommit.toLowerCase(),builtAt:now.toISOString(),dirty};
}
