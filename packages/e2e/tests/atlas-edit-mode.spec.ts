import { expect, type Locator, type Page } from '@playwright/test';
import { test } from './console-guard.js';
import { openElementViewByUrl } from './helpers.js';
import { atlasFixture } from './atlas-fixture.js';

/** @implements COM-1532 */
const inspector = (page: Page) => page.getByRole('complementary', { name: 'Selection inspector' });
const camera = (page: Page) => page.locator('.map-layer .react-flow__viewport').evaluate(e => getComputedStyle(e).transform);
async function ready(page: Page) {
  await expect(page.getByTestId('canvas')).toHaveAttribute('data-layout-state', 'ready');
  await expect(page.getByTestId('canvas')).toHaveAttribute('data-camera-state', 'ready');
  await expect(page.getByTestId('canvas')).toHaveAttribute('data-edit-state', 'ready');
}
async function reveal(page: Page, id: string) {
  // The analyst action precedes element suggestions. Pick the element by ID.
  // The popover is rebuilt while the model loads after a reload and can drop the query,
  // so each attempt re-enters the query and re-resolves the result before clicking.
  const result = page.locator('.search-results button').filter({
    has: page.locator('code', { hasText: new RegExp(`^${id}$`) }),
  }).first();
  await expect(async () => {
    await page.locator('[data-atlas-omnibox]').fill(id);
    await expect(result).toBeVisible({ timeout: 2_000 });
    await result.click({ timeout: 3_000 });
    await expect(inspector(page).locator('.selected-id')).toHaveText(id, { timeout: 2_000 });
  }).toPass({ timeout: 30_000 });
  await ready(page);
}
async function drag(page: Page, selector: string) {
  const box = (await page.locator(selector).boundingBox())!;
  await page.mouse.move(box.x + box.width / 2, box.y + 20);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width / 2 + 45, box.y + 50, { steps: 12 });
  await page.mouse.up();
}

test('Edit gates writes and node dragging, preserves camera and session state, and follows SSE @atlas-edit-mode', async ({ page }) => {
  test.setTimeout(120_000);
  await atlasFixture(page);
  await openElementViewByUrl(page, { time: 'design', media: 'image', view: 'atlas' });
  const toggle = page.getByRole('switch', { name: 'Edit', exact: true });
  await expect(toggle).not.toBeChecked();
  await reveal(page, 'MOD-1');
  await expect(inspector(page).getByRole('button', { name: 'Edit element', exact: true })).toHaveCount(0);
  const node = '[data-testid="element-MOD-1"]';
  const world = () => page.locator(node).evaluate(e => ({ x: e.getAttribute('data-world-x'), y: e.getAttribute('data-world-y') }));
  const originalTitle = await page.evaluate(async () => (await (window as any).__specEditor.atlas.loadElement('MOD-1')).title as string);
  const before = await world(), initialCamera = await camera(page);
  await drag(page, node);
  expect(await world()).toEqual(before);
  await expect.poll(() => camera(page)).not.toBe(initialCamera);
  const navigationCamera = await camera(page);
  const refused = await page.evaluate(async () => {
    try { await (window as any).__specEditor.atlas.editing.deleteElement({ id: 'MOD-1', expectedRevision: 'unused' }); return false; }
    catch (e) { return String(e).includes('Switch Edit on'); }
  });
  expect(refused).toBe(true);
  await toggle.check();
  await ready(page);
  expect(await camera(page)).toBe(navigationCamera);
  await inspector(page).getByRole('button', { name: 'Edit element', exact: true }).click();
  await inspector(page).getByLabel('Element title', { exact: true }).fill('Atlas edited module');
  await inspector(page).getByRole('button', { name: 'Save element', exact: true }).click();
  await expect(inspector(page).getByRole('heading', { name: 'Atlas edited module', exact: true })).toBeVisible();
  await ready(page);
  await drag(page, node);
  await ready(page);
  await expect.poll(world).not.toEqual(before);
  const pinned = await world(), pinnedCamera = await camera(page);
  await toggle.uncheck();
  await ready(page);
  expect(await world()).toEqual(pinned);
  expect(await camera(page)).toBe(pinnedCamera);
  await toggle.check();
  expect(await camera(page)).toBe(pinnedCamera);
  expect(await page.evaluate(() => (window as any).__atlasEmbeddingTest.mounts)).toBe(1);
  await page.reload();
  await expect(toggle).toBeChecked();
  await reveal(page, 'MOD-1');
  await expect.poll(world).toEqual(pinned);

  // External write goes through the host tool, then reaches the canvas via the real SSE subscription.
  const externalCamera = await camera(page);
  await page.evaluate(async () => {
    const atlas = (window as any).__specEditor.atlas;
    const packet = await atlas.loadSnapshot(), detail = await atlas.loadElement('MOD-1');
    await atlas.editing.writeElement({ ...detail, id: 'MOD-1', title: 'External SSE module', intent: 'update', expectedRevision: packet.snapshot.revision });
  });
  await expect(inspector(page).getByRole('heading', { name: 'External SSE module', exact: true })).toBeVisible();
  await ready(page);
  expect(await camera(page)).toBe(externalCamera);
  expect(await world()).toEqual(pinned);

  // The stand is shared with later specs: put the module title back.
  await page.evaluate(async (title) => {
    const atlas = (window as any).__specEditor.atlas;
    const packet = await atlas.loadSnapshot(), detail = await atlas.loadElement('MOD-1');
    await atlas.editing.writeElement({ ...detail, id: 'MOD-1', title, intent: 'update', expectedRevision: packet.snapshot.revision });
  }, originalTitle);
});

/** @implements COM-1532: check the fields themselves, since the Atlas root clips overflow. */
async function expectFieldsToFit(container: Locator) {
  expect(await container.evaluate(root => {
    const bounds = root.getBoundingClientRect();
    return [...root.querySelectorAll('input, select, textarea, button')].filter(field => {
      const rect = field.getBoundingClientRect();
      return rect.width && rect.height && (rect.left < bounds.left - 1 || rect.right > bounds.right + 1);
    }).map(field => field.getAttribute('aria-label') || field.textContent);
  })).toEqual([]);
  expect(await container.evaluate(root => root.scrollWidth - root.clientWidth)).toBeLessThanOrEqual(1);
}

for (const theme of ['light', 'dark']) {
  test(`narrow container keeps edit controls, fields and spoken text usable in ${theme} @atlas-edit-mode`, async ({ page }) => {
    await page.addInitScript(t => localStorage.setItem('theme', t), theme);
    await openElementViewByUrl(page, { time: 'design', media: 'image', view: 'atlas' });
    await ready(page);
    await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
    // A narrow container inside a desktop viewport also needs responsive layout.
    await page.getByTestId('view-atlas').evaluate(e => { e.style.width = '380px'; });
    await page.locator('#atlas-toolbar-host').evaluate(e => { (e as HTMLElement).style.maxWidth = '380px'; });
    const toggle = page.getByRole('switch', { name: 'Edit', exact: true });
    await expect(toggle).toBeVisible();
    expect((await toggle.boundingBox())!.width).toBeLessThan(30);
    await toggle.check();
    await reveal(page, 'MOD-1');
    await inspector(page).getByRole('button', { name: 'Edit element', exact: true }).click();
    const title = inspector(page).getByLabel('Element title', { exact: true });
    await expect(title).toBeVisible();
    await title.fill('A long title in a narrow editor '.repeat(20));
    await expectFieldsToFit(inspector(page).locator('.atlas-element-editor'));
    // Dialogs must use the embedded Atlas width, even on a desktop viewport.
    for (const name of ['Create element', 'Connect elements']) {
      await page.getByRole('button', { name, exact: true }).click();
      const dialog = page.getByRole('dialog', { name, exact: true });
      await expect(dialog).toBeVisible();
      expect((await dialog.boundingBox())!.width).toBeLessThanOrEqual(380);
      await expectFieldsToFit(dialog);
      await dialog.getByRole('button', { name: `Close ${name}`, exact: true }).click();
    }
    const overflow = await page.getByTestId('view-atlas').evaluate(e => e.scrollWidth > e.clientWidth);
    expect(overflow).toBe(false);
    await page.getByRole('button', { name: 'Read summary', exact: true }).click();
    await expect(page.getByTestId('voice-message')).not.toBeEmpty();
    await page.getByRole('button', { name: 'Conversation', exact: true }).click();
    await page.getByRole('combobox', { name: 'Speech input', exact: true }).selectOption('demo');
    await expectFieldsToFit(page.locator('.voice-expanded'));
    // Trailing punctuation is accepted by the real command interpreter and
    // retained verbatim in the transcript, exercising wrapping and scrolling.
    const utterance = 'show links' + '.'.repeat(400);
    await page.locator('[data-atlas-omnibox]').fill(utterance);
    const mic = page.getByTestId('push-to-talk');
    await mic.dispatchEvent('keydown', { key: 'Enter' });
    await mic.dispatchEvent('keyup', { key: 'Enter' });
    await expect(page.getByTestId('speech-transcript')).toHaveText(utterance);
    await page.getByRole('button', { name: 'Conversation', exact: true }).click();
    await expect(page.getByTestId('speech-transcript')).toBeVisible();
    const message = page.getByTestId('voice-message');
    await expect(message).toHaveCSS('pointer-events', 'auto');
    expect(await message.evaluate(e => e.scrollWidth - e.clientWidth)).toBeLessThanOrEqual(1);
    await message.hover();
    await page.mouse.wheel(0, 600);
    await expect.poll(() => message.evaluate(e => e.scrollTop)).toBeGreaterThan(0);
    await page.screenshot({ path: test.info().outputPath(`atlas-narrow-${theme}.png`) });
  });
}
