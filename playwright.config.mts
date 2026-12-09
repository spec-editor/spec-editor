import path from "node:path";
import { fileURLToPath } from "node:url";
import base from "./packages/e2e/playwright.config.ts";

/**
 * REQ-063#AC-1's acceptance command is `npx playwright test`, run from the
 * repo root rather than `packages/e2e`. Without a root config, Playwright
 * falls back to its own default (`testDir: "."`), which globs every
 * `*.spec.ts`/`*.test.ts` in the tree — vitest suites under
 * `packages/frontend/src/**` included — instead of just the e2e suite.
 * This re-points the real config's relative paths at `packages/e2e` so the
 * root invocation runs the same suite as `(cd packages/e2e && npm test)`.
 *
 * @implements REQ-063
 */
const here = path.dirname(fileURLToPath(import.meta.url));
const e2eDir = path.join(here, "packages/e2e");

function resolveFromE2e(relative: string): string {
  return path.isAbsolute(relative) ? relative : path.join(e2eDir, relative);
}

export default {
  ...base,
  testDir: resolveFromE2e(base.testDir as string),
  globalSetup: resolveFromE2e(base.globalSetup as string),
  globalTeardown: resolveFromE2e(base.globalTeardown as string),
  reporter: (base.reporter as [string, unknown?][]).map(([name, options]) =>
    name.startsWith(".") ? [resolveFromE2e(name), options] : [name, options],
  ),
  projects: (base.projects ?? []).map((project) => ({
    ...project,
    testDir: resolveFromE2e(project.testDir as string),
  })),
};
