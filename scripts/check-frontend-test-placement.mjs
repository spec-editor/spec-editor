#!/usr/bin/env node
/**
 * check-frontend-test-placement — the static placement gate of REQ-044.
 *
 * @implements REQ-044 — a test file left under `packages/frontend/src/pages`
 * is collected by Next.js as a page, not as a test, and the static export
 * fails at "Collecting page data" over it (SRC-BUG-105). This check finds
 * that placement mistake by reading the tree, before any build is attempted,
 * and reports it as a rule violation rather than letting it surface later as
 * an unexplained build failure.
 *
 * @implements REQ-047 — test files are rejected from the frontend pages
 * directory by this static lint; `npm run lint` runs it, and the frontend's
 * `prebuild`/`preexport` hooks run it before `next build` starts.
 *
 * A file counts as misplaced when it sits under a `__tests__` directory of
 * the pages tree, or its own name carries a `.test.`/`.spec.` marker.
 *
 * Usage: node scripts/check-frontend-test-placement.mjs [--pages DIR]
 *
 * Also importable: `check` is exported so a unit test can run it against a
 * throwaway source tree. Running the check happens only when this file is
 * the process entry point.
 */
import { readdirSync, existsSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const REPO = resolve(fileURLToPath(new URL("..", import.meta.url)));
const DEFAULT_PAGES = join(REPO, "packages", "frontend", "src", "pages");

const TEST_FILE_MARKERS = [".test.", ".spec."];

function defaultOptions() {
  return { pages: DEFAULT_PAGES };
}

function parseArgs(argv) {
  const opts = defaultOptions();
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (arg === "--pages") {
      const value = argv[++i];
      if (!value) fail("--pages needs a directory");
      opts.pages = resolve(value);
    } else fail(`unknown argument: ${arg}`);
  }
  return opts;
}

function fail(message) {
  console.error(`check-frontend-test-placement: ${message}`);
  process.exit(2);
}

function walk(dir) {
  const out = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    if (entry.name.startsWith(".")) continue;
    const path = join(dir, entry.name);
    if (entry.isDirectory()) out.push(...walk(path));
    else out.push(path);
  }
  return out;
}

function isTestFile(path) {
  const name = path.split(/[\\/]/).pop() ?? "";
  return (
    path.split(/[\\/]/).includes("__tests__") ||
    TEST_FILE_MARKERS.some((marker) => name.includes(marker))
  );
}

function check(opts) {
  if (!existsSync(opts.pages)) {
    return { violations: [], files: [] };
  }
  const files = walk(opts.pages);
  const violations = files.filter(isTestFile);
  return { violations, files };
}

// ──────────────────────────────────────────────────────────────────────

function main() {
  const { violations, files } = check(parseArgs(process.argv.slice(2)));

  if (violations.length > 0) {
    console.error(`REQ-044 violated — ${violations.length} misplaced test file(s):\n`);
    for (const path of violations) console.error(`  ${relative(REPO, path)}`);
    console.error(
      "\nTest files must not live under packages/frontend/src/pages — Next.js " +
        "collects everything there as a page, and the static export fails on it. " +
        "Move the test to packages/frontend/src/__tests__/pages/ instead — see " +
        "REQ-047 in aspects/non_functional/REQ-044.md.",
    );
    process.exit(1);
  }

  console.log(`No test files under the pages directory (REQ-044): ${files.length} file(s) scanned.`);
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main();
}

export { check };
