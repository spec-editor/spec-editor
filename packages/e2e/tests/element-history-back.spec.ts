import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView, selectFromElementTree, step } from "./helpers.js";

/**
 * @implements COM-1837 — push_element_history / restore_from_history: opening
 * an element or moving to another is one history entry; Back and Forward
 * restore the element from the URL, and the URL equals the screen state.
 */
test("element navigation is browser history @element-history-back", async ({ page }) => {
  await openView(page, "diagram");
  const elementParam = () => new URL(page.url()).searchParams.get("element");
  // The tree is filtered by the last search, so name the id before looking for its row.
  const selected = async (id: string) => {
    await page.locator(".tree-search input").fill(id);
    return page.locator(".element-item.selected", { hasText: id });
  };
  expect(elementParam()).toBeNull();

  await selectFromElementTree(page, "MOD-1");
  await expect.poll(elementParam).toBe("MOD-1");
  await step(page, null, "Element X opened");

  await selectFromElementTree(page, "IMP-1");
  await expect.poll(elementParam).toBe("IMP-1");
  await step(page, null, "Element Y opened");

  await page.goBack();
  await expect.poll(elementParam).toBe("MOD-1");
  await expect(await selected("MOD-1")).toHaveCount(1);
  await step(page, null, "Back shows X");

  await page.goBack();
  await expect.poll(elementParam).toBeNull();
  await page.locator(".tree-search input").fill("");
  await expect(page.locator(".element-item.selected")).toHaveCount(0);
  await step(page, null, "Back shows view A without element");

  await page.goForward();
  await expect.poll(elementParam).toBe("MOD-1");
  await expect(await selected("MOD-1")).toHaveCount(1);
  await step(page, null, "Forward shows X");
});
