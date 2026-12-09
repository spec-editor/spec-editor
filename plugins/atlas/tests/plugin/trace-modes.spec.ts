import {test,expect,type Page} from './fixtures';
const inspector=(page:Page)=>page.getByRole('complementary',{name:'Selection inspector'});
async function boot(page:Page,query='overlays&coverage=full'){await page.goto('/?'+query);await expect(page.getByTestId('aspect-data_entities')).toBeVisible({timeout:30000});}
async function open(page:Page,id:string){await page.getByLabel('Search by ID or title',{exact:true}).fill(id);await page.locator('.search-results button').first().click();await expect(inspector(page).locator('.selected-id')).toHaveText(id);await expect(page.getByTestId('element-'+id).or(page.getByTestId('property-'+id)).first()).toBeVisible();await page.waitForTimeout(350);}
const ring=(page:Page,id:string)=>page.getByTestId(id).locator('.atlas-tile-overlay');
async function overlays(page:Page){for(const name of ['Swarm fixture','Changes fixture','Breakpoints fixture'])await page.getByRole('button',{name,exact:true}).click();}

test('Cycle-shaped hooks merge rings, sum folded badges, expose canonical model and navigate through overlay inspector',async({page})=>{
  const errors:string[]=[];page.on('pageerror',error=>errors.push(error.message));await boot(page);await overlays(page);
  const aspect=ring(page,'aspect-data_entities');await expect(aspect).toHaveAttribute('data-overlay-children','3');await expect(aspect).toContainText('🐞 9');await expect(aspect).toContainText('3 marked');await expect(aspect).toHaveCSS('border-top-color','rgb(180, 90, 22)');
  await expect(aspect.locator('[title]')).toHaveAttribute('title',/FIE-001/);
  const model=await page.evaluate(()=>{const h=(window as any).__atlasHarness;return {nodes:h.metrics.overlayModel.nodes.map((n:any)=>n.id),edges:h.metrics.overlayModel.edges.map((e:any)=>e.id),expectedNodes:h.memory.packet.snapshot.elements.map((e:any)=>e.id),expectedEdges:h.memory.packet.snapshot.relationships.map((e:any)=>e.id)};});
  expect(model.nodes).toEqual(model.expectedNodes);expect(model.edges).toEqual(model.expectedEdges);expect(model.nodes).toContain('FIE-001');
  await open(page,'ENT-001');await open(page,'FIE-001');await expect(ring(page,'element-ENT-001')).toHaveCSS('border-top-style','dashed');await expect(ring(page,'element-ENT-001')).toContainText('🐞 2');await expect(ring(page,'element-ENT-001')).toHaveAttribute('data-overlay-children','0');
  await expect(page.getByTestId('property-FIE-001').locator('.atlas-member-overlay')).toContainText('🐞 4');
  const slot=page.getByRole('region',{name:'Changes fixture inspector'});await expect(slot).toBeVisible();expect(await inspector(page).evaluate(element=>{const overlay=element.querySelector('.atlas-overlay-inspector')!,heading=element.querySelector('h2')!;return Boolean(overlay.compareDocumentPosition(heading)&Node.DOCUMENT_POSITION_FOLLOWING);})).toBe(true);
  await slot.getByRole('button',{name:'Open related ENT-002',exact:true}).click();await expect(inspector(page).locator('.selected-id')).toHaveText('ENT-002');await page.getByRole('button',{name:'Back',exact:true}).click();await expect(inspector(page).locator('.selected-id')).toHaveText('FIE-001');expect(errors).toEqual([]);
});
test('removing and restoring registered hooks preserves hook order and removes stale rings without losing other fields',async({page})=>{
  const errors:string[]=[];page.on('pageerror',error=>errors.push(error.message));await boot(page);await overlays(page);await open(page,'ENT-001');await open(page,'FIE-001');
  await page.getByRole('button',{name:'Remove Changes overlay',exact:true}).click();await expect(ring(page,'element-ENT-001')).toHaveCSS('border-top-color','rgb(36, 93, 165)');await expect(ring(page,'element-ENT-001')).toContainText('🐞 2');await expect(page.getByRole('region',{name:'Changes fixture inspector'})).toHaveCount(0);
  await page.getByRole('button',{name:'Restore Changes overlay',exact:true}).click();await page.getByRole('button',{name:'Changes fixture',exact:true}).click();await expect(ring(page,'element-ENT-001')).toHaveCSS('border-top-color','rgb(180, 90, 22)');expect(errors).toEqual([]);
});
test('status layer counts folded canonical fields and adapts low-contrast host tokens in light and dark themes',async({page})=>{
  await boot(page);const layout=await page.getByTestId('layout-status').innerText();await page.evaluate(()=>{document.documentElement.style.setProperty('--status-warn','#ffffff');document.documentElement.style.setProperty('--status-ok','#172630');});
  await page.getByRole('button',{name:'Lifecycle status',exact:true}).click();await expect(page.getByTestId('status-legend')).toBeVisible();
  const expected=await page.evaluate(()=>{const s=(window as any).__atlasHarness.memory.packet.snapshot;return {total:s.elements.length,data:s.elements.filter((e:any)=>e.aspect==='data_entities').length};});
  await expect(page.getByTestId('aspect-data_entities').getByTestId('tile-status')).toHaveAttribute('data-status-total',String(expected.data));
  const total=await page.getByTestId('status-legend').locator('b').evaluateAll(nodes=>nodes.reduce((sum,node)=>sum+Number(node.textContent),0));expect(total).toBe(expected.total);
  const contrast=()=>page.getByTestId('status-legend').evaluate(element=>{
    const rgb=(value:string)=>(value.match(/[\d.]+/g)??[]).slice(0,3).map(Number);
    const lum=(c:number[])=>c.map(x=>{x/=255;return x<=.04045?x/12.92:((x+.055)/1.055)**2.4;}).reduce((sum,x,i)=>sum+x*[.2126,.7152,.0722][i],0);
    const root=element.closest('.se-atlas')!,probe=document.createElement('span');probe.style.backgroundColor='var(--atlas-surface)';root.append(probe);const bg=rgb(getComputedStyle(probe).backgroundColor);probe.remove();
    return [...element.querySelectorAll('i')].map(swatch=>{const color=rgb(getComputedStyle(swatch).backgroundColor),wash=color.map((x,i)=>x*.08+bg[i]*.92),a=lum(color),b=lum(wash);return (Math.max(a,b)+.05)/(Math.min(a,b)+.05);});
  });
  await expect.poll(async()=>Math.min(...await contrast())).toBeGreaterThanOrEqual(3);
  await page.getByRole('button',{name:'Host theme',exact:true}).click();await expect(page.locator('.se-atlas')).toHaveAttribute('data-theme','dark');await expect.poll(async()=>Math.min(...await contrast())).toBeGreaterThanOrEqual(3);
  await open(page,'FIE-001');await expect(page.getByTestId('property-FIE-001').locator('.atlas-member-status')).toBeVisible();expect(await page.getByTestId('layout-status').innerText()).toBe(layout);
  await page.getByRole('button',{name:'Lifecycle status',exact:true}).click();await expect(page.getByTestId('tile-status')).toHaveCount(0);
});
test('open coverage follows report rules and coordinates selection, map jumps and Back',async({page})=>{
  await boot(page);await page.getByRole('button',{name:'Load coverage',exact:true}).click();const workspace=page.getByTestId('coverage-workspace');await expect(workspace).toBeVisible();
  await expect(page.getByTestId('host-coverage-cell-REQ-002-implemented')).toHaveText('0');await expect(page.getByTestId('host-coverage-cell-REQ-001-implemented')).toHaveText('1');await expect(page.getByTestId('host-coverage-cell-REQ-001-tested')).toHaveText('1');await expect(page.getByTestId('host-coverage-cell-REQ-001-acceptance-passed')).toHaveText('1');await expect(page.getByTestId('host-coverage-cell-REQ-001-stale-paths')).toHaveText('1');
  await page.getByTestId('host-coverage-cell-REQ-002-implemented').click();await expect(inspector(page).locator('.selected-id')).toHaveText('REQ-002');await expect(inspector(page)).toContainText('not proof that code does not exist');
  await inspector(page).getByRole('button',{name:'Open REQ-002 in map ↗',exact:true}).first().click();await expect(workspace).toBeHidden();await expect(page.getByTestId('element-REQ-002')).toBeVisible();await page.getByRole('button',{name:'Back',exact:true}).click();await expect(workspace).toBeVisible();await expect(page.getByTestId('host-coverage-cell-REQ-002-implemented')).toHaveAttribute('aria-pressed','true');
  await workspace.getByText('Model / code divergence sections',{exact:true}).click();await expect(workspace).toContainText('src/missing-handler.rs');await expect(workspace).toContainText('REMOVED-404');await expect(workspace).toContainText('2 / 5 files');
  expect(await page.evaluate(()=>(window as any).__atlasHarness.coverageControl.calls)).toEqual([null]);
});
test('coverage aspect requests, partial data and unavailable host capability remain explicit',async({page})=>{
  await boot(page,'coverage=partial');await page.getByRole('button',{name:'Load coverage',exact:true}).click();await expect(page.getByTestId('host-coverage-cell-REQ-002-implemented')).toHaveText('Not loaded');await expect(page.getByTestId('host-coverage-cell-REQ-001-stale-paths')).toHaveText('Not loaded');await expect(page.locator('.host-coverage-table [data-kind=missing]')).toHaveCount(0);
  await page.getByLabel('Coverage scope',{exact:true}).selectOption('data_entities');await page.getByRole('button',{name:'Load coverage',exact:true}).click();await expect(page.getByTestId('coverage-workspace')).toContainText('No top-level requirements');expect(await page.evaluate(()=>(window as any).__atlasHarness.coverageControl.calls)).toEqual([null,'data_entities']);
  await page.goto('/');await expect(page.getByRole('button',{name:'Load coverage · unavailable',exact:true})).toBeDisabled();await expect(page.getByRole('button',{name:'Load coverage · unavailable',exact:true})).toHaveAttribute('title',/not provided loadCoverage/);
});
test('coverage failures preserve prior data; revisions and late responses never assert old findings as current',async({page})=>{
  await boot(page,'coverage=full');await page.getByRole('button',{name:'Load coverage',exact:true}).click();await expect(page.getByTestId('host-coverage-cell-REQ-002-implemented')).toHaveText('0');
  await page.evaluate(()=>(window as any).__atlasHarness.coverageControl.mode='error');await page.getByRole('button',{name:'Load coverage',exact:true}).click();await expect(page.getByRole('alert')).toContainText('Harness coverage refused');await expect(page.getByTestId('host-coverage-cell-REQ-002-implemented')).toHaveText('0');
  await page.evaluate(async()=>{const h=(window as any).__atlasHarness;await h.memory.externalTitle('ENT-001','External revision for coverage');});await expect(page.getByTestId('coverage-workspace')).toContainText('not loaded for this model revision');await expect(page.getByTestId('host-coverage-cell-REQ-002-implemented')).toHaveCount(0);
  await page.evaluate(()=>{const c=(window as any).__atlasHarness.coverageControl;c.mode='full';c.delayMs=800;});await page.getByRole('button',{name:'Load coverage',exact:true}).click();await page.getByRole('button',{name:/Project overview/}).click();await page.waitForTimeout(1300);await expect(page.getByTestId('coverage-workspace')).toBeHidden();
});
test('external decorations work with an unknown methodology without altering layout',async({page})=>{
  await boot(page,'overlays&generic');await overlays(page);await expect(ring(page,'aspect-data_entities')).toContainText('🐞 9');await open(page,'ENT-001');await expect(page.getByTestId('element-ENT-001')).toHaveAttribute('data-notation','generic');const fieldVisible=await page.getByTestId('element-FIE-001').isVisible();await expect(ring(page,'element-ENT-001')).toContainText(fieldVisible?'🐞 2':'🐞 6');if(fieldVisible)await expect(ring(page,'element-FIE-001')).toContainText('🐞 4');
});

test('missing acceptance_counts leaves both acceptance columns Not loaded without hiding implementation findings',async({page})=>{
  await boot(page,'coverage=no-acceptance');await page.getByRole('button',{name:'Load coverage',exact:true}).click();
  await expect(page.getByTestId('host-coverage-cell-REQ-001-implemented')).toHaveText('1');
  await expect(page.getByTestId('host-coverage-cell-REQ-002-implemented')).toHaveText('0');
  for(const column of ['tested','acceptance-passed'])await expect(page.getByTestId('host-coverage-cell-REQ-001-'+column)).toHaveText('Not loaded');
});
