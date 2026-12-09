#!/usr/bin/env node
/**
 * check-no-cyrillic-ui — the lint gate for REQ-072 (English is the only UI
 * language, every user-visible string lives in the presentation catalog).
 *
 * @implements REQ-072 — UI source files (tests and comments excluded) contain
 * no Cyrillic literals. A string literal, template literal chunk or JSX text
 * node with a Cyrillic letter fails the check and the file is named. The
 * presentation catalog is a JSON file and is checked as a whole: it must be
 * English too.
 *
 * Usage: node scripts/check-no-cyrillic-ui.mjs [--src DIR]
 *
 * Also importable: `check` is exported so a unit test can run it against a
 * throwaway source tree.
 */
import { createRequire } from "node:module";
import { readFileSync, readdirSync, existsSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const REPO = resolve(fileURLToPath(new URL("..", import.meta.url)));
const FRONTEND = join(REPO, "packages", "frontend");
const ts = createRequire(join(FRONTEND, "package.json"))("typescript");

const CYRILLIC = /[\u0400-\u04FF]/;
const SKIP_DIRS = new Set(["__tests__", "node_modules", ".next"]);

function walk(dir, out = []) {
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    if (SKIP_DIRS.has(entry.name)) continue;
    const full = join(dir, entry.name);
    if (entry.isDirectory()) walk(full, out);
    else if (/\.(tsx?|json)$/.test(entry.name) && !/\.(test|spec)\.tsx?$/.test(entry.name)) out.push(full);
  }
  return out;
}

function tsFindings(file, text) {
  const sf = ts.createSourceFile(file, text, ts.ScriptTarget.Latest, true,
    file.endsWith("x") ? ts.ScriptKind.TSX : ts.ScriptKind.TS);
  const found = [];
  const visit = (node) => {
    const k = node.kind;
    const literal =
      k === ts.SyntaxKind.StringLiteral ||
      k === ts.SyntaxKind.NoSubstitutionTemplateLiteral ||
      k === ts.SyntaxKind.TemplateHead ||
      k === ts.SyntaxKind.TemplateMiddle ||
      k === ts.SyntaxKind.TemplateTail ||
      k === ts.SyntaxKind.JsxText;
    if (literal && CYRILLIC.test(node.getText(sf))) {
      const { line } = sf.getLineAndCharacterOfPosition(node.getStart(sf));
      found.push(line + 1);
    }
    ts.forEachChild(node, visit);
  };
  visit(sf);
  return found;
}

function pluginUiSources() {
  const root = join(REPO, "plugins");
  if (!existsSync(root)) return [];
  return readdirSync(root, { withFileTypes: true })
    .filter((e) => e.isDirectory())
    .map((e) => join(root, e.name, "ui", "src"))
    .filter((dir) => existsSync(dir));
}

export function check({ src } = {}) {
  const roots = src ? [src] : [join(FRONTEND, "src"), ...pluginUiSources()];
  for (const root of roots) if (!existsSync(root)) throw new Error(`source dir not found: ${root}`);
  const violations = [];
  for (const file of roots.flatMap((root) => walk(root))) {
    const text = readFileSync(file, "utf8");
    const lines = file.endsWith(".json")
      ? text.split("\n").flatMap((l, i) => (CYRILLIC.test(l) ? [i + 1] : []))
      : tsFindings(file, text);
    for (const line of lines) violations.push({ file: relative(REPO, file), line });
  }
  return violations;
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const i = process.argv.indexOf("--src");
  const violations = check(i > 0 ? { src: resolve(process.argv[i + 1]) } : {});
  for (const v of violations) console.error(`${v.file}:${v.line}: Cyrillic literal in UI source (REQ-072)`);
  if (violations.length) {
    console.error(`check-no-cyrillic-ui: ${violations.length} violation(s)`);
    process.exit(1);
  }
  console.log("check-no-cyrillic-ui: ok");
}
