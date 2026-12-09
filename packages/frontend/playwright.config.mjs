/**
 * Playwright entry for `cd packages/frontend && npx playwright test`: the
 * shared scenarios live in `packages/e2e`; the `frontend` project runs local
 * acceptance scenarios in `e2e/` using the same production fixture setup.
 * Explicit directories keep Playwright from collecting the vitest suites
 * under `src/`. (`.mjs` because this package is CommonJS.)
 */
import path from "node:path";
import { fileURLToPath } from "node:url";
import base from "../e2e/playwright.config.ts";

const e2e = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../e2e");
const abs = (p) => path.resolve(e2e, p);

export default {
  ...base,
  globalSetup: abs("./global-setup.ts"),
  globalTeardown: abs("./global-teardown.ts"),
  testDir: abs("./tests"),
  reporter: base.reporter.map(([name, opts]) => [name.startsWith(".") ? abs(name) : name, opts]),
  projects: [
    ...base.projects.map((p) => ({ ...p, testDir: abs(p.testDir) })),
    {
      name: "frontend",
      testDir: path.resolve(path.dirname(fileURLToPath(import.meta.url)), "e2e"),
      use: { screenshot: "only-on-failure", trace: "retain-on-failure" },
    },
  ],
};
