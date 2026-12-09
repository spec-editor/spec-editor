import {readConfig} from './config.mjs';
const config=readConfig();
// Production smoke check and screenshots. Start viz-host after npm run build.
import assert from 'node:assert/strict';
import { readdir } from 'node:fs/promises';
import { chromium } from '@playwright/test';

const baseURL=process.argv[2]??config.hostOrigin;
const assets=await readdir(new URL('../dist/assets/',import.meta.url));
const worker=assets.find(name=>/^atlas\.worker-.*\.js$/.test(name));
assert(worker,'Build the production frontend first');
const browser=await chromium.launch();
try{
  const page=await browser.newPage({baseURL,viewport:{width:1600,height:1050}});
  const errors=[];page.on('pageerror',error=>errors.push(error.message));
  await page.goto('/');await page.getByTestId('aspect-data_entities').waitFor();await page.waitForTimeout(400);
  assert.equal(await page.locator('[data-testid^="aspect-"]').count(),9);
  const snapshot=await(await page.request.get('/api/snapshot')).json();
  const uml=await(await page.request.get('/api/uml')).json();
  const bpmn=await(await page.request.get('/api/bpmn')).json();
  const er=await(await page.request.get('/api/er')).json();
  assert.equal(er.sourceRevision,snapshot.revision);
  assert.equal(uml.sourceRevision,snapshot.revision);
  assert.equal(bpmn.sourceRevision,snapshot.revision);
  assert.deepEqual(new Set(uml.elements.map(e=>e.id)),new Set(snapshot.elements.map(e=>e.id)));
  assert.deepEqual(new Set(uml.relationships.map(e=>e.sourceRecordId)),new Set(snapshot.relationships.map(e=>e.id)));
  assert.equal(uml.relationships.length,snapshot.relationships.length);
  const sourceElements=new Map(snapshot.elements.map(e=>[e.id,e]));
  const sourceRecords=new Map(snapshot.relationships.map(r=>[r.id,r]));
  for(const process of bpmn.processes){
    assert.equal(sourceElements.get(process.id)?.elementType,'detailed_scenario');
    const tasks=new Set(process.tasks.map(t=>t.id));
    for(const task of process.tasks)assert.equal(sourceElements.get(task.id)?.elementType,'step');
    for(const flow of process.flows){
      const record=sourceRecords.get(flow.sourceRecordId);
      assert(record);assert.equal(record.relationshipType,'next_step');
      assert.equal(flow.source,record.source);assert.equal(flow.target,record.target);
      assert(tasks.has(flow.source)&&tasks.has(flow.target));
    }
  }
  for(const relationship of er.relationships){
    const record=sourceRecords.get(relationship.sourceRecordId);assert(record);
    assert.equal(relationship.sourceEndpointId,record.source);assert.equal(relationship.targetEndpointId,record.target);
    assert.equal(relationship.relationshipType,record.relationshipType);assert.equal(relationship.role,record.role);
    if(!record.metadata.er){assert.equal(relationship.sourceMultiplicity,null);assert.equal(relationship.targetMultiplicity,null);}
  }
  const mapping=await page.evaluate(({worker,aspects,elements,bpmn,er})=>new Promise((resolve,reject)=>{
    const job=new Worker('/assets/'+worker,{type:'module'});
    const timeout=setTimeout(()=>{job.terminate();reject(new Error('Production atlas worker timed out'));},15000);
    job.onerror=event=>{clearTimeout(timeout);job.terminate();reject(new Error(event.message));};
    job.onmessage=({data})=>{clearTimeout(timeout);job.terminate();const atlas=data.atlas;resolve({ids:Object.keys(atlas.elementTiles),invalid:Object.entries(atlas.elementTiles).filter(([,tile])=>!atlas.tiles[tile]).length,erRoutes:Object.keys(atlas.erRoutes??{}),erRouteFailures:atlas.erRouteFailures,erQuality:atlas.erRouteQuality});};
    job.postMessage({jobId:1,aspects,elements,bpmn,er,viewport:{width:1070,height:744}});
  }),{worker,aspects:snapshot.aspects,elements:uml.elements,bpmn,er});
  assert.equal(mapping.invalid,0);assert.deepEqual(new Set(mapping.ids),new Set(snapshot.elements.map(e=>e.id)));
  const screenshot=name=>page.screenshot({path:'docs/screenshots/'+name,fullPage:true});
  const reveal=async id=>{
    await page.getByLabel('Search by ID or title').fill(id);await page.locator('.search-results button').first().click();
    await page.getByTestId('element-'+id).waitFor();await page.waitForTimeout(400);
  };
  await screenshot('uml-overview.png');
  await page.getByRole('navigation',{name:'Methodology aspects'}).getByRole('button',{name:/Data Entities/}).click();await page.waitForTimeout(350);
  // Root frames appear before the asynchronous atlas worker finishes. Wait for
  // actual diagram records rather than assuming a fixed delay means readiness.
  await page.waitForFunction(count=>[...document.querySelectorAll('[data-notation="er"]')].flatMap(edge=>JSON.parse(edge.getAttribute('data-record-ids'))).length===count,er.relationships.length);
  const erRecords=await page.locator('[data-notation="er"]').evaluateAll(edges=>edges.flatMap(e=>JSON.parse(e.getAttribute('data-record-ids'))));
  assert.deepEqual(new Set(erRecords),new Set(er.relationships.map(r=>r.sourceRecordId)));assert.equal(mapping.erRouteFailures,0);
  assert.deepEqual(new Set(mapping.erRoutes),new Set(er.relationships.map(r=>r.sourceRecordId)));
  assert(mapping.erQuality.overlapLength<1e-6,'ER connectors share geometric segments');
  console.log('Production ER routing:',mapping.erQuality);
  await screenshot('er-overview.png');
  await reveal('ENT-002');await page.getByTestId('property-FIE-010').click();await screenshot('uml-data-detail.png');
  await screenshot('er-entity.png');
  await page.getByLabel('Data model notation',{exact:true}).selectOption('uml');await screenshot('er-uml.png');
  await page.getByRole('button',{name:'Back',exact:true}).click();
  await reveal('ENT-014');await page.getByTestId('er-isolation-explanation').waitFor();await screenshot('er-unassociated.png');
  await reveal('DSC-007');await screenshot('scenario-connections.png');
  await reveal('DSC-029');
  const process=bpmn.processes.find(p=>p.id==='DSC-029');
  const drawnFlows=await page.locator('[data-testid="uml-edge"][data-notation="bpmn"]').evaluateAll((edges,taskIds)=>edges
    .filter(edge=>taskIds.includes(edge.getAttribute('data-from-id')))
    .flatMap(edge=>JSON.parse(edge.getAttribute('data-record-ids'))),process.tasks.map(task=>task.id));
  // A wider viewport can include neighboring process context. Audit this
  // scenario's complete record set without assuming it fills the whole canvas.
  assert.deepEqual(drawnFlows.sort(),process.flows.map(flow=>flow.sourceRecordId).sort());
  await screenshot('bpmn-scenario.png');
  await page.getByRole('navigation',{name:'Methodology aspects'}).getByRole('button',{name:/Implementation \(Code\)/}).click();await page.waitForTimeout(400);
  await screenshot('implementation-files.png');
  const catalog=await(await page.request.get('/api/prepared')).json();
  assert.equal(catalog.sourceRevision,snapshot.revision);
  for(const fixture of catalog.fixtures){
    assert(fixture.validation.view,JSON.stringify(fixture.validation.diagnostics));
    const response=await page.request.post('/api/prepared/validate',{data:fixture.validation.view});
    assert.equal(response.status(),200);
  }
  await page.getByRole('button',{name:'Prepared views',exact:true}).click();
  await page.getByRole('button',{name:'Load Feedback scenario context',exact:true}).click();
  await page.getByTestId('prepared-investigation').waitFor();await page.waitForTimeout(400);
  assert.equal(await page.getByTestId('scope').getAttribute('data-kind'),'prepared');
  const before=await page.getByTestId('layout-status').innerText();
  await screenshot('prepared-slice.png');
  await page.getByRole('button',{name:'Show whole project',exact:true}).click();
  assert.equal(await page.getByLabel('Analytical lens').inputValue(),'demo-review');
  assert.equal(await page.getByTestId('layout-status').innerText(),before);
  await page.getByRole('button',{name:'Back',exact:true}).click();
  assert.equal(await page.getByTestId('scope').getAttribute('data-kind'),'prepared');
  await page.getByRole('button',{name:'Prepared views',exact:true}).click();
  await page.getByRole('button',{name:'Load Requirements to code · coverage demo',exact:true}).click();
  await page.getByTestId('coverage-cell-REQ-001-CA-001').click();
  assert.equal(await page.getByTestId('coverage-cell-REQ-001-CA-001').getAttribute('aria-pressed'),'true');
  assert.equal(await page.locator('[data-mapping-id]').count(),2);
  assert.equal(await page.getByRole('button',{name:'Select source tree REQ-001',exact:true}).getAttribute('aria-pressed'),'true');
  assert.equal(await page.getByRole('button',{name:'Select target tree CA-001',exact:true}).getAttribute('aria-pressed'),'true');
  await page.waitForTimeout(100);await screenshot('coverage-paired.png');
  await page.getByRole('group',{name:'Coverage panels',exact:true}).getByRole('button',{name:'Matrix',exact:true}).click();
  await screenshot('coverage-matrix.png');
  await page.getByTestId('coverage-cell-REQ-004-CA-001').click();
  assert((await page.getByLabel('Supplied coverage mappings').innerText()).includes('This does not establish a coverage gap.'));
  await page.getByRole('button',{name:'Open CA-001 in map ↗',exact:true}).click();
  await page.getByTestId('element-CA-001').waitFor();await page.waitForTimeout(350);
  await page.getByRole('button',{name:'Back',exact:true}).click();
  assert.equal(await page.getByTestId('coverage-cell-REQ-004-CA-001').getAttribute('aria-pressed'),'true');
  await page.getByRole('button',{name:'Prepared views',exact:true}).click();
  await page.getByRole('button',{name:'Load Scenario traces and work · demo',exact:true}).click();
  await page.getByTestId('trace-element-DSC-029').waitFor();await page.waitForTimeout(350);
  const investigation=catalog.fixtures.find(f=>f.id==='scenario-investigation').validation.view;
  const traceDiagram=page.getByRole('region',{name:'UML trace diagram',exact:true});
  const traceRecords=await traceDiagram.getByTestId('uml-edge').evaluateAll(edges=>edges.flatMap(edge=>JSON.parse(edge.getAttribute('data-record-ids'))));
  assert.deepEqual(new Set(traceRecords),new Set(investigation.traces.paths.flatMap(path=>path.relationshipIds)));
  for(const path of investigation.traces.paths){for(const [i,id] of path.relationshipIds.entries()){
    const record=sourceRecords.get(id);assert(record);
    assert((record.source===path.elementIds[i]&&record.target===path.elementIds[i+1])||(record.target===path.elementIds[i]&&record.source===path.elementIds[i+1]));
  }}
  await screenshot('scenario-traces.png');
  await page.getByRole('button',{name:'WIP board',exact:true}).click();
  await page.getByTestId('work-item-demo-gap').click();await screenshot('scenario-work.png');
  await page.getByRole('button',{name:'Priorities',exact:true}).click();await screenshot('scenario-priorities.png');
  assert.deepEqual(await page.locator('.work-ranked .work-card').evaluateAll(cards=>cards.map(card=>card.getAttribute('data-testid'))),investigation.work.priorityOrder.map(id=>'work-item-'+id));
  await page.getByRole('button',{name:'Follow Scenario steps → log analysis code ↗',exact:true}).click();
  assert.equal(await page.getByTestId('trace-path-analysis-step').getAttribute('aria-pressed'),'true');
  await page.getByRole('button',{name:'Back',exact:true}).click();
  assert.equal(await page.getByTestId('work-item-demo-gap').getAttribute('aria-pressed'),'true');
  const runCommand=async text=>{
    await page.getByLabel('Command or transcript',{exact:true}).fill(text);
    await page.getByTestId('voice-panel').getByRole('button',{name:'Run',exact:true}).click();
    await page.waitForFunction(()=>document.querySelector('[data-testid="voice-panel"]')?.getAttribute('data-phase')==='idle');
  };
  await runCommand('show traces');await runCommand('read summary');
  await page.getByRole('button',{name:'Conversation ▴',exact:true}).click();
  await screenshot('voice-conversation.png');
  await page.getByRole('button',{name:'Conversation ▾',exact:true}).click();
  await runCommand('second one');
  assert.equal(await page.locator('.work-ranked .work-card').count(),1);
  assert.deepEqual(errors,[]);
  const implementation=uml.elements.filter(e=>e.aspect==='implementation');
  const files=new Map(implementation.flatMap(e=>e.codeLocations.map(location=>[location.path,location.availability])));
  console.log(JSON.stringify({production:'passed',revision:snapshot.revision,elements:snapshot.elements.length,records:snapshot.relationships.length,mappedElements:mapping.ids.length,
    bpmn:{processes:bpmn.processes.filter(p=>p.tasks.length).length,tasks:bpmn.processes.reduce((n,p)=>n+p.tasks.length,0),flows:bpmn.processes.reduce((n,p)=>n+p.flows.length,0),diagnostics:bpmn.diagnostics.length},
    er:{entities:er.entities.length,fields:er.entities.reduce((n,e)=>n+e.fields.length,0),records:er.relationships.length,unprojectedRecords:er.omittedRecords.length,diagnostics:er.diagnostics.length,routeFailures:mapping.erRouteFailures},
    prepared:{fixtures:catalog.fixtures.length,scopeAndLens:'passed',coverageCoordination:'passed',traceAndWorkCoordination:'passed',voiceAndFollowups:'passed'},
    implementation:{elements:implementation.length,located:implementation.filter(e=>e.codeLocations.length).length,files:files.size,presence:[...files.values()].reduce((states,state)=>(states[state]=(states[state]??0)+1,states),{})},browserErrors:errors},null,2));
}finally{await browser.close();}
