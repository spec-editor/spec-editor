import {readConfig} from './config.mjs';
const config=readConfig();
import {chromium} from '@playwright/test';
import {readFileSync,writeFileSync,statSync,mkdirSync} from 'node:fs';
import {cpus,platform,arch} from 'node:os';
const browser=await chromium.launch();
try{
  const packet=JSON.parse(readFileSync(config.snapshotPath,'utf8'));
  for(const name of ['plugin-desktop','plugin-touch','plugin-desktop-main-thread','plugin-touch-main-thread']){
    const touch=name.includes('touch'),viewport=touch?{width:1180,height:820}:{width:1500,height:1000};
    const context=await browser.newContext({viewport,hasTouch:touch,isMobile:touch,deviceScaleFactor:touch?2:1}),page=await context.newPage();
    await page.goto(config.harnessOrigin+(name.endsWith('main-thread')?'/?mainCore':''));await page.getByTestId('aspect-data_entities').waitFor();await page.waitForFunction(()=>typeof window.__atlasHarness.metrics.firstRenderMs==='number');
    const metrics=await page.evaluate(()=>window.__atlasHarness.metrics);
    const report={measuredAt:new Date().toISOString(),...metrics,moduleBytes:statSync('dist-plugin/atlas.js').size,cssBytes:statSync('dist-plugin/atlas.css').size,wasmBytes:statSync('dist-plugin/viz_core_bg.wasm').size,environment:`${browser.version()} Chromium · ${name}`,viewport,machine:{platform:platform(),arch:arch(),cpu:cpus()[0].model},measurement:'new browser context, two-port production bundle; view mount to first aspect DOM, including snapshot callback clone, core init/compile/transport and layout; excludes preloaded JSON fetch and plugin import; no other test suites running',elements:packet.snapshot.elements.length,records:packet.snapshot.relationships.length,sourceRevision:packet.snapshot.revision};
    writeFileSync(`docs/embedding/${name}-metrics.json`,JSON.stringify(report,null,2)+'\n');console.log({name,firstRenderMs:report.firstRenderMs,wasm:report.core});
    if(name==='plugin-desktop'){mkdirSync('docs/embedding/screenshots',{recursive:true});await page.getByRole('navigation',{name:'Methodology aspects'}).getByRole('button',{name:/^Data Entities/}).click();await page.getByTestId('er-toolbar').waitFor();await page.waitForTimeout(350);await page.screenshot({path:'docs/embedding/screenshots/er-light.png'});
      await page.getByLabel('Search by ID or title',{exact:true}).fill('DSC-029');await page.locator('.search-results button').first().click();await page.getByTestId('element-STE-040').waitFor();await page.getByRole('button',{name:'Host theme',exact:true}).click();await page.waitForTimeout(350);await page.screenshot({path:'docs/embedding/screenshots/bpmn-dark.png'});
    }
    await context.close();
  }
}finally{await browser.close();}
