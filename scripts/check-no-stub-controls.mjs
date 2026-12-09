#!/usr/bin/env node
/**
 * check-no-stub-controls — the lint gate for WID-057 ("no dead controls").
 *
 * @implements WID-057 — a control whose click handler does nothing, whose
 * copy is a Russian "soon" (\u0441\u043a\u043e\u0440\u043e) / "coming soon" placeholder, or whose link/src address
 * is a literal http(s) URL baked into the component (rather than data that
 * flowed in through props/config) is exactly what WID-057 forbids: a
 * control that does not do what it claims, or can't be pointed anywhere
 * else without a code change. Three checks, each a hard failure:
 *
 *   no-op-handler   a JSX `onClick`/`onKeyDown`/`onSubmit` handler whose
 *                   body is an empty block (`() => {}`) does not perform
 *                   the action the control claims to.
 *   stub-copy       a string or JSX text node containing Russian "soon" or
 *                   "coming soon" is placeholder copy for something
 *                   unbuilt — WID-057 requires the control be absent
 *                   instead of shown with a "not yet" caveat.
 *   hardcoded-url   a JSX attribute (href, src, ...) whose value is a
 *                   literal `http://`/`https://` string is a link nothing
 *                   in this project's config can ever change — WID-057
 *                   requires external links come from data.
 *
 * Usage: node scripts/check-no-stub-controls.mjs [--src DIR]
 *
 * Also importable: `check` is exported so a unit test can run it against a
 * throwaway source tree. Running the check happens only when this file is
 * the process entry point.
 */
import { createRequire } from "node:module";
import { readFileSync, readdirSync, existsSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const REPO = resolve(fileURLToPath(new URL("..", import.meta.url)));
const FRONTEND = join(REPO, "packages", "frontend");

// TypeScript is a devDependency of the frontend package, not of the repo
// root, so resolve it from there rather than from this file's directory.
const ts = createRequire(join(FRONTEND, "package.json"))("typescript");

const HANDLER_ATTRS = new Set(["onClick", "onKeyDown", "onSubmit"]);
const STUB_COPY = /\u0441\u043a\u043e\u0440\u043e|coming soon/i;
const URL_ATTR_VALUE = /^https?:\/\//i;

function defaultOptions() {
  return { src: join(FRONTEND, "src") };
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
  console.error(`check-no-stub-controls: ${message}`);
  process.exit(2);
}

function walk(dir, keep) {
  const out = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    if (entry.name.startsWith(".") || entry.name === "node_modules") continue;
    if (entry.name === "__tests__") continue;
    const path = join(dir, entry.name);
    if (entry.isDirectory()) out.push(...walk(path, keep));
    else if (keep(entry.name)) out.push(path);
  }
  return out;
}

/** An empty-block arrow/function expression — `() => {}` — is the no-op
 * shape; anything with a statement, or an expression body (`() => f()`),
 * is a real handler. */
function isEmptyHandler(node) {
  const fn = ts.isArrowFunction(node) || ts.isFunctionExpression(node) ? node : null;
  if (!fn || !ts.isBlock(fn.body)) return false;
  return fn.body.statements.length === 0;
}

function checkFile(file, text, errors) {
  const source = ts.createSourceFile(file, text, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const at = (node) => {
    const { line } = source.getLineAndCharacterOfPosition(node.getStart());
    return `${relative(REPO, file)}:${line + 1}`;
  };

  const visit = (node) => {
    if (ts.isJsxAttribute(node) && node.initializer) {
      const name = node.name.getText();
      const init = node.initializer;

      if (
        HANDLER_ATTRS.has(name) &&
        ts.isJsxExpression(init) &&
        init.expression &&
        isEmptyHandler(init.expression)
      ) {
        errors.push({
          rule: "no-op-handler",
          at: at(node),
          message: `${name}={() => {}} — this control claims an action it does not perform`,
        });
      }

      if (ts.isStringLiteral(init) && URL_ATTR_VALUE.test(init.text.trim())) {
        errors.push({
          rule: "hardcoded-url",
          at: at(node),
          message: `${name}="${init.text}" is a literal URL baked into the component; pass it in from data/config instead`,
        });
      }
    }

    if (
      (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) &&
      STUB_COPY.test(node.text)
    ) {
      errors.push({
        rule: "stub-copy",
        at: at(node),
        message: `"${node.text}" reads like placeholder copy for an unbuilt action`,
      });
    }

    if (ts.isJsxText(node) && STUB_COPY.test(node.getText())) {
      errors.push({
        rule: "stub-copy",
        at: at(node),
        message: `JSX text reads like placeholder copy for an unbuilt action`,
      });
    }

    ts.forEachChild(node, visit);
  };
  visit(source);
}

function check(opts) {
  if (!existsSync(opts.src)) fail(`source directory not found: ${opts.src}`);
  const files = walk(
    opts.src,
    (name) => /\.tsx?$/.test(name) && !/\.(test|spec)\.tsx?$/.test(name) && !name.endsWith(".d.ts"),
  );
  const errors = [];
  for (const file of files) {
    checkFile(file, readFileSync(file, "utf8"), errors);
  }
  return { errors, files };
}

// ──────────────────────────────────────────────────────────────────────

function main() {
  const { errors, files } = check(parseArgs(process.argv.slice(2)));

  if (errors.length > 0) {
    console.error(`WID-057 violated — ${errors.length} problem(s):\n`);
    for (const error of errors) console.error(`  [${error.rule}] ${error.at}: ${error.message}`);
    console.error(
      "\nA control that doesn't do what it claims, or whose copy is a placeholder, or " +
        "whose link is baked in must be omitted instead — see aspects/user_interface/SCR-006/WID-057.md.",
    );
    process.exit(1);
  }

  console.log(`No stub controls found (WID-057): ${files.length} file(s) scanned.`);
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main();
}

export { check };
