import {test,expect} from './fixtures';

test('an invalid element reports all fields while valid elements remain navigable',async({page})=>{
  let validId='';
  await page.route('**/snapshot.json',async route=>{
    const response=await route.fetch(),packet=await response.json();
    const invalid=packet.elements.find((e:{id:string})=>e.id==='ENT-001');
    invalid.projection={kind:'unsupported',primaryKey:'invalid',foreignKey:42};
    validId=packet.snapshot.elements.find((e:{id:string})=>e.id!=='ENT-001'&&e.id.startsWith('ENT-')).id;
    await route.fulfill({response,json:packet});
  });
  await page.goto('/');
  await expect(page.getByTestId('aspect-data_entities')).toBeVisible();
  const panel=page.locator('.atlas-validation-errors');
  await expect(panel).toBeVisible();
  await expect(panel.locator('li')).toHaveCount(3);
  for(const field of ['kind','primaryKey','foreignKey'])await expect(panel).toContainText('/projection/'+field);
  await expect(panel).toContainText('ENT-001');
  await page.getByLabel('Search by ID or title',{exact:true}).fill(validId);
  await page.locator('.search-results button').first().click();
  await expect(page.getByTestId('element-'+validId)).toBeVisible();
  await page.getByLabel('Search by ID or title',{exact:true}).fill('ENT-001');
  await expect(page.locator('.search-results button').filter({hasNotText:'Run command:'})).toHaveCount(0);
  await expect(page.getByTestId('element-ENT-001')).toHaveCount(0);
});

test('a broken snapshot envelope fails clearly as a whole',async({page})=>{
  await page.route('**/snapshot.json',async route=>{
    const response=await route.fetch(),packet=await response.json();
    delete packet.snapshot.projectName;
    await route.fulfill({response,json:packet});
  });
  await page.goto('/');
  // The plugin shell's error state replaces the canvas when the load fails (COM-1893).
  const error=page.locator('.se-atlas[data-state=error]');
  await expect(error).toContainText('Snapshot envelope');
  await expect(error).toContainText('projectName');
  await expect(page.getByTestId('canvas')).toHaveCount(0);
});

test('an inconsistent relationship is reported while valid records remain navigable',async({page})=>{
  await page.route('**/snapshot.json',async route=>{
    const response=await route.fetch(),packet=await response.json();
    packet.snapshot.relationships.push({...packet.snapshot.relationships[0],id:'DEPLOY-1:commit:abc1234:0',target:'missing-commit',unresolved:false});
    await route.fulfill({response,json:packet});
  });
  await page.goto('/');
  await expect(page.getByTestId('aspect-data_entities')).toBeVisible();
  const panel=page.locator('.atlas-validation-errors');
  await expect(panel).toContainText('DEPLOY-1:commit:abc1234:0');
  await expect(panel).toContainText('relationship.unresolved_matches_target');
  await page.getByLabel('Search by ID or title',{exact:true}).fill('ENT-001');
  await page.locator('.search-results button').first().click();
  await expect(page.getByTestId('element-ENT-001')).toBeVisible();
  await expect(page.locator('.boot-screen')).toHaveCount(0);
});
