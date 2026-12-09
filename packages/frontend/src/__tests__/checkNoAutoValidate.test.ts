/**
 * Repo-wide guard for WID-058's "explicit button only" rule.
 *
 * @implements WID-058 — the check itself is
 * `scripts/check-no-auto-validate.mjs`; this suite pins that it holds
 * against the real web UI tree, and that it is capable of going red for
 * exactly the two shapes WID-058 forbids: the validate tool called from a
 * `useEffect`/mount hook, and the validate tool called from any other
 * handler that isn't the Validate button's own `onClick`.
 *
 * Fixture source is written into a throwaway tmpdir, not under
 * `packages/frontend/src` — so, unlike `ValidationPanel.test.tsx`, this
 * file is free to spell the tool name out in full inside fixture strings
 * without tripping the very guard it is testing.
 */
import { spawnSync } from "node:child_process";
import { mkdtempSync, mkdirSync, writeFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { afterAll, describe, expect, it } from "vitest";

const REPO = fileURLToPath(new URL("../../../..", import.meta.url));
const SCRIPT = join(REPO, "scripts", "check-no-auto-validate.mjs");
const VALIDATE_TOOL = ["run", "validate"].join("_");

function runCheck(srcDir?: string) {
  const args = srcDir ? ["--src", srcDir] : [];
  const { status, stdout, stderr } = spawnSync(process.execPath, [SCRIPT, ...args], {
    cwd: REPO,
    encoding: "utf8",
  });
  return { status, output: `${stdout}${stderr}` };
}

describe("no-auto-run-validate contract (WID-058)", () => {
  const scratch = mkdtempSync(join(tmpdir(), "no-auto-validate-"));
  afterAll(() => rmSync(scratch, { recursive: true, force: true }));

  let caseIndex = 0;
  function checkTree(files: Record<string, string>) {
    const root = join(scratch, `case-${caseIndex++}`, "src");
    for (const [relPath, source] of Object.entries(files)) {
      const path = join(root, relPath);
      mkdirSync(dirname(path), { recursive: true });
      writeFileSync(path, source);
    }
    return runCheck(root);
  }

  it("holds across the web UI sources", () => {
    const { status, output } = runCheck();
    expect(output).toMatch(/No auto-run validation calls found/);
    expect(status, output).toBe(0);
  });

  it("catches the validate tool called from a useEffect/mount hook", () => {
    const { status, output } = checkTree({
      "Widget.tsx": `
        export function Widget({ mcp }) {
          useEffect(() => {
            mcp.callToolJson("${VALIDATE_TOOL}", {});
          }, [mcp]);
          return <div />;
        }
      `,
    });
    expect(status).toBe(1);
    expect(output).toMatch(/WID-058 violated/);
  });

  it("catches the validate tool called from an unrelated handler", () => {
    const { status, output } = checkTree({
      "Widget.tsx": `
        export function Widget({ mcp }) {
          const onSelectElement = (id) => {
            mcp.callToolJson("${VALIDATE_TOOL}", {});
          };
          return <div onSelect={onSelectElement} />;
        }
      `,
    });
    expect(status).toBe(1);
    expect(output).toMatch(/WID-058 violated/);
  });

  it("allows the validate tool called from the Validate button's onClick", () => {
    const { status, output } = checkTree({
      "Widget.tsx": `
        export function Widget({ mcp }) {
          const handleValidateClick = () => {
            mcp.callToolJson("${VALIDATE_TOOL}", {}); // onClick: handleValidateClick
          };
          return <button onClick={handleValidateClick}>Validate</button>;
        }
      `,
    });
    expect(status, output).toBe(0);
  });
});
