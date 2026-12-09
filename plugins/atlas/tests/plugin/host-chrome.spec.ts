import {test,expect,type Page} from './fixtures';

// REQ-181: fresh sessions start collapsed below 1200px. Exercise the touch opener
// before checking the overview hint, which is rendered only inside the open inspector.
const openInspector=async(page:Page,hasTouch:boolean|undefined)=>{
  const inspector=page.getByRole('complementary',{name:'Selection inspector',exact:true});
  const collapsed=await page.evaluate(()=>window.innerWidth<1200);
  await expect(inspector).toHaveCount(collapsed?0:1);
  if(collapsed){
    const toggle=page.getByRole('button',{name:'Toggle inspector',exact:true});
    if(hasTouch)await toggle.tap();else await toggle.click();
  }
  await expect(inspector).toBeVisible();
};

for(const theme of ['light','dark'])test(`host chrome shares header, tokens and selection · ${theme}`,async({page,hasTouch},info)=>{
  const errors:string[]=[];page.on('pageerror',error=>errors.push(error.message));
  await page.goto(`/?hostChrome&theme=${theme}`);
  await expect(page.getByTestId('canvas')).toHaveAttribute('data-layout-state','ready');
  const slot=page.getByTestId('host-toolbar-slot');
  await expect(slot.getByRole('toolbar',{name:'Diagram controls'})).toBeVisible();
  await expect(slot.locator('[data-atlas-omnibox]')).toBeVisible();
  await expect(slot.getByRole('button',{name:'Read summary',exact:true})).toBeVisible();
  await expect(page.locator('.sidebar,.statusbar,.canvas-footer,.brand')).toHaveCount(0);
  await expect(page.locator('body')).not.toContainText('Spec Editor Viz');
  await expect(page.locator('body')).not.toContainText('KNOWLEDGE MAP');
  await expect(page.locator('body')).not.toContainText('Source captured in');
  for(const text of ['KNOWLEDGE ATLAS','Your knowledge, connected.','Follow the knowledge.','⌘'])await expect(page.locator('body')).not.toContainText(text);
  await expect(page.locator('.canvas-header')).toHaveCount(0);
  await openInspector(page,hasTouch);
  await expect(page.locator('.inspector-welcome')).toBeVisible();
  await expect(page.locator('.inspector-welcome')).toHaveText('Select an aspect or element to inspect its connections.');
  const colors=await page.evaluate(()=>{
    const token=(name:string)=>{const probe=document.createElement('i');probe.style.color=`var(${name})`;document.body.append(probe);const color=getComputedStyle(probe).color;probe.remove();return color;};
    const computed=(selector:string,prop:string)=>getComputedStyle(document.querySelector(selector)!).getPropertyValue(prop);
    return {surface:computed('.canvas-surface','background-color'),bg:token('--bg'),text:computed('.canvas-surface','color'),ink:token('--text'),button:computed('.voice-controls>button','background-color'),panel:token('--bg-panel'),buttonText:computed('.voice-controls>button','color'),mic:computed('.voice-mic','background-color'),accent:token('--accent'),micText:computed('.voice-mic','color'),onAccent:token('--on-accent'),input:computed('[data-atlas-omnibox]','background-color'),inputBg:token('--bg-input'),border:computed('.voice-controls>button','border-top-color'),hostBorder:token('--border')};
  });
  expect(colors.surface).toBe(colors.bg);expect(colors.text).toBe(colors.ink);expect(colors.button).toBe(colors.panel);expect(colors.buttonText).toBe(colors.ink);expect(colors.mic).toBe(colors.accent);expect(colors.micText).toBe(colors.onAccent);expect(colors.input).toBe(colors.inputBg);expect(colors.border).toBe(colors.hostBorder);
  const href=page.url();
  await page.getByRole('button',{name:'Host select ENT-001',exact:true}).click();
  await expect(page.locator('.inspector .selected-id')).toHaveText('ENT-001');
  await expect(page.getByTestId('canvas')).toHaveAttribute('data-camera-state','ready');
  await slot.locator('[data-atlas-omnibox]').focus();await page.keyboard.press('Escape');
  await expect(page.locator('.inspector')).toHaveCount(0);
  await page.getByRole('button',{name:'Project root',exact:true}).click();
  await expect(page.getByTestId('canvas')).toHaveAttribute('data-camera-state','ready');
  await expect(page.getByTestId('aspect-data_entities')).toBeVisible();
  await page.getByTestId('aspect-data_entities').click();
  await expect(page.getByTestId('host-selection')).toHaveText('data_entities');
  await page.evaluate(()=>(window as any).__atlasHarness.select(null));
  await expect(page.getByTestId('canvas')).toHaveAttribute('data-camera-state','ready');
  await expect(page.locator('.breadcrumbs')).toContainText('Project overview');
  expect(page.url()).toBe(href);
  await page.getByRole('button',{name:'Lifecycle status',exact:true}).click();
  const status=await page.locator('[data-testid="status-legend"] [data-status="confirmed"] i').evaluate(e=>getComputedStyle(e).backgroundColor);
  const ok=await page.evaluate(()=>{const p=document.createElement('i');p.style.color='var(--status-ok)';document.body.append(p);const c=getComputedStyle(p).color;p.remove();return c;});expect(status).toBe(ok);
  await expect.poll(()=>page.evaluate(()=>(window as any).__atlasHarness.metrics.diagnostics?.layoutMs)).not.toBeNull();
  expect(await page.evaluate(()=>(window as any).__atlasHarness.metrics.diagnostics.elements)).toBeGreaterThan(1000);
  await page.screenshot({path:`docs/embedding/screenshots/host-chrome-${theme}-${info.project.name}.png`,fullPage:true});
  await info.attach(`host-chrome-${theme}`,{body:await page.screenshot(),contentType:'image/png'});
  await page.getByRole('button',{name:'Mount / unmount',exact:true}).click();
  await expect(slot.locator('.voice-panel')).toHaveCount(0);
  expect(errors).toEqual([]);
});

test('host supplies neutral overview and empty-inspector text',async({page,hasTouch})=>{
  await page.goto('/?hostChrome&overviewTitle=Project%20model&emptyInspectorHint=Choose%20an%20item%20in%20the%20model%20tree.');
  await expect(page.getByTestId('canvas')).toHaveAttribute('data-layout-state','ready');
  await expect(page.locator('.breadcrumbs .crumb-root')).toHaveText('Project model');
  await expect(page.locator('.canvas-header')).toHaveCount(0);
  await openInspector(page,hasTouch);
  await expect(page.locator('.inspector-welcome')).toBeVisible();
  await expect(page.locator('.inspector-welcome')).toHaveText('Choose an item in the model tree.');
});
test('standalone chrome retains its identity',async({page})=>{
  await page.goto('/');
  await expect(page.getByTestId('canvas')).toHaveAttribute('data-layout-state','ready');
  await expect(page.locator('.canvas-header')).toContainText('KNOWLEDGE MAP');
  await expect(page.locator('.canvas-header h1')).toHaveText('Your knowledge, connected.');
  await page.getByRole('button',{name:'Toggle inspector',exact:true}).click();
  await expect(page.locator('.inspector-welcome')).toContainText('Follow the knowledge.');
  await expect(page.locator('.inspector-welcome .welcome-symbol')).toHaveText('⌘');
});
