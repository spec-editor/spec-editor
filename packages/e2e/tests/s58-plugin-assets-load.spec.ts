import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { OSS_ELEMENT_VIEW_AXES, openElementViewByUrl } from "./helpers.js";

/**
 * S58 — the plugin's own assets (the files its frontend manifest lists) load on
 * every axis view: no response with status >= 400 and no request that fails
 * (Chrome reports a blocked 404 as ERR_BLOCKED_BY_ORB).
 *
 * @implements COM-912
 */
for (const { time, media, viewTestId } of OSS_ELEMENT_VIEW_AXES) {
  test(`S58 plugin assets load without 404 or ORB on ${time} × ${media} @plugin-assets`, async ({ page }) => {
    const bad: string[] = [];
    const isPluginAsset = (url: string) => /\/plugins?\//.test(new URL(url).pathname);
    page.on("response", (r) => {
      if (isPluginAsset(r.url()) && r.status() >= 400) bad.push(`${r.status()} ${r.url()}`);
    });
    page.on("requestfailed", (r) => {
      if (isPluginAsset(r.url())) bad.push(`${r.failure()?.errorText ?? "failed"} ${r.url()}`);
    });
    await openElementViewByUrl(page, { elementId: "MOD-1", time, media, window: "7d", viewTestId });
    expect(bad, "plugin asset requests that 404 or are blocked").toEqual([]);
  });
}
