import { expect, test } from "@playwright/test";
import { Film } from "@spec-editor/e2e-kit";
import { openView, step } from "../tests/helpers.js";
import { attachFilm, filmOptions } from "./demo-helpers.js";

/**
 * Demo "Trace map": the same walkthrough checked in
 * tests/s01-trace-map.spec.ts, but filmed as video — see SCENARIOS.md for
 * the given/when/then and SCENARIOS.md "How to run".
 */
test.use({ colorScheme: "dark" });

test("demo: S1 — Trace map", async ({ page }) => {
  const film = await Film.start(page, filmOptions("s01-trace-map"));

  await openView(page, "trace");
  await step(page, film, "Trace map", {
    description: "requirements → implementation → tests, health highlighting",
  });

  const onlyUnhealthy = page.getByRole("button", { name: "Only unhealthy" });
  await onlyUnhealthy.click();
  await page.waitForTimeout(400);
  await step(page, film, "Only unhealthy nodes");

  const nodes = page.locator('[data-testid="view-trace"] .react-flow__node');
  const mod1 = nodes.filter({ has: page.locator(".graph-node-card__id", { hasText: "MOD-1" }) });
  await mod1.hover();
  await page.waitForTimeout(400);
  await mod1.click();
  await page.waitForTimeout(500);
  await step(page, film, "Inspector: reason for the violation", {
    description: "MOD-1 broken by bug SRC-BUG-1",
  });
  film.poster();

  await film.overlay(
    `<div style="position:fixed;left:50%;bottom:56px;transform:translateX(-50%);padding:14px 26px;
       border-radius:999px;background:rgba(12,14,22,.92);color:#fff;
       font:500 24px/1 -apple-system,Segoe UI,Roboto,sans-serif">
       spec-editor · Trace map</div>`,
    { hold: 2200 },
  );

  const result = await film.stop();
  await attachFilm(result);
  expect(result.seconds).toBeGreaterThan(2);
});
