import { expect, type Page } from '@playwright/test';
import { test } from './console-guard.js';
import { openElementViewByUrl } from './helpers.js';
import { atlasFixture } from './atlas-fixture.js';

/** @implements COM-2212 */
const inspector = (page: Page) => page.getByRole('complementary', { name: 'Selection inspector' });

test('COM-2212.reload_on_stale_revision: a refused delete reloads, shows what changed and repeats in one click @stale-revision-reload', async ({ page }, testInfo) => {
  test.setTimeout(120_000);
  await atlasFixture(page);
  await openElementViewByUrl(page, { time: 'design', media: 'image', view: 'atlas' });
  await expect(page.getByTestId('canvas')).toHaveAttribute('data-layout-state', 'ready');
  await page.getByRole('switch', { name: 'Edit', exact: true }).check();
  await expect(page.getByTestId('canvas')).toHaveAttribute('data-edit-state', 'ready');

  // An element is created, then changed by another client; the view deletes it carrying a revision older than that change.
  const id = await page.evaluate(async () => {
    const atlas = (window as any).__specEditor.atlas;
    const packet = await atlas.loadSnapshot();
    const mod = packet.snapshot.elements.find((e: any) => e.elementType === 'module') ?? packet.snapshot.elements[0];
    const newId = await atlas.editing.allocateId({ aspect: mod.aspect, elementType: mod.elementType });
    await atlas.editing.writeElement({ intent: 'create', id: newId, aspect: mod.aspect, elementType: mod.elementType, title: 'Stale target',
      status: 'draft', parent: mod.parent, tags: [], attributes: {}, expectedRevision: packet.snapshot.revision });
    return newId as string;
  });
  const staleRevision = await page.evaluate(async (i) => {
    const atlas = (window as any).__specEditor.atlas;
    const packet = await atlas.loadSnapshot(), detail = await atlas.loadElement(i);
    await atlas.editing.writeElement({ ...detail, id: i, title: 'Stale target (changed)', intent: 'update', expectedRevision: packet.snapshot.revision });
    return packet.snapshot.revision as string;
  }, id);

  let rewritten = false;
  await page.route('**/mcp', async route => {
    const body = route.request().postData() ?? '';
    if (!rewritten && body.includes('atlas_delete_element')) {
      rewritten = true;
      await route.continue({ postData: body.replace(/("expected_revision":\s*")[^"]*(")/, `$1${staleRevision}$2`) });
    } else await route.continue();
  });

  await page.locator('[data-atlas-omnibox]').fill(id);
  const result = page.locator('.search-results button').filter({ has: page.locator('code', { hasText: new RegExp(`^${id}$`) }) }).first();
  await expect(async () => {
    await result.click({ timeout: 5_000 });
    await expect(inspector(page).locator('.selected-id')).toHaveText(id, { timeout: 2_000 });
  }).toPass({ timeout: 30_000 });

  await inspector(page).getByRole('button', { name: 'Delete element', exact: true }).click();
  await page.getByRole('button', { name: `Confirm delete ${id}`, exact: true }).click();
  const notice = page.getByLabel('Changed elsewhere');
  await expect(notice).toContainText(id);
  await expect(notice).toContainText('Stale target (changed)');
  await testInfo.attach('stale-revision-notice', { body: await page.screenshot(), contentType: 'image/png' });

  await notice.getByRole('button', { name: 'Repeat', exact: true }).click();
  await expect(notice).toHaveCount(0);
  await expect.poll(() => page.evaluate(async (i) => (await (window as any).__specEditor.atlas.loadSnapshot())
    .snapshot.elements.some((e: any) => e.id === i), id)).toBe(false);
});
