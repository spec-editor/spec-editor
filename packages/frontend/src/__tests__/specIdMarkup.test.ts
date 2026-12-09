/**
 * Lint check for the shell's `data-spec-id` markup contract.
 *
 * @implements REQ-006 — "adding a new web view/widget without `data-spec-id`
 * markup MUST fail the build/lint check". The check itself is
 * `scripts/check-spec-id-markup.mjs`, which reads the ids out of the model on
 * disk rather than out of a table kept by hand here; this suite is how it
 * runs inside `npm test`, and it pins the one thing a green run cannot show —
 * that the check is capable of going red, with a non-zero exit code, for each
 * of the ways the contract can be broken.
 *
 * @implements WID-031 — capture mode "highlights the nearest element
 * carrying `data-spec-id` and shows its element id", so the affordance is
 * only ever as good as the annotations sitting under the cursor: an
 * unannotated screen or widget silently binds a capture to whatever outer
 * element happens to be marked, and the user sees the wrong id in the badge.
 *
 * The check scans sources rather than rendering, because rendering a view
 * means standing up the whole MCP context/fixture graph; what has to hold is
 * that the component's own markup carries the attribute at all. Per-component
 * behaviour is covered by those components' own tests.
 */
import { spawnSync } from "node:child_process";
import {
  cpSync,
  existsSync,
  mkdtempSync,
  mkdirSync,
  readFileSync,
  readdirSync,
  writeFileSync,
  rmSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { afterAll, describe, expect, it } from "vitest";

const REPO = fileURLToPath(new URL("../../../..", import.meta.url));
const SCRIPT = join(REPO, "scripts", "check-spec-id-markup.mjs");
const HAS_MODEL = existsSync(join(REPO, "aspects"));

/** Runs the check the way `make lint` and CI do. Without `builtDir`:
 * `--no-built`, because packages/frontend/out is a build artefact a
 * developer's tree may not have, and a stale one would report yesterday's
 * markers; CI runs the built half after `npm run export`. */
function runCheck(srcDir?: string, builtDir?: string) {
  const args = [
    ...(builtDir ? ["--built", builtDir] : ["--no-built"]),
    ...(srcDir ? ["--src", srcDir] : []),
  ];
  const { status, stdout, stderr } = spawnSync(process.execPath, [SCRIPT, ...args], {
    cwd: REPO,
    encoding: "utf8",
  });
  return { status, output: `${stdout}${stderr}` };
}

describe.skipIf(!HAS_MODEL)("data-spec-id markup contract", () => {
  // Each case is a throwaway source tree of its own (and, where the case is
  // about the production build, a throwaway "build" next to it), so the
  // contract can be broken without touching the working tree. Everything the
  // check needs beyond the sources — the model itself — is read from the
  // repository.
  const scratch = mkdtempSync(join(tmpdir(), "spec-id-markup-"));
  afterAll(() => rmSync(scratch, { recursive: true, force: true }));

  let caseIndex = 0;
  function write(root: string, files: Record<string, string>) {
    for (const [relPath, source] of Object.entries(files)) {
      const path = join(root, relPath);
      mkdirSync(dirname(path), { recursive: true });
      writeFileSync(path, source);
    }
    return root;
  }

  function checkTree(files: Record<string, string>, built?: Record<string, string>) {
    const root = join(scratch, `case-${caseIndex++}`);
    write(join(root, "src"), files);
    const builtDir = built ? write(join(root, "out"), built) : undefined;
    return runCheck(join(root, "src"), builtDir);
  }

  it("holds across the web UI sources", () => {
    const { status, output } = runCheck();
    expect(output).toMatch(/contract holds/);
    expect(status, output).toBe(0);
  });

  /**
   * REQ-006: "Adding a new web view/widget without `data-spec-id` markup MUST
   * fail the build/lint check."
   *
   * The cases further down build a one-file tree and never write the marker;
   * these take the REAL sources, delete one marker that is there today, and
   * re-run the check over the result. That is the shape the contract actually
   * rots in — a component gets rewritten, a wrapper gets replaced, the
   * attribute goes with it — and it is the only way to show the check is
   * wired to this tree's own markup rather than to a fixture's.
   */
  function withoutMarker(id: string) {
    const root = join(scratch, `strip-${id}`);
    cpSync(join(REPO, "packages", "frontend", "src"), join(root, "src"), { recursive: true });

    let removed = 0;
    for (const file of sourceFiles(join(root, "src"))) {
      const text = readFileSync(file, "utf8");
      const stripped = text.replaceAll(`data-spec-id="${id}"`, "");
      if (stripped === text) continue;
      removed += text.split(`data-spec-id="${id}"`).length - 1;
      writeFileSync(file, stripped);
    }
    return { removed, ...runCheck(join(root, "src")) };
  }

  /** Every .ts/.tsx under a tree, skipping `__tests__` exactly as the check
   * does — a marker inside a test fixture is not markup. */
  function sourceFiles(dir: string): string[] {
    const out: string[] = [];
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      if (entry.name === "__tests__" || entry.name.startsWith(".")) continue;
      const path = join(dir, entry.name);
      if (entry.isDirectory()) out.push(...sourceFiles(path));
      else if (/\.tsx?$/.test(entry.name)) out.push(path);
    }
    return out;
  }

  describe("goes red when a marker is taken off the sources it has today", () => {
    it("the shell screen's own marker (SCR-006, on the page root)", () => {
      const { removed, status, output } = withoutMarker("SCR-006");
      expect(removed).toBeGreaterThan(0);
      expect(status, output).not.toBe(0);
      expect(output).toMatch(/\[missing-marker\].*pages\/index\.tsx/);
    });

    it("the shared control's marker (CON-004, the truncated label)", () => {
      const { removed, status, output } = withoutMarker("CON-004");
      expect(removed).toBeGreaterThan(0);
      expect(status, output).not.toBe(0);
      expect(output).toMatch(/\[missing-marker\].*CON-004/);
    });
  });

  describe("goes red when markup is wrong", () => {
    it("a new view whose root carries no marker", () => {
      const { status, output } = checkTree({
        "views/CoverageView.tsx": `export function CoverageView() {
  return <div className="coverage-view" />;
}`,
      });
      expect(status).not.toBe(0);
      expect(output).toMatch(/\[missing-marker\].*CoverageView\.tsx/);
    });

    it("a new widget whose root carries no marker", () => {
      const { status, output } = checkTree({
        "widgets/CoverageWidget.tsx": `export function CoverageWidget() { return <section />; }`,
      });
      expect(status).not.toBe(0);
      expect(output).toMatch(/\[missing-marker\].*CoverageWidget\.tsx/);
    });

    it("an unmarked view cannot borrow a child's marker", () => {
      const { status, output } = checkTree({
        "views/CoverageView.tsx": `export function CoverageView() { return <section><div data-spec-id="SCR-009" /></section>; }`,
      });
      expect(status).not.toBe(0);
      expect(output).toMatch(/\[missing-marker\].*CoverageView\.tsx/);
    });

    it("an unmarked view cannot borrow an unused imported widget's marker", () => {
      const { status, output } = checkTree({
        "views/CoverageView.tsx": `import { Card } from "../Card"; export function CoverageView() { return <section />; }`,
        "Card.tsx": `export function Card() { return <div data-spec-id="SCR-009" />; }`,
      });
      expect(status).not.toBe(0);
      expect(output).toMatch(/\[missing-marker\].*CoverageView\.tsx/);
    });

    it("a marker naming an element the model does not have", () => {
      const { status, output } = checkTree({
        "views/CoverageView.tsx": `export function CoverageView() {
  return <div data-spec-id="SCR-999" />;
}`,
      });
      expect(status).not.toBe(0);
      expect(output).toMatch(/\[unknown-id\].*SCR-999/);
    });

    it("a marker whose value is not a literal id", () => {
      const { status, output } = checkTree({
        "views/CoverageView.tsx": `export function CoverageView({ id }: { id: string }) {
  return <div data-spec-id={id} />;
}`,
      });
      expect(status).not.toBe(0);
      expect(output).toMatch(/\[unknown-id\]/);
    });

    it("a widget rendered outside the screen the model puts it in", () => {
      // WID-007 is a part of SCR-008. Both are marked here, but the widget
      // is a sibling of the screen rather than a descendant of it, and no
      // component renders the other.
      const { status, output } = checkTree({
        "views/ValidationView.tsx": `export function ValidationView() {
  return <div data-spec-id="SCR-008" />;
}
export function Banner() {
  return <div data-spec-id="WID-007" />;
}`,
      });
      expect(status).not.toBe(0);
      expect(output).toMatch(/\[nesting\].*WID-007/);
    });
  });

  /**
   * @implements HLS-001 — deprecated by SRC-061: "No UI surface may cite this
   * element as its source of behaviour; it is kept only for traceability of
   * existing links." The agent-dialogue flow it described lives in
   * aspects/modules (MOD-002), so a web UI node naming it is a stale binding.
   */
  describe("deprecated HLS-001 is never a UI marker", () => {
    it("rejects markup that names HLS-001", () => {
      const { status, output } = checkTree({
        "components/AgentDialogue.tsx": `export function AgentDialogue() {
  return <div data-spec-id="HLS-001" />;
}`,
      });
      expect(status).not.toBe(0);
      expect(output).toMatch(/\[unknown-id\].*HLS-001.*high_level_scenario/);
    });

    it("the current web UI sources carry no HLS-001 marker", () => {
      const offenders = sourceFiles(join(REPO, "packages", "frontend", "src")).filter((file) =>
        /data-spec-id\s*=\s*\{?\s*["'`]HLS-001["'`]/.test(readFileSync(file, "utf8")),
      );
      expect(offenders).toEqual([]);
    });
  });

  // REQ-006: "the attribute MUST be present in production builds (not
  // stripped by the bundler)". The rule reads a build directory, so these
  // cases hand it a two-file one instead of `packages/frontend/out` —
  // asserting on `[not-built]` alone, since a one-view scratch tree trips
  // other rules the real tree does not.
  //
  // `packages/frontend/next.config.js` pins the one Next setting that could
  // cause this (`compiler.reactRemoveProperties`) off;
  // `tests/test_e2e_spec_id_production_build.py` is the other half, which
  // renders the real export in a browser.
  describe("the bundler kept the attribute", () => {
    const view = `export function CoverageView() {
  return <div data-spec-id="SCR-009" />;
}`;

    it("passes when the build carries data-spec-id into a chunk", () => {
      const { output } = checkTree(
        { "views/CoverageView.tsx": view },
        { "chunk.js": 'r.jsx("div",{"data-spec-id":"SCR-009"})' },
      );
      expect(output).not.toMatch(/\[not-built\]/);
    });

    it("accepts conditional marker values emitted by the production bundler", () => {
      const { output } = checkTree(
        { "views/CoverageView.tsx": `export function CoverageView() { return <div data-spec-id={selected ? "SCR-009" : "SCR-008"} />; }` },
        { "chunk.js": 'r.jsx("div",{"data-spec-id":selected?"SCR-009":"SCR-008"})' },
      );
      expect(output).not.toMatch(/\[not-built\]/);
    });

    it("rejects a conditional branch whose attribute was stripped", () => {
      const { status, output } = checkTree(
        { "views/CoverageView.tsx": `export function CoverageView() { return <div data-spec-id={selected ? "SCR-009" : "SCR-008"} />; }` },
        { "chunk.js": 'r.jsx("div",{"data-spec-id":"SCR-009","data-testid":"SCR-008"})' },
      );
      expect(status).not.toBe(0);
      expect(output).toMatch(/\[not-built\].*SCR-008/);
    });

    it("rejects a missing production export", () => {
      const root = write(join(scratch, `case-${caseIndex++}`), { "views/CoverageView.tsx": view });
      const { status, output } = runCheck(root, join(scratch, "unbuilt"));
      expect(status).not.toBe(0);
      expect(output).toMatch(/\[not-built\].*production build directory is missing/);
    });

    it("fails when the build kept the id but dropped the attribute", () => {
      // What a prop-stripping transform actually leaves behind: the id is
      // still in the chunk (as a test id, a class, a route), so a plain
      // substring search would call this build fine.
      const { status, output } = checkTree(
        { "views/CoverageView.tsx": view },
        { "chunk.js": 'r.jsx("div",{"data-testid":"SCR-009"})' },
      );
      expect(status).not.toBe(0);
      expect(output).toMatch(/\[not-built\].*SCR-009.*dropped the attribute/);
    });

    it("fails when the marker is missing from the build entirely", () => {
      const { status, output } = checkTree(
        { "views/CoverageView.tsx": view },
        { "chunk.js": 'r.jsx("div",{})' },
      );
      expect(status).not.toBe(0);
      expect(output).toMatch(/\[not-built\].*SCR-009.*absent from the build/);
    });
  });
});
