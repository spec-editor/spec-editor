import fs from "node:fs";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { expect, test } from "@playwright/test";
import { pythonBin, REPO_ROOT } from "../stand.js";

/**
 * Every spec-editor command line written in the e2e scenarios names only options the CLI has.
 * The scenarios are scanned as text, so those skipped without a live provider are checked too.
 *
 * @implements COM-2019
 */
const TESTS_DIR = path.dirname(new URL(import.meta.url).pathname);

/** Array literals holding a spec-editor argument list: `specEditor(dir, [...])`, `["-m", "src.main", ...]`, `spawn(cli, [...])`. */
const COMMAND_LINE = /specEditor\([^,()]+,\s*\[([^\]]*)\]|\[\s*"-m",\s*"src(?:\.main)?",([^\]]*)\]|spawn(?:Sync)?\(cli,\s*\[([^\]]*)\]/g;

function helpOf(words: string[]): string {
  const run = spawnSync(pythonBin(), ["-m", "src.main", ...words, "--help"], {
    cwd: REPO_ROOT,
    encoding: "utf8",
    timeout: 60_000,
    env: { ...process.env, PYTHONDONTWRITEBYTECODE: "1" },
  });
  return run.status === 0 ? run.stdout : "";
}

const helpCache = new Map<string, string>();
function help(words: string[]): string {
  const key = words.join(" ");
  if (!helpCache.has(key)) helpCache.set(key, helpOf(words));
  return helpCache.get(key)!;
}

/** The options the CLI accepts after `words`: those of the command and of every group above it. */
function optionsOf(words: string[]): Set<string> {
  const found = new Set<string>();
  for (let i = 0; i <= words.length; i++) {
    const text = help(words.slice(0, i));
    for (const m of text.matchAll(/^\s+((?:-\w|--[\w-]+)(?:,\s*(?:-\w|--[\w-]+))*)/gm)) {
      for (const name of m[1].split(/,\s*/)) found.add(name);
    }
  }
  return found;
}

function scenarioFiles(): string[] {
  return fs.readdirSync(TESTS_DIR).filter((name) => /\.ts$/.test(name));
}

test("every spec-editor command line in the e2e scenarios names only existing CLI options @e2e_command_options_exist", () => {
  const bad: string[] = [];
  let checked = 0;
  for (const file of scenarioFiles()) {
    const source = fs.readFileSync(path.join(TESTS_DIR, file), "utf8");
    for (const match of source.matchAll(COMMAND_LINE)) {
      const body = match[1] ?? match[2] ?? match[3] ?? "";
      if (body.includes("...")) continue; // a forwarding helper, not a command line
      const literals = [...body.matchAll(/"([^"]*)"/g)].map((m) => m[1]);
      // Subcommand path: the leading literals for which the CLI answers `--help`.
      const words: string[] = [];
      for (const literal of literals) {
        if (literal.startsWith("-")) break;
        if (!help([...words, literal])) break;
        words.push(literal);
      }
      if (words.length === 0) {
        bad.push(`${file}: unknown command in [${body.trim()}]`);
        continue;
      }
      checked++;
      const known = optionsOf(words);
      for (const literal of literals) {
        if (/^--?[A-Za-z][\w-]*$/.test(literal) && !known.has(literal)) {
          bad.push(`${file}: spec-editor ${words.join(" ")} has no option ${literal}`);
        }
      }
    }
  }
  expect(checked, "command lines found in the scenarios").toBeGreaterThan(0);
  expect(bad).toEqual([]);
});
