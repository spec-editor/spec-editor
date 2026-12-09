import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView, step } from "./helpers.js";

/**
 * S34 — the UI language is English (REQ-072): no Cyrillic on the main view
 * and none in UI source literals.
 *
 * @implements REQ-072
 */
const SRC = path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "frontend", "src");

function uiSources(dir: string): string[] {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap((d) => {
    const p = path.join(dir, d.name);
    if (d.isDirectory()) return d.name === "__tests__" ? [] : uiSources(p);
    return /\.(tsx?|json)$/.test(d.name) && !/\.test\./.test(d.name) ? [p] : [];
  });
}

test("S34 UI source has no Cyrillic literals @english-only", () => {
  const bad = uiSources(SRC).filter((f) =>
    fs.readFileSync(f, "utf8").split("\n").some((l) => /[\u0400-\u04FF]/.test(l) && !/^\s*(\/\/|\*|\/\*)/.test(l)),
  );
  expect(bad, `Cyrillic literals in: ${bad.join(", ")}`).toEqual([]);
});

test("S34 the main view shows only English @english-only", async ({ page }) => {
  await openView(page, "trace");
  const text = await page.locator("body").innerText();
  expect(text).not.toMatch(/[\u0400-\u04FF]/);
  await step(page, null, "english-only", { description: "main view, English only" });
});
