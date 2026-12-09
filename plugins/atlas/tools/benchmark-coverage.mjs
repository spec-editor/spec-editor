import {readConfig} from './config.mjs';
const config=readConfig();
// Local smoke benchmark; supplied mappings are illustrative, never written back.
// Run after npm run build against the native host, optionally passing its URL.
import assert from 'node:assert/strict';
import {chromium} from '@playwright/test';
const baseURL=process.argv[2]??config.hostOrigin;
const snapshot=await(await fetch(baseURL+'/api/snapshot')).json();
const catalog=await(await fetch(baseURL+'/api/prepared')).json();
const view=structuredClone(catalog.fixtures.find(f=>f.id==='coverage-sample').validation.view);
assert(view,'The coverage demo must resolve against this project');
const sources=snapshot.elements.map(e=>e.id),targets=snapshot.elements.filter(e=>e.aspect==='implementation').map(e=>e.id);
const sourceId=view.coverage.source.elementIds[0],targetId=view.coverage.target.elementIds[0];
view.id='coverage-scale-smoke';view.title='Coverage scale smoke · illustrative data';
view.scope.elementIds=[...new Set([...sources,...targets])];view.scope.relationshipIds=[];view.initialFocus=sourceId;
view.coverage.source.elementIds=sources;view.coverage.target.elementIds=targets;
view.coverage.assessments=sources.map(elementId=>({elementId,status:'unknown',evidenceState:'current',explanation:'No coverage conclusion: smoke benchmark only.',evidence:[]}));
view.coverage.mappings=Array.from({length:10000},(_,i)=>({id:'benchmark-'+i,sourceId,targetId,label:'Illustrative mapping '+i,explanation:'Synthetic parallel mapping for a concentrated-degree rendering benchmark.',evidenceState:'current',evidence:[{kind:'element',id:targetId}]}));
view.coverage.metric={covered:0,eligible:sources.length,definition:'Current fully covered eligible source elements / all eligible source elements'};
const json=JSON.stringify(view),startValidation=performance.now();
const response=await fetch(baseURL+'/api/prepared/validate',{method:'POST',headers:{'content-type':'application/json'},body:json});
assert.equal(response.status,200);await response.json();const validationMs=performance.now()-startValidation;
const browser=await chromium.launch();
try{
  const page=await browser.newPage({baseURL,viewport:{width:1500,height:1000}}),errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.goto('/');await page.getByTestId('aspect-implementation').waitFor();
  await page.getByRole('button',{name:'Prepared views',exact:true}).click();
  const dialog=page.getByRole('dialog',{name:'Prepared views',exact:true});
  await dialog.getByText('Import prepared JSON',{exact:true}).click();await dialog.getByLabel('Prepared view JSON',{exact:true}).fill(json);
  const startApply=performance.now();await dialog.getByRole('button',{name:'Validate and load JSON',exact:true}).click();
  await page.getByTestId('coverage-workspace').waitFor();
  await page.getByRole('heading',{name:'10000 supplied mappings',exact:true}).waitFor();
  const applyMs=performance.now()-startApply;
  const matrixCells=await page.locator('[data-testid^="coverage-cell-"]').count(),treeRows=await page.locator('.coverage-tree-row').count(),mappingCards=await page.locator('[data-mapping-id]').count();
  assert(matrixCells<=96);assert(treeRows<=100);assert.equal(mappingCards,50);
  await page.getByRole('button',{name:'Next supplied mappings',exact:true}).click();
  assert.equal(await page.locator('[data-mapping-id]').count(),50);assert.deepEqual(errors,[]);
  console.log(JSON.stringify({revision:snapshot.revision,sources:sources.length,targets:targets.length,mappings:10000,payloadBytes:Buffer.byteLength(json),validationRoundTripMs:Math.round(validationMs),validateAndDisplayMs:Math.round(applyMs),rendered:{matrixCells,treeRows,mappingCards},browserErrors:errors,limits:'Single local desktop Chromium smoke run; not a frame-time, memory, or physical-device benchmark.'},null,2));
}finally{await browser.close();}
