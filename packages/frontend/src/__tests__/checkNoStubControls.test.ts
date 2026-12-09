/**
 * Lint check for WID-057's "no dead controls" contract.
 *
 * @implements WID-057 — the check itself is
 * `scripts/check-no-stub-controls.mjs`; this suite pins the one thing a
 * green run against the real tree cannot show — that the check is capable
 * of going red, with a non-zero exit code, for each of the three shapes it
 * forbids: a no-op handler, "coming soon" placeholder copy, and a
 * hardcoded http(s) URL on a JSX attribute.
 */
import { spawnSync } from "node:child_process";
import { mkdtempSync, mkdirSync, writeFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { afterAll, describe, expect, it } from "vitest";

const REPO = fileURLToPath(new URL("../../../..", import.meta.url));
const SCRIPT = join(REPO, "scripts", "check-no-stub-controls.mjs");

function runCheck(srcDir?: string) {
  const args = srcDir ? ["--src", srcDir] : [];
  const { status, stdout, stderr } = spawnSync(process.execPath, [SCRIPT, ...args], {
    cwd: REPO,
    encoding: "utf8",
  });
  return { status, output: `${stdout}${stderr}` };
}

describe("no stub controls contract (WID-057)", () => {
  const scratch = mkdtempSync(join(tmpdir(), "no-stub-controls-"));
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
    expect(output).toMatch(/No stub controls found/);
    expect(status, output).toBe(0);
  });

  it("catches a no-op onClick handler", () => {
    const { status, output } = checkTree({
      "Widget.tsx": `
        export function Widget() {
          return <button onClick={() => {}}>Export</button>;
        }
      `,
    });
    expect(status).toBe(1);
    expect(output).toMatch(/no-op-handler/);
  });

  it("catches 'coming soon' placeholder copy", () => {
    const { status, output } = checkTree({
      "Widget.tsx": `
        export function Widget() {
          return <button onClick={() => alert("Coming soon!")}>Export</button>;
        }
      `,
    });
    expect(status).toBe(1);
    expect(output).toMatch(/stub-copy/);
  });

  it("catches a hardcoded http(s) URL on a JSX attribute", () => {
    const { status, output } = checkTree({
      "Widget.tsx": `
        export function Widget() {
          return <iframe src="https://board.example.com/kanban" />;
        }
      `,
    });
    expect(status).toBe(1);
    expect(output).toMatch(/hardcoded-url/);
  });

  it("allows a real handler and a data-uri or prop-sourced link", () => {
    const { status, output } = checkTree({
      "Widget.tsx": `
        export function Widget({ boardUrl }: { boardUrl: string }) {
          return (
            <div>
              <button onClick={() => console.log("clicked")}>Run</button>
              <img src="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg'%3E%3C/svg%3E" />
              <a href={boardUrl}>Board</a>
            </div>
          );
        }
      `,
    });
    expect(status, output).toBe(0);
  });
});
