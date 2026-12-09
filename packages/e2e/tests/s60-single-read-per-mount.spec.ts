import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";

/**
 * S60 — one mount of run × image issues each shared read once: the shell
 * shares `inbox` and `list_all_elements` between the strip, the board and
 * the view instead of one call per part of the page (REQ-073, SRC-BUG-339).
 *
 * @implements REQ-073
 */
const SETTLE_MS = 3_000;

test("S60 run × image mount sends inbox and list_all_elements once each @single-read-per-mount", async ({ page }) => {
  const calls: string[] = [];
  page.on("request", (r) => {
    if (r.method() !== "POST" || !/mcp/i.test(r.url())) return;
    try {
      const name = (JSON.parse(r.postData() ?? "{}") as { params?: { name?: string } }).params?.name;
      if (name) calls.push(name);
    } catch {
      // not a JSON-RPC body
    }
  });

  await openElementViewByUrl(page, { elementId: "MOD-1", time: "run", media: "image", window: "24h" });
  await page.waitForTimeout(SETTLE_MS);

  const count = (tool: string) => calls.filter((t) => t === tool).length;
  expect(count("inbox"), `inbox calls on one mount: ${calls.join(", ")}`).toBe(1);
  expect(count("list_all_elements"), `list_all_elements calls on one mount: ${calls.join(", ")}`).toBe(1);
});
