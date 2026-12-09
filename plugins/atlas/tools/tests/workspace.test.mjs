import {test} from 'node:test';
import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {resolve} from 'node:path';
import {tmpdir} from 'node:os';
import {atlasRoot,workspaceRoot,metadata,crateRoot} from '../workspace.mjs';

test('Atlas shares one root graph crate and respects a non-default Cargo target directory',()=>{
  assert.equal(metadata.packages.filter(pkg=>pkg.name==='viz-core').length,1);
  assert.equal(crateRoot('viz-core'),resolve(workspaceRoot,'crates/viz-core'));
  const target=resolve(tmpdir(),'atlas-cargo-target-probe');
  const result=execFileSync(process.execPath,['--input-type=module','-e',"import {targetDirectory} from './tools/workspace.mjs';process.stdout.write(targetDirectory)"],
    {cwd:atlasRoot,env:{...process.env,CARGO_TARGET_DIR:target},encoding:'utf8'});
  assert.equal(result,target);
});
