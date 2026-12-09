import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { buildFixture } from "./stand.js";

/** @implements REQ-439 */
describe("stand fixture build output size", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "fixture-output-"));
  const script = (name: string, body: string): string => {
    const p = path.join(tmp, name);
    fs.writeFileSync(p, body);
    return p;
  };

  it("succeeds when the fixture script prints 5 MB", () => {
    const s = script(
      "big.py",
      "import sys\nsys.stdout.write('x' * (5 * 1024 * 1024))\nsys.stderr.write('y' * 1024)\n",
    );
    const workerDir = path.join(tmp, "ok");
    expect(() => buildFixture(workerDir, path.join(workerDir, "project"), 0, false, false, s)).not.toThrow();
    expect(fs.statSync(path.join(workerDir, "fixture-build.log")).size).toBeGreaterThan(5 * 1024 * 1024);
  });

  it("quotes the log tail when the script fails", () => {
    const s = script("fail.py", "import sys\nprint('z' * (5 * 1024 * 1024))\nprint('TAIL-MARKER')\nsys.exit(3)\n");
    const workerDir = path.join(tmp, "bad");
    expect(() => buildFixture(workerDir, path.join(workerDir, "project"), 0, false, false, s)).toThrow(/exit 3[\s\S]*TAIL-MARKER/);
  });
});
