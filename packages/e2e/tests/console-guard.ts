import { expect, test as base } from "@playwright/test";
import { type Stand, setCurrentStand, startStand } from "../stand.js";

/**
 * Global console guard (REQ-160): every spec of this suite imports `test`
 * from here. The auto fixture below fails any test during which the page
 * raised an uncaught error or showed the "plugin UI failed to load" notice
 * (or logged the loader's matching console error), so a view that rendered
 * its marker while its plugin failed to load can no longer pass.
 *
 * It also carries the per-worker stand (REQ-220): an auto worker fixture
 * that starts the worker's own project copy, MCP server and frontend, and
 * scopes every browser request to that project.
 *
 * @implements REQ-160
 * @implements REQ-213
 * @implements REQ-220
 */
const PLUGIN_FAILED = "plugin UI failed to load";

export const test = base.extend<{ consoleGuard: void }, { stand: Stand; perfElements: number; traceScore: boolean; ownModel: boolean }>({
  perfElements: [0, { scope: "worker", option: true }],
  traceScore: [false, { scope: "worker", option: true }],
  ownModel: [false, { scope: "worker", option: true }],
  stand: [
    async ({ perfElements, traceScore, ownModel }, use, workerInfo) => {
      const running = await startStand(workerInfo.parallelIndex, perfElements, traceScore, ownModel);
      setCurrentStand(running.stand);
      try {
        await use(running.stand);
      } finally {
        setCurrentStand(null);
        await running.stop();
      }
    },
    { scope: "worker", auto: true, timeout: 240_000 },
  ],
  extraHTTPHeaders: async ({ stand }, use) => {
    await use(stand.headers);
  },
  consoleGuard: [
    async ({ page }, use) => {
      const problems: string[] = [];
      page.on("pageerror", (err) => problems.push(`uncaught error: ${err.message}`));
      page.on("console", (msg) => {
        if (msg.type() === "error" && msg.text().includes(PLUGIN_FAILED)) {
          problems.push(`console error: ${msg.text()}`);
        }
      });
      await use();
      if (!page.isClosed()) {
        const notices = await page
          .locator('[data-testid="plugin-load-notices"]')
          .innerText({ timeout: 500 })
          .catch(() => "");
        if (notices.includes(PLUGIN_FAILED)) problems.push(`notice: ${notices.trim()}`);
      }
      expect(problems, "console guard: plugin load failure or uncaught console error").toEqual([]);
    },
    { auto: true },
  ],
});
