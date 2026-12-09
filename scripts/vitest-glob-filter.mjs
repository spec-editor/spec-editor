#!/usr/bin/env node
/**
 * `vitest` with glob-shaped file filters, for acceptance commands such as
 * `pnpm --filter frontend vitest run src/**\/*archive-visibility*.spec.*`.
 *
 * Vitest matches a positional filter as a plain substring of the test file's
 * path, so a glob never selects anything. This wrapper expands every
 * positional argument that contains `*`, `?` or `{` against the current
 * package directory and hands vitest the matching files instead; a glob that
 * matches nothing is passed through unchanged, so vitest still reports
 * "No test files found". Flags and their values are forwarded as given.
 */
import { spawnSync } from "node:child_process";
import { globSync } from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";

const GLOB_CHARS = /[*?{]/;
// Flags whose value is the next argument (the ones a filter could be mistaken for).
const VALUE_FLAGS = new Set(["-t", "--testNamePattern", "--project", "--config", "-c", "--root", "-r", "--dir"]);

const args = [];
const input = process.argv.slice(2);
for (let i = 0; i < input.length; i++) {
  const arg = input[i];
  if (arg.startsWith("-")) {
    args.push(arg);
    if (VALUE_FLAGS.has(arg) && i + 1 < input.length) args.push(input[++i]);
    continue;
  }
  if (!GLOB_CHARS.test(arg)) {
    args.push(arg);
    continue;
  }
  const matches = globSync(arg, { exclude: (p) => p.includes("node_modules") });
  args.push(...(matches.length ? matches.sort() : [arg]));
}

const require = createRequire(path.join(process.cwd(), "package.json"));
const vitestBin = path.join(path.dirname(require.resolve("vitest/package.json")), "vitest.mjs");
const result = spawnSync(process.execPath, [vitestBin, ...args], { stdio: "inherit" });
process.exit(result.status ?? 1);
