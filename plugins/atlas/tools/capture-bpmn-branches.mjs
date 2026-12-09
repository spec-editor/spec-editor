import {readConfig} from './config.mjs';
const config=readConfig();
import {chromium} from '@playwright/test';
import {writeFileSync} from 'node:fs';
const browser=await chromium.launch();
try{
  const page=await browser.newPage({viewport:{width:1500,height:1000}});
  await page.goto(config.harnessOrigin+'/?scenarioFixture=complete&nextStep=many-to-many&debugLayout');
  await page.getByTestId('aspect-user_scenarios').waitFor();
  await page.getByLabel('Search by ID or title',{exact:true}).fill('DSC-BRANCH');await page.locator('.search-results button').first().click();
  await page.getByTestId('element-STE-ALT').waitFor();
  await page.waitForTimeout(400);await page.screenshot({path:'docs/embedding/screenshots/bpmn-branches.png'});
  const report=await page.evaluate(()=>{const h=window.__atlasHarness,a=h.debugAtlas;return {fixture:'crates/viz-core/fixtures/bpmn-branches.snapshot.json',routingFailures:a.bpmnRouteFailures,flowRecordIds:Object.keys(a.bpmnRoutes).filter(id=>['main-start','branch-alt','branch-parallel','join-main','join-alt','finish','main-parallel'].includes(id)),frame:a.tiles['DSC-BRANCH'].bounds,environment:h.metrics};});
  writeFileSync('docs/embedding/bpmn-branches-preview.json',JSON.stringify(report,null,2)+'\n');
  await page.goto(config.webOrigin+'/');await page.getByTestId('aspect-user_scenarios').waitFor();await page.getByLabel('Search by ID or title',{exact:true}).fill('DSC-029');await page.locator('.search-results button').first().click();await page.getByTestId('element-STE-040').waitFor();await page.waitForTimeout(400);await page.screenshot({path:'docs/screenshots/bpmn-scenario.png'});
}finally{await browser.close();}
