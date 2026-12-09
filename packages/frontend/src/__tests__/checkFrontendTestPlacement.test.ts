/**
 * Repo-wide guard for REQ-044's placement rule.
 *
 * @implements REQ-044 — the check itself is
 * `scripts/check-frontend-test-placement.mjs`; this suite pins that it holds
 * against the real web UI tree, and that it goes red for exactly the shapes
 * REQ-044 forbids: a test file under a `__tests__` directory of the pages
 * tree, and a `.test.`/`.spec.` file placed directly under pages/.
 *
 * @implements REQ-047 — the lint names the misplaced file and passes once the
 * test is moved out to src/__tests__/pages/.
 *
 * Fixture source is written into a throwaway tmpdir, not under
 * `packages/frontend/src/pages` — planting a real violation there would
 * break the very build this check exists to protect.
 */
import { spawnSync } from "node:child_process";
import { mkdtempSync, mkdirSync, writeFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { afterAll, describe, expect, it } from "vitest";

const REPO = fileURLToPath(new URL("../../../..", import.meta.url));
const SCRIPT = join(REPO, "scripts", "check-frontend-test-placement.mjs");

function runCheck(pagesDir?: string) {
  const args = pagesDir ? ["--pages", pagesDir] : [];
  const { status, stdout, stderr } = spawnSync(process.execPath, [SCRIPT, ...args], {
    cwd: REPO,
    encoding: "utf8",
  });
  return { status, output: `${stdout}${stderr}` };
}

describe("frontend test-file placement contract (REQ-044)", () => {
  const scratch = mkdtempSync(join(tmpdir(), "frontend-test-placement-"));
  afterAll(() => rmSync(scratch, { recursive: true, force: true }));

  let caseIndex = 0;
  function checkTree(files: Record<string, string>) {
    const root = join(scratch, `case-${caseIndex++}`, "pages");
    for (const [relPath, source] of Object.entries(files)) {
      const path = join(root, relPath);
      mkdirSync(dirname(path), { recursive: true });
      writeFileSync(path, source);
    }
    return runCheck(root);
  }

  it("holds across the real pages directory", () => {
    const { status, output } = runCheck();
    expect(output).toMatch(/No test files under the pages directory/);
    expect(status, output).toBe(0);
  });

  it("catches a test file under a __tests__ directory of the pages tree", () => {
    const { status, output } = checkTree({
      "__tests__/appBarSections.test.tsx": "export {};",
      "index.tsx": "export default function Index() { return null; }",
    });
    expect(status).toBe(1);
    expect(output).toMatch(/REQ-044 violated/);
    expect(output).toMatch(/__tests__\/appBarSections\.test\.tsx/);
    expect(output).toMatch(/src\/__tests__\/pages\//);
  });

  it("catches a .spec. file placed directly under pages/", () => {
    const { status, output } = checkTree({
      "widget.spec.tsx": "export {};",
    });
    expect(status).toBe(1);
    expect(output).toMatch(/REQ-044 violated/);
  });

  it("allows ordinary page files", () => {
    const { status, output } = checkTree({
      "index.tsx": "export default function Index() { return null; }",
      "about.tsx": "export default function About() { return null; }",
    });
    expect(status, output).toBe(0);
  });
});
