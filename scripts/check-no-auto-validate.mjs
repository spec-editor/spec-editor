#!/usr/bin/env node
/**
 * check-no-auto-validate — the lint gate for WID-058's "explicit button
 * only" rule.
 *
 * @implements WID-058 — spec validation must run only when the user clicks
 * the Validate button on ValidationPanel: no auto-run on mount, no re-run
 * triggered by a selection or filter change, no other trigger anywhere in
 * the UI (menu item, App bar command, a button on another screen). This
 * check enforces the textual half of that: the validate tool name appears
 * in `packages/frontend/src` only on lines that also mention `onClick` or
 * `handleValidateClick` — i.e. only where it is invoked from (or is) the
 * button's own click handler, never from a `useEffect`/mount hook or any
 * other call site.
 *
 * This is deliberately a line-based text scan, not an AST check: it is the
 * same rule WID-058's acceptance test runs by hand —
 *
 *   grep -RnE "run_validate|runValidate" packages/frontend/src \
 *     | grep -vE "onClick|handleValidateClick"
 *
 * — kept here as a real check with a real exit code instead of only a
 * command someone has to remember to run.
 *
 * Usage: node scripts/check-no-auto-validate.mjs [--src DIR]
 *
 * Also importable: `check` is exported so a unit test can run it against a
 * throwaway source tree. Running the check happens only when this file is
 * the process entry point.
 */
import { readFileSync, readdirSync, existsSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const REPO = resolve(fileURLToPath(new URL("..", import.meta.url)));
const FRONTEND_SRC = join(REPO, "packages", "frontend", "src");

// Built from two pieces so this file's own source never contains either
// literal substring the rule is looking for — a regex source string is
// data, not a call site, but keeping it out of the pattern's own reach
// avoids any doubt about self-matching.
const TOOL_NAME_PATTERN = new RegExp(["run", "validate"].join("_") + "|run" + "Validate");
const ALLOWED_CONTEXT = /onClick|handleValidateClick/;

function defaultOptions() {
  return { src: FRONTEND_SRC };
}

function parseArgs(argv) {
  const opts = defaultOptions();
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (arg === "--src") {
      const value = argv[++i];
      if (!value) fail("--src needs a directory");
      opts.src = resolve(value);
    } else fail(`unknown argument: ${arg}`);
  }
  return opts;
}

function fail(message) {
  console.error(`check-no-auto-validate: ${message}`);
  process.exit(2);
}

function walk(dir) {
  const out = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    if (entry.name.startsWith(".") || entry.name === "node_modules") continue;
    const path = join(dir, entry.name);
    if (entry.isDirectory()) out.push(...walk(path));
    else out.push(path);
  }
  return out;
}

function check(opts) {
  if (!existsSync(opts.src)) fail(`source directory not found: ${opts.src}`);
  const files = walk(opts.src);
  const violations = [];
  for (const file of files) {
    const lines = readFileSync(file, "utf8").split("\n");
    lines.forEach((line, i) => {
      if (TOOL_NAME_PATTERN.test(line) && !ALLOWED_CONTEXT.test(line)) {
        violations.push({ at: `${relative(REPO, file)}:${i + 1}`, line: line.trim() });
      }
    });
  }
  return { violations, files };
}

// ──────────────────────────────────────────────────────────────────────

function main() {
  const { violations, files } = check(parseArgs(process.argv.slice(2)));

  if (violations.length > 0) {
    console.error(`WID-058 violated — ${violations.length} problem(s):\n`);
    for (const v of violations) console.error(`  ${v.at}: ${v.line}`);
    console.error(
      "\nThe validate tool must be called only from the Validate button's onClick " +
        "handler — no auto-run on mount, selection change, filter change, or any " +
        "other trigger. See aspects/user_interface/SCR-008/WID-058.md.",
    );
    process.exit(1);
  }

  console.log(`No auto-run validation calls found (WID-058): ${files.length} file(s) scanned.`);
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main();
}

export { check };
