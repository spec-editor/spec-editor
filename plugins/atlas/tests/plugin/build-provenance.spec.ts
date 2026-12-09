import {test,expect} from './fixtures';
import {existsSync,readFileSync} from 'node:fs';
import {execFileSync} from 'node:child_process';

// @implements COM-1527 -- PROVENANCE.md's commit, else Git HEAD (COM-1666); a verify copy has no .git.
const copied=()=>existsSync('PROVENANCE.md')?readFileSync('PROVENANCE.md','utf8').match(/at commit\s+`([0-9a-f]{40})`/i)?.[1]:undefined;
const revision=()=>(copied()??execFileSync('git',['rev-parse','HEAD'],{encoding:'utf8'}).trim()).toLowerCase();

test('served manifest and module expose the same full build revision and UTC time',async({page})=>{
  await page.goto('/');
  await expect(page.getByTestId('aspect-data_entities')).toBeVisible();
  const result=await page.evaluate(async()=>{
    const {pluginOrigin}=await(await fetch('/harness-config.json')).json();
    const manifest=await(await fetch(pluginOrigin+'/manifest.json')).json();
    const module=await import(/* @vite-ignore */ pluginOrigin+'/atlas.js');
    return {manifest,exported:module.manifest};
  });
  expect(result.manifest.sourceCommit).toMatch(/^[a-f0-9]{40}$/);
  expect(result.manifest.sourceCommit).toBe(revision());
  expect(result.manifest.builtAt).toMatch(/^\d{4}-\d{2}-\d{2}T.*Z$/);
  expect(Number.isFinite(Date.parse(result.manifest.builtAt))).toBe(true);
  expect(typeof result.manifest.dirty).toBe('boolean');
  expect(result.exported).toEqual(result.manifest);
  expect(result.manifest).toEqual(JSON.parse(readFileSync('dist-plugin/manifest.json','utf8')));
});
