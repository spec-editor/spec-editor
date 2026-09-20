import { expect, test } from "@playwright/test";
import { Film } from "@spec-editor/e2e-kit";
import { openView } from "../tests/helpers.js";
import { attachFilm, filmOptions } from "./demo-helpers.js";

/**
 * Demo "Navigation: the Spec tree by aspect" — see SCENARIOS.md (S15).
 * The same walkthrough as `tests/s15-sidebar-navigation.spec.ts` (see its
 * module comment for the fixture details), just with captions and filmed.
 * The Agents/Ops-tab chapters are plugin-only and covered by the
 * plugin's own demo scenarios.
 */
test.use({ colorScheme: "dark" });

test("demo: S15 — navigation: the Spec tree by aspect", async ({ page }) => {
  const film = await Film.start(page, filmOptions("s15-sidebar-navigation"));

  // ── Chapter 1: "The aspect drives the tree" ─────────────────────────────
  await openView(page, "diagram");
  await page.waitForTimeout(300);
  await film.chapter("The aspect drives the tree", {
    description: "clicking the \"modules\" tree header expands the group and shows it on the diagram",
  });

  const modulesHeader = page.locator('[data-testid="tree-aspect-modules"]');
  await modulesHeader.waitFor({ state: "visible", timeout: 15_000 });
  await modulesHeader.hover();
  await page.waitForTimeout(300);
  await modulesHeader.click();
  await page.locator('[data-element-id="MOD-1"]').waitFor({ state: "visible", timeout: 10_000 });

  await page.locator(".diagram-viewport svg").waitFor({ state: "visible", timeout: 15_000 });
  film.poster();
  await page.waitForTimeout(800);

  // ── Chapter 2: "Filter and \"Only this aspect\"" ──────────────────────
  await film.chapter("Filter and \"Only this aspect\"");
  const filterInput = page.locator(".tree-search input");
  await filterInput.pressSequentially("MOD-1", { delay: 60 });
  await page.waitForTimeout(600);
  await filterInput.fill("");
  await page.waitForTimeout(300);

  await page.locator('[data-testid="tree-only-aspect-toggle"]').click();
  await page.waitForTimeout(700);
  await page.locator('[data-testid="tree-only-aspect-toggle"]').click();

  await film.overlay(
    `<div style="position:fixed;left:50%;bottom:56px;transform:translateX(-50%);padding:14px 26px;
       border-radius:999px;background:rgba(12,14,22,.92);color:#fff;
       font:500 24px/1 -apple-system,Segoe UI,Roboto,sans-serif">
       spec-editor 1.4 · S15</div>`,
    { hold: 2200 },
  );

  const result = await film.stop();
  await attachFilm(result);
  expect(result.seconds).toBeGreaterThan(2);
});
