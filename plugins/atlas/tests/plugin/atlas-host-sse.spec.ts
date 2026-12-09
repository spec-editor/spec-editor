import {test,expect,type Page} from './fixtures';
// @implements REQ-155
const inspector=(page:Page)=>page.getByRole('complementary',{name:'Selection inspector'});
const camera=(page:Page)=>page.locator('.map-layer .react-flow__viewport').evaluate(e=>getComputedStyle(e).transform);

test('@atlas-host-sse external write_element arriving over SSE updates the atlas without a camera reset',async({page})=>{
  await page.goto('/');await expect(page.getByTestId('aspect-data_entities')).toBeVisible({timeout:30000});
  await page.getByLabel('Search by ID or title',{exact:true}).fill('ENT-001');await page.locator('.search-results button').first().click();
  await expect(inspector(page).locator('.selected-id')).toHaveText('ENT-001');await expect(page.getByTestId('element-ENT-001')).toBeVisible();await page.waitForTimeout(350);
  const world=()=>page.getByTestId('element-ENT-001').evaluate(e=>({x:e.getAttribute('data-world-x'),y:e.getAttribute('data-world-y')}));
  const before=await world(),view=await camera(page);
  // The delta below is what the A4 SSE stream delivers after an external write_element: a patch based on the current revision.
  await page.evaluate(async()=>{const m=(window as any).__atlasHarness.memory,p=m.packet;p.snapshot.elements.find((e:any)=>e.id==='ENT-001').title='Written over SSE';p.snapshot.revision='sse-write-1';await m.externalDelta(p);});
  await expect(inspector(page).getByRole('heading',{name:'Written over SSE',exact:true})).toBeVisible();
  await expect(inspector(page).locator('.selected-id')).toHaveText('ENT-001');
  expect(await world()).toEqual(before);expect(await camera(page)).toBe(view);
});
