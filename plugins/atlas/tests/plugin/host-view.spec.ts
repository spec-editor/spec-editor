import {expect,test,type Page} from './fixtures';

const traceId='scenario-investigation';
const direct=`hostChrome&prepared&initialView=${traceId}&initialRepresentation=traces`;
const changes=(page:Page)=>page.evaluate(()=>(window as any).__atlasHarness.preparedControl.changes);
const switcher=(page:Page)=>page.getByRole('group',{name:'Representation',exact:true});
async function open(page:Page,query=direct){
  await page.goto('/?'+query);
  await expect(page.getByTestId('canvas')).toHaveAttribute('data-layout-state','ready');
  await page.getByRole('button',{name:'More canvas tools',exact:true}).click();
  await expect(page.getByTestId('prepared-investigation')).toBeVisible({timeout:30000});
}

test('host opens its prepared view directly in traces without a separate view or import UI',async({page})=>{
  await open(page);await expect(page.getByTestId('trace-workspace')).toBeVisible();
  await expect(page.getByTestId('trace-card-DSC-029')).toBeVisible();
  await expect(switcher(page).getByRole('button',{name:'Scenario traces',exact:true})).toHaveAttribute('aria-pressed','true');
  expect(await changes(page)).toEqual([{viewId:traceId,representation:'traces'}]);
  expect(await page.evaluate(()=>(window as any).__atlasHarness.preparedControl.calls)).toBe(1);
  expect(await page.evaluate(()=>(window as any).__atlasHarness.views.map((view:any)=>view.id))).toEqual(['atlas']);
  await expect(page.getByRole('button',{name:'Prepared views',exact:true})).toHaveCount(0);
  await expect(page.getByTestId('host-view-report')).toHaveCount(0);
});

test('internal switches, Atlas Back and closing the view notify the host in order',async({page})=>{
  await open(page);await expect(page.getByTestId('trace-workspace')).toBeVisible();
  await switcher(page).getByRole('button',{name:'Knowledge map',exact:true}).click();
  await expect(page.getByTestId('trace-workspace')).toBeHidden();
  await page.getByRole('button',{name:'Back',exact:true}).click();
  await expect(page.getByTestId('trace-workspace')).toBeVisible();
  await page.getByRole('button',{name:'Close investigation',exact:true}).click();
  await expect(page.getByTestId('prepared-investigation')).toBeHidden();
  expect(await changes(page)).toEqual([
    {viewId:traceId,representation:'traces'},{viewId:traceId,representation:'map'},
    {viewId:traceId,representation:'traces'},{viewId:null,representation:'map'},
  ]);
});

test('unavailable representation opens the requested view in map and reports why',async({page})=>{
  await open(page,'hostChrome&prepared&initialView=scenario-context&initialRepresentation=traces');
  await expect(page.getByTestId('prepared-investigation')).toHaveAttribute('data-view-id','scenario-context');
  await expect(page.getByTestId('trace-workspace')).toBeHidden();
  await expect(page.getByTestId('host-view-report')).toContainText('“traces” is unavailable');
  await expect(page.getByTestId('host-view-report')).toContainText('Using map');
  await expect(page.getByTestId('element-DSC-029')).toBeVisible();
  expect(await changes(page)).toEqual([{viewId:'scenario-context',representation:'map'}]);
  await page.getByRole('button',{name:'Dismiss view report',exact:true}).click();
  await expect(page.getByTestId('host-view-report')).toHaveCount(0);
});

test('controlled switches synchronize the menu URL and browser Back/Forward without callback loops',async({page})=>{
  await open(page,direct+'&controlled&syncView&view=trace');
  await expect(page.getByTestId('trace-workspace')).toBeVisible();
  await switcher(page).getByRole('button',{name:'Knowledge map',exact:true}).click();
  await expect(page.getByTestId('trace-workspace')).toBeHidden();
  await expect(page.getByTestId('host-representation')).toHaveText('map');
  await expect(page).toHaveURL(/view=atlas/);
  const notified=await changes(page);
  expect(notified).toEqual([{viewId:traceId,representation:'traces'},{viewId:traceId,representation:'map'}]);
  await page.goBack();await expect(page).toHaveURL(/view=trace/);
  await expect(page.getByTestId('trace-workspace')).toBeVisible();
  await page.goForward();await expect(page).toHaveURL(/view=atlas/);
  await expect(page.getByTestId('trace-workspace')).toBeHidden();
  expect(await changes(page)).toEqual(notified);
});

test('a controlled value wins over initialView and remains displayed until the host accepts a request',async({page})=>{
  await open(page,direct+'&controlled&controlledRepresentation=map&declineViewChanges');
  await expect(switcher(page).getByRole('button',{name:'Knowledge map',exact:true})).toHaveAttribute('aria-pressed','true');
  expect(await changes(page)).toEqual([{viewId:traceId,representation:'map'}]);
  await switcher(page).getByRole('button',{name:'Scenario traces',exact:true}).click();
  await expect.poll(()=>changes(page)).toEqual([{viewId:traceId,representation:'map'},{viewId:traceId,representation:'traces'}]);
  await expect(page.getByTestId('trace-workspace')).toBeHidden();
  await expect(switcher(page).getByRole('button',{name:'Knowledge map',exact:true})).toHaveAttribute('aria-pressed','true');
  await page.evaluate(()=>(window as any).__atlasHarness.representation('traces'));
  await expect(page.getByTestId('trace-workspace')).toBeVisible();
  expect((await changes(page)).length).toBe(2);
  await page.evaluate(()=>(window as any).__atlasHarness.representation('coverage'));
  await expect(page.getByTestId('trace-workspace')).toBeHidden();
  await expect(page.getByTestId('host-view-report')).toContainText('“coverage” is unavailable');
  await expect.poll(()=>changes(page)).toEqual([{viewId:traceId,representation:'map'},{viewId:traceId,representation:'traces'},{viewId:traceId,representation:'map'}]);
});

test('static API defaults can launch a methodology view without view-prop overrides',async({page})=>{
  await open(page,direct+'&apiViewOptions');
  await expect(page.getByTestId('trace-workspace')).toBeVisible();
  expect(await changes(page)).toEqual([{viewId:traceId,representation:'traces'}]);
});

test('missing, stale or failing catalogs leave the project map usable and report the fallback',async({page})=>{
  for(const query of [
    'hostChrome&initialView=missing&initialRepresentation=traces',
    direct+'&stalePrepared',direct+'&preparedError',
  ]){
    await page.goto('/?'+query);
    await expect(page.getByTestId('host-view-report')).toContainText('Could not open view',{timeout:30000});
    await expect(page.getByTestId('aspect-data_entities')).toBeVisible();
    await expect(page.getByTestId('prepared-investigation')).toHaveCount(0);
    expect(await changes(page)).toEqual([{viewId:null,representation:'map'}]);
  }
});

test('unmount cancels an initial prepared load and remount resolves it once',async({page})=>{
  await page.goto('/?'+direct+'&preparedDelay=900');
  await expect.poll(()=>page.evaluate(()=>(window as any).__atlasHarness?.preparedControl.calls??0)).toBe(1);
  await page.getByRole('button',{name:'Mount / unmount',exact:true}).click();
  await page.waitForTimeout(1100);expect(await changes(page)).toEqual([]);
  await page.getByRole('button',{name:'Mount / unmount',exact:true}).click();
  await expect(page.getByTestId('trace-workspace')).toBeVisible({timeout:30000});
  expect(await changes(page)).toEqual([{viewId:traceId,representation:'traces'}]);
});
