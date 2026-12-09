import {readConfig} from './config.mjs';
const config=readConfig();
// Built-plugin previews with hand-built overlays/divergence and the frozen
// captured model. This does not contact any Spec Editor service or tool.
import {chromium,expect} from '@playwright/test';
import {mkdir,writeFile} from 'node:fs/promises';
const folder='docs/embedding/screenshots';await mkdir(folder,{recursive:true});
const browser=await chromium.launch();
const evidence={capturedAt:new Date().toISOString(),model:'Frozen host snapshot; overlay and divergence fixtures are synthetic',images:[]};
try{
  const page=await browser.newPage({viewport:{width:1580,height:1040}});
  async function boot(query='coverage=full'){await page.goto(config.harnessOrigin+'/?'+query);await page.getByTestId('aspect-data_entities').waitFor();await expect(page.getByTestId('canvas')).toHaveAttribute('data-camera-state','ready');}
  async function capture(name){await page.screenshot({path:folder+'/'+name+'.png'});evidence.images.push(name+'.png');}
  await boot();await page.getByRole('button',{name:'Lifecycle status',exact:true}).click();await page.getByTestId('status-legend').waitFor();await capture('status-light');
  await page.getByRole('button',{name:'Host theme',exact:true}).click();await page.waitForTimeout(150);await capture('status-dark');
  evidence.status={legend:await page.getByTestId('status-legend').innerText(),folded:await page.getByTestId('aspect-data_entities').getByTestId('tile-status').getAttribute('data-status-counts')};
  await boot('overlays&coverage=full');for(const name of ['Swarm fixture','Changes fixture','Breakpoints fixture'])await page.getByRole('button',{name,exact:true}).click();await page.getByTestId('aspect-data_entities').locator('.atlas-tile-overlay').waitFor();await capture('overlay-folded');
  evidence.overlay={marker:await page.getByTestId('aspect-data_entities').locator('.atlas-tile-overlay').innerText(),markedIds:await page.getByTestId('aspect-data_entities').locator('.atlas-tile-overlay').getAttribute('data-overlay-ids')};
  await page.getByLabel('Search by ID or title',{exact:true}).fill('FIE-001');await page.locator('.search-results button').first().click();await page.getByTestId('property-FIE-001').waitFor();await expect(page.getByTestId('canvas')).toHaveAttribute('data-camera-state','ready');await capture('overlay-detail');
  await boot();await page.getByRole('button',{name:'Load coverage',exact:true}).click();await page.getByTestId('host-coverage-cell-REQ-002-implemented').waitFor();await page.getByTestId('host-coverage-cell-REQ-001-tested').click();await capture('host-coverage');
  evidence.coverage={metric:await page.getByTestId('coverage-metric').innerText(),unimplemented:await page.getByTestId('host-coverage-cell-REQ-002-implemented').innerText(),implemented:await page.getByTestId('host-coverage-cell-REQ-001-implemented').innerText(),tested:await page.getByTestId('host-coverage-cell-REQ-001-tested').innerText(),acceptancePassed:await page.getByTestId('host-coverage-cell-REQ-001-acceptance-passed').innerText()};
  await boot('coverage=no-acceptance');await page.getByRole('button',{name:'Load coverage',exact:true}).click();await expect(page.getByTestId('host-coverage-cell-REQ-001-tested')).toHaveText('Not loaded');await expect(page.getByTestId('host-coverage-cell-REQ-001-acceptance-passed')).toHaveText('Not loaded');await capture('host-coverage-no-acceptance');
  const touch=await browser.newPage({viewport:{width:1180,height:820},hasTouch:true,isMobile:true,deviceScaleFactor:2});
  await touch.goto(config.harnessOrigin+'/?coverage=full');await expect(touch.getByTestId('canvas')).toHaveAttribute('data-camera-state','ready');
  await touch.getByRole('button',{name:'Lifecycle status',exact:true}).click();await touch.getByTestId('status-legend').waitFor();
  await touch.screenshot({path:folder+'/overview-touch.png'});evidence.images.push('overview-touch.png');
  evidence.overviewTouch={tiles:await touch.locator('[data-testid^="aspect-"]').count(),labels:await touch.locator('[data-edge-label-id]').count()};await touch.close();
  await writeFile('docs/embedding/trace-modes-preview.json',JSON.stringify(evidence,null,2)+'\n');console.log(evidence);
}finally{await browser.close();}
