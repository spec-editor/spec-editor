import {test} from 'node:test';
import assert from 'node:assert/strict';
import {mkdtempSync,mkdirSync,writeFileSync} from 'node:fs';
import {execFileSync} from 'node:child_process';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {buildProvenance} from '../build/provenance.mjs';

test('build records full revision, UTC timestamp, tracked and untracked changes',()=>{
  const root=mkdtempSync(join(tmpdir(),'atlas-provenance-')),plugin=join(root,'plugins/atlas');mkdirSync(plugin,{recursive:true});
  const git=(...args)=>execFileSync('git',args,{cwd:root,encoding:'utf8'}).trim();
  git('init','--quiet');writeFileSync(join(plugin,'source.ts'),'export const value=1;');git('add','.');git('-c','user.name=Fixture','-c','user.email=fixture@example.test','commit','-qm','fixture');
  const date=new Date('2026-10-20T09:00:00Z'),clean=buildProvenance(plugin,{},date);
  assert.deepEqual(clean,{sourceCommit:git('rev-parse','HEAD'),builtAt:'2026-10-20T09:00:00.000Z',dirty:false});
  writeFileSync(join(plugin,'source.ts'),'export const value=2;');assert.equal(buildProvenance(plugin,{},date).dirty,true);
  git('checkout','--','plugins/atlas/source.ts');writeFileSync(join(plugin,'new.ts'),'fixture');assert.equal(buildProvenance(plugin,{},date).dirty,true);
});

// COM-1666: promotion compares the manifest's sourceCommit with PROVENANCE.md.
test('receiving provenance takes precedence over the enclosing repository',()=>{
  const root=mkdtempSync(join(tmpdir(),'atlas-receiving-')),plugin=join(root,'plugins/atlas'),commit='a'.repeat(40);
  mkdirSync(plugin,{recursive:true});
  const git=(...args)=>execFileSync('git',args,{cwd:root,encoding:'utf8'}).trim();
  git('init','--quiet');
  writeFileSync(join(plugin,'PROVENANCE.md'),`Copied at commit \`${commit}\`\n`);
  git('add','.');git('-c','user.name=Fixture','-c','user.email=fixture@example.test','commit','-qm','fixture');
  assert.equal(buildProvenance(plugin,{}).sourceCommit,commit);assert.equal(buildProvenance(plugin,{}).dirty,true);
  assert.throws(()=>buildProvenance(plugin,{ATLAS_SOURCE_COMMIT:'short'}),/full source revision/);
  assert.equal(buildProvenance(plugin,{ATLAS_SOURCE_COMMIT:'b'.repeat(40)}).sourceCommit,'b'.repeat(40));
});

test('a tree without Git or PROVENANCE.md requires an explicit source revision',()=>{
  const root=mkdtempSync(join(tmpdir(),'atlas-export-'));
  assert.throws(()=>buildProvenance(root,{}),/full source revision/);
  assert.equal(buildProvenance(root,{ATLAS_SOURCE_COMMIT:'b'.repeat(40)}).sourceCommit,'b'.repeat(40));
  assert.equal(buildProvenance(root,{ATLAS_SOURCE_COMMIT:'b'.repeat(40)}).dirty,true);
});
