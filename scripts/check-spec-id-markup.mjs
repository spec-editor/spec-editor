#!/usr/bin/env node
/**
 * check-spec-id-markup — the build/lint gate for the `data-spec-id` contract.
 *
 * @implements REQ-006 — "data-spec-id markup contract for web UI elements".
 * Every screen, widget and control rendered by the web UI carries the id of
 * its specification element on its root DOM node, and breakpoint `about`
 * bindings resolve through that attribute exactly as `@implements` resolves
 * code to elements. A convention nobody checks is a convention that rots, so
 * this script is the check: it reads the ids out of the model on disk, reads
 * the markers out of the web UI sources, and exits non-zero on a mismatch.
 *
 * Four rules, each a hard failure (REQ-006's four bullets, in order):
 *
 *   unknown-id     every marker value resolves to a screen/widget/control in
 *                  the model — placeholders and typos are defects.
 *   nesting        a marker sits inside a marker the model says contains it,
 *                  either in the same JSX tree, in a local component of the
 *                  same file that tree renders, or in a component its
 *                  container (transitively) renders.
 *   not-built      a marker present in the sources survives into the static
 *                  export as the value of the attribute itself — not merely
 *                  as a string in a chunk — so production bindings still
 *                  resolve; an absent production build is a failure too.
 *   missing-marker an element the model hangs under an annotated container,
 *                  and whose provenance names a file that exists in this
 *                  tree, is annotated somewhere — this is what makes adding a
 *                  new view or widget without markup fail.
 *
 * Sources are parsed with the TypeScript compiler rather than scanned with a
 * regex: nesting is the whole point of rule 2, and only a real JSX tree can
 * say whether one marker encloses another.
 *
 * Why "somewhere" and not "on that exact file's root": the model's
 * `Provenance:` line is an ingestion hint, not a contract. WID-023 is
 * provenanced to `edit/EditToolbar.tsx` but annotated on the wrapper that
 * mounts it, and CON-004 is one shared implementation deliberately reused by
 * four different trees. Rule 4 therefore uses provenance only to answer "is
 * this element implemented in *this* tree at all" — which is also what keeps
 * the plugin's screens (whose files are absent here) out of the report.
 *
 * Usage:  node scripts/check-spec-id-markup.mjs [--src DIR] [--model DIR]
 *                                               [--built DIR] [--no-built]
 *
 * Also importable: `loadModel` and `UI_TYPES` are exported so a render test
 * can resolve the ids it finds in a live DOM against the same model, read
 * the same way (`src/__tests__/specIdMarkupDom.test.tsx`). Running the
 * check happens only when this file is the process entry point.
 */
import { createRequire } from "node:module";
import { readFileSync, readdirSync, existsSync, statSync } from "node:fs";
import { join, relative, resolve, dirname, basename, extname } from "node:path";
import { fileURLToPath } from "node:url";

const REPO = resolve(fileURLToPath(new URL("..", import.meta.url)));
const FRONTEND = join(REPO, "packages", "frontend");

// TypeScript is a devDependency of the frontend package, not of the repo
// root, so resolve it from there rather than from this file's directory.
const ts = createRequire(join(FRONTEND, "package.json"))("typescript");

// ──────────────────────────────────────────────────────────────────────
// Options
// ──────────────────────────────────────────────────────────────────────

function defaultOptions() {
  return {
    src: join(FRONTEND, "src"),
    model: join(REPO, "aspects"),
    built: join(FRONTEND, "out"),
    checkBuilt: true,
    explicitModel: false,
  };
}

function parseArgs(argv) {
  const opts = defaultOptions();
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (arg === "--no-built") opts.checkBuilt = false;
    else if (arg === "--src" || arg === "--model" || arg === "--built") {
      const value = argv[++i];
      if (!value) fail(`${arg} needs a directory`);
      opts[arg.slice(2)] = resolve(value);
      if (arg === "--model") opts.explicitModel = true;
    } else fail(`unknown argument: ${arg}`);
  }
  return opts;
}

function fail(message) {
  console.error(`check-spec-id-markup: ${message}`);
  process.exit(2);
}

// ──────────────────────────────────────────────────────────────────────
// The model on disk
// ──────────────────────────────────────────────────────────────────────

/** UI ids must also resolve to the corresponding element type in the model. */
const UI_PREFIX = /^(SCR|WID|CON|CTL)-\d+$/;
const UI_TYPES = new Set(["screen", "widget", "control"]);

function walk(dir, keep) {
  const out = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    if (entry.name.startsWith(".") || entry.name === "_deleted") continue;
    if (entry.name === "node_modules" || entry.name === "__tests__") continue;
    const path = join(dir, entry.name);
    if (entry.isDirectory()) out.push(...walk(path, keep));
    else if (keep(entry.name)) out.push(path);
  }
  return out;
}

/** Reads the handful of frontmatter fields this check needs. Deliberately
 * not a YAML parser: element files are machine-written with a fixed shape,
 * and the alternative is a dependency the repo does not otherwise have. */
function parseElement(path) {
  const text = readFileSync(path, "utf8");
  if (!text.startsWith("---\n")) return null;
  const end = text.indexOf("\n---\n", 3);
  if (end < 0) return null;
  const lines = text.slice(4, end).split("\n");
  const body = text.slice(end + 5);

  const scalar = (key) => {
    const line = lines.find((l) => l.startsWith(`${key}: `));
    return line ? line.slice(key.length + 2).trim() : null;
  };

  const id = scalar("id");
  if (!id) return null;

  // `children:` — a top-level list of bare ids.
  const children = [];
  const childAt = lines.indexOf("children:");
  if (childAt >= 0) {
    for (let i = childAt + 1; i < lines.length && lines[i].startsWith("- "); i++) {
      children.push(lines[i].slice(2).trim());
    }
  }

  // `relationships.consists_of[].target` — containment stated as a relation.
  // CON-004 is the reason this matters: one shared control reused by four
  // trees hangs under a single `parent`, but every tree listing it in
  // `consists_of` is a legitimate place for it to be nested.
  const consistsAt = lines.indexOf("  consists_of:");
  if (consistsAt >= 0) {
    for (let i = consistsAt + 1; i < lines.length; i++) {
      // Ends at the next relation kind (`  depends_on:`) or at anything
      // shallower — a top-level key, i.e. the relationships block itself.
      if (!/^ {2,}\S/.test(lines[i]) || /^ {2}\w/.test(lines[i])) break;
      const target = lines[i].match(/^\s+target:\s*(\S+)/);
      if (target) children.push(target[1]);
    }
  }

  const provenance = [];
  for (const line of body.split("\n")) {
    if (!line.startsWith("Provenance:")) continue;
    for (const m of line.matchAll(/packages\/frontend\/[\w./-]+\.(?:tsx?|css)/g)) {
      provenance.push(m[0]);
    }
  }

  return {
    id,
    type: scalar("element_type"),
    parent: scalar("parent"),
    status: scalar("status"),
    children: [...new Set(children)],
    provenance,
    file: relative(REPO, path),
  };
}

function loadModel(modelDir) {
  if (!existsSync(modelDir)) fail(`model directory not found: ${modelDir}`);
  const elements = new Map();
  for (const path of walk(modelDir, (name) => name.endsWith(".md"))) {
    const element = parseElement(path);
    if (element) elements.set(element.id, element);
  }
  if (elements.size === 0) fail(`no model elements under ${modelDir}`);

  // Containment, as the model states it: an element's parent plus everyone
  // who lists it as a part. Either is a legal DOM ancestor.
  const containers = new Map();
  const add = (child, container) => {
    if (!containers.has(child)) containers.set(child, new Set());
    containers.get(child).add(container);
  };
  // A part never contains its own `parent` chain: a `consists_of` edge that
  // points up that chain (WID-087 → SCR-010) is a cycle, not containment, and
  // no DOM can nest a node inside its own descendant.
  // @implements REQ-101 — the cycle would fail the suite with no markup to fix.
  const isAncestor = (candidate, of) => {
    for (let p = elements.get(of)?.parent, seen = new Set(); p && !seen.has(p); p = elements.get(p)?.parent) {
      if (p === candidate) return true;
      seen.add(p);
    }
    return false;
  };
  for (const element of elements.values()) {
    if (element.parent) add(element.id, element.parent);
    for (const child of element.children) {
      if (!isAncestor(child, element.id)) add(child, element.id);
    }
  }
  return { elements, containers };
}

// ──────────────────────────────────────────────────────────────────────
// The web UI sources
// ──────────────────────────────────────────────────────────────────────

const ATTR = "data-spec-id";

function markerOf(node) {
  const tag = ts.isJsxElement(node)
    ? node.openingElement
    : ts.isJsxSelfClosingElement(node)
      ? node
      : null;
  if (!tag) return null;
  for (const attr of tag.attributes.properties) {
    if (!ts.isJsxAttribute(attr) || attr.name.getText() !== ATTR) continue;
    const init = attr.initializer;
    // @implements REQ-006 — validate every possible literal of a conditional
    // marker; arbitrary runtime strings still cannot satisfy the contract.
    const values = (expr) => {
      if (ts.isStringLiteral(expr)) return [expr.text];
      if (ts.isParenthesizedExpression(expr)) return values(expr.expression);
      if (ts.isConditionalExpression(expr)) return [...values(expr.whenTrue), ...values(expr.whenFalse)];
      if (ts.isIdentifier(expr) && expr.text === "undefined") return [];
      return [null];
    };
    return { values: init && ts.isJsxExpression(init) && init.expression
      ? values(init.expression)
      : init && ts.isStringLiteral(init) ? [init.text] : [null], node: attr };
  }
  return null;
}

/** Resolves an import specifier to a file inside the source tree, or null
 * for a package import. `@/x` is the frontend's tsconfig path alias. */
function resolveImport(specifier, fromFile, srcRoot) {
  let base;
  if (specifier.startsWith("@/")) base = join(srcRoot, specifier.slice(2));
  else if (specifier.startsWith(".")) base = resolve(dirname(fromFile), specifier);
  else return null;
  for (const candidate of [
    `${base}.tsx`,
    `${base}.ts`,
    join(base, "index.tsx"),
    join(base, "index.ts"),
  ]) {
    if (existsSync(candidate) && statSync(candidate).isFile()) return candidate;
  }
  return null;
}

function scanSources(srcRoot) {
  if (!existsSync(srcRoot)) fail(`source directory not found: ${srcRoot}`);
  const files = walk(srcRoot, (name) => /\.tsx?$/.test(name) && !name.endsWith(".d.ts"));
  const markers = [];
  const imports = new Map(); // file → Set<file it renders>
  const unmarkedRoots = new Set();
  const injected = [];

  for (const file of files) {
    const text = readFileSync(file, "utf8");
    const source = ts.createSourceFile(file, text, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
    const rootNames = new Set([basename(file, extname(file))]);
    for (const statement of source.statements) {
      if (ts.isFunctionDeclaration(statement) && statement.name && statement.modifiers?.some((m) => m.kind === ts.SyntaxKind.DefaultKeyword)) rootNames.add(statement.name.text);
    }
    const edges = new Set();
    imports.set(file, edges);
    const bindings = [];
    const localImports = new Map();
    for (const node of source.statements) {
      if (!ts.isImportDeclaration(node) || !ts.isStringLiteral(node.moduleSpecifier)) continue;
      const target = resolveImport(node.moduleSpecifier.text, file, srcRoot);
      if (!target || node.importClause?.isTypeOnly) continue;
      if (node.importClause?.name) localImports.set(node.importClause.name.text, target);
      const named = node.importClause?.namedBindings;
      if (named && ts.isNamedImports(named)) for (const binding of named.elements) if (!binding.isTypeOnly) localImports.set(binding.name.text, target);
    }
    const references = new Set();
    const initializers = new Map();
    const readReferences = (node) => {
      if (ts.isImportDeclaration(node) || ts.isTypeNode(node)) return;
      if (ts.isVariableDeclaration(node) && ts.isIdentifier(node.name) && node.initializer) initializers.set(node.name.text, node.initializer);
      if (ts.isIdentifier(node)) references.add(node.text);
      ts.forEachChild(node, readReferences);
    };
    readReferences(source);

    // A local component (`function Card()`) rendered as `<Card />` inside a
    // marker of the same file is nested in that marker, exactly as an
    // imported one is through `reach`.
    // @implements REQ-101 — ElementDesignText's CON-035/043/044 sit in local
    // components its WID-079 root renders.
    const fileMarkers = [];
    const usages = []; // { tag, stack, fn }: `<Tag>` rendered inside `fn`
    const fnName = (node) => {
      if (ts.isFunctionDeclaration(node) && node.name) return node.name.text;
      if (
        ts.isVariableDeclaration(node) &&
        ts.isIdentifier(node.name) &&
        node.initializer &&
        (ts.isArrowFunction(node.initializer) || ts.isFunctionExpression(node.initializer))
      ) {
        return node.name.text;
      }
      return null;
    };
    const enclosingFn = (node) => {
      for (let p = node.parent; p; p = p.parent) {
        if (ts.isFunctionLike(p)) return ts.isFunctionDeclaration(p) ? p : p.parent;
      }
      return source;
    };

    const visit = (node, stack, fn) => {
      if (ts.isImportDeclaration(node) && ts.isStringLiteral(node.moduleSpecifier)) {
        // Type-only imports render nothing, so they are not containment.
        const typeOnly = node.importClause?.isTypeOnly === true;
        const target = typeOnly ? null : resolveImport(node.moduleSpecifier.text, file, srcRoot);
        const clause = node.importClause;
        const names = [clause?.name?.text];
        if (clause?.namedBindings) {
          if (ts.isNamespaceImport(clause.namedBindings)) names.push(clause.namedBindings.name.text);
          else names.push(...clause.namedBindings.elements.filter((e) => !e.isTypeOnly).map((e) => e.name.text));
        }
        if (target && (!clause || names.some((name) => references.has(name)))) bindings.push(target);
      }
      const tag = ts.isJsxElement(node)
        ? node.openingElement.tagName
        : ts.isJsxSelfClosingElement(node)
          ? node.tagName
          : null;
      if (tag && ts.isIdentifier(tag)) usages.push({ tag: tag.text, stack, fn });
      if (tag && ts.isIdentifier(tag)) {
        const opening = ts.isJsxElement(node) ? node.openingElement : node;
        const seen = new Set();
        const props = (child) => {
          if (ts.isIdentifier(child)) {
            if (seen.has(child.text)) return;
            seen.add(child.text);
            if (localImports.has(tag.text) && localImports.has(child.text)) injected.push([localImports.get(tag.text), localImports.get(child.text)]);
            usages.push({ tag: child.text, stack, fn });
            if (initializers.has(child.text)) props(initializers.get(child.text));
          }
          ts.forEachChild(child, props);
        };
        for (const attribute of opening.attributes.properties) props(attribute);
      }
      // Render callbacks can return local components through a helper call,
      // e.g. <ViewCard>{data => card(data)}</ViewCard>.
      // @implements REQ-006
      if (ts.isCallExpression(node) && ts.isIdentifier(node.expression)) {
        usages.push({ tag: node.expression.text, stack, fn });
      }
      const marker = markerOf(node);
      // @implements REQ-006 — an unmarked DOM wrapper cannot borrow the
      // marker of a child or of an unrelated component it imports.
      // @implements REQ-101 — only what the root function itself returns is
      // its root; `items.map((i) => <li />)` returns from a callback inside it.
      if (tag && rootNames.has(fn) && /^[a-z]/.test(tag.getText()) && !marker) {
        let parent = node.parent;
        while (parent && (ts.isParenthesizedExpression(parent) || ts.isConditionalExpression(parent))) parent = parent.parent;
        if (parent && (ts.isReturnStatement(parent) || ts.isArrowFunction(parent)) && rootNames.has(fnName(enclosingFn(node)))) {
          unmarkedRoots.add(file);
        }
      }
      let next = stack;
      if (marker) {
        const { line } = source.getLineAndCharacterOfPosition(marker.node.getStart());
        for (const id of new Set(marker.values)) {
          const entry = { id, file, line: line + 1, ancestors: stack, root: stack.length === 0, fn };
          markers.push(entry);
          fileMarkers.push(entry);
        }
        next = [...stack, ...marker.values.filter(Boolean)];
      }
      const inner = fnName(node) ?? fn;
      ts.forEachChild(node, (child) => visit(child, next, inner));
    };
    visit(source, [], null);
    for (const target of bindings) edges.add(target);

    const inherited = new Map(); // fn → ids of the markers rendering it
    const inheritedOf = (fn, seen = new Set()) => {
      if (!fn || seen.has(fn)) return [];
      if (inherited.has(fn)) return inherited.get(fn);
      seen.add(fn);
      const ids = new Set();
      for (const u of usages) {
        if (u.tag !== fn) continue;
        for (const id of [...u.stack, ...inheritedOf(u.fn, seen)]) ids.add(id);
      }
      inherited.set(fn, [...ids]);
      return inherited.get(fn);
    };
    for (const m of fileMarkers) {
      m.ancestors = [...inheritedOf(m.fn), ...m.ancestors];
    }
    for (const m of fileMarkers) delete m.fn;
  }
  // A renderer passed as a prop is rendered by its receiving component.
  for (const [receiver, renderer] of injected) imports.get(receiver)?.add(renderer);
  return { files, markers, imports, unmarkedRoots };
}

/** Transitive "A renders B" closure over the import graph. */
function renderReach(imports) {
  const reach = new Map();
  for (const start of imports.keys()) {
    const seen = new Set();
    const queue = [...(imports.get(start) ?? [])];
    while (queue.length) {
      const next = queue.pop();
      if (seen.has(next)) continue;
      seen.add(next);
      queue.push(...(imports.get(next) ?? []));
    }
    reach.set(start, seen);
  }
  return reach;
}

// ──────────────────────────────────────────────────────────────────────
// Rules
// ──────────────────────────────────────────────────────────────────────

function check(opts) {
  const { elements, containers } = loadModel(opts.model);
  const { files, markers, imports, unmarkedRoots } = scanSources(opts.src);
  const reach = renderReach(imports);
  // Next's custom App registers views rendered by the page through the shell
  // registry. These imports belong to the page's render graph as well.
  const entries = files.filter((file) => relative(opts.src, file).startsWith("pages/"));
  const app = join(opts.src, "pages", "_app.tsx");
  for (const entry of entries) if (entry !== app) for (const file of reach.get(app) ?? []) reach.get(entry)?.add(file);
  const renderedFiles = new Set(entries.flatMap((file) => [file, ...(reach.get(file) ?? [])]));
  const errors = [];
  const where = (m) => `${relative(REPO, m.file)}:${m.line}`;

  const annotated = new Map(); // id → markers carrying it
  for (const marker of markers) {
    if (!marker.id) continue;
    if (!annotated.has(marker.id)) annotated.set(marker.id, []);
    annotated.get(marker.id).push(marker);
  }

  // Rule 1 — the value is an id that exists in the model.
  for (const marker of markers) {
    if (!marker.id) {
      errors.push({
        rule: "unknown-id",
        at: where(marker),
        message: `${ATTR} is a computed expression; the contract needs a literal element id`,
      });
      continue;
    }
    const element = elements.get(marker.id);
    if (!element) {
      errors.push({
        rule: "unknown-id",
        at: where(marker),
        message: `${ATTR}="${marker.id}" is not an element in the model`,
      });
    } else if (!UI_PREFIX.test(marker.id) || !UI_TYPES.has(element.type)) {
      errors.push({
        rule: "unknown-id",
        at: where(marker),
        message: `${ATTR}="${marker.id}" is a ${element.type ?? "?"}, not a screen/widget/control`,
      });
    }
  }

  // Rule 2 — DOM nesting mirrors the model hierarchy. Only containers that
  // are themselves annotated can be checked; one that never reaches the DOM
  // (a section, or a plugin screen absent from this tree) has no node to nest
  // under, and demanding one would report the model, not the markup.
  for (const [id, occurrences] of annotated) {
    if (entries.length && !occurrences.some((marker) => renderedFiles.has(marker.file))) continue;
    const possible = [...(containers.get(id) ?? [])].filter((c) => annotated.has(c));
    if (possible.length === 0) continue;
    const ok = occurrences.some((marker) =>
      possible.some((container) =>
        marker.ancestors.includes(container) ||
        annotated
          .get(container)
          .some((c) => c.file !== marker.file && reach.get(c.file)?.has(marker.file)),
      ),
    );
    if (!ok) {
      errors.push({
        rule: "nesting",
        at: where(occurrences[0]),
        message:
          `${id} is never nested inside ${possible.join(" or ")}; ` +
          `the model makes it a part of ${possible.length > 1 ? "one of those" : possible[0]}`,
      });
    }
  }

  // Rule 3 — every page and view root is a screen. This is the half of
  // "adding a new view without markup fails" that needs no model entry: the
  // file is there, so the screen is rendered, so it is marked.
  const screenRoots = files.filter((f) => {
    const name = basename(f, extname(f));
    const parts = relative(opts.src, f).split(/[\\/]/);
    if (parts[0] === "pages") return !name.startsWith("_");
    return (parts.includes("views") && name.endsWith("View")) ||
      (parts.includes("screens") && name.endsWith("Screen")) ||
      parts.includes("widgets") || name.endsWith("Widget");
  });
  for (const file of screenRoots) {
    const isView = !relative(opts.src, file).startsWith(`pages/`);
    // A view is a screen when its root is a screen, a widget filling the
    // view, or when it only composes a screen component that carries SCR-*.
    const rootOk = (m) => m.file === file && m.root && (isView ? !!m.id : /^SCR-/.test(m.id ?? ""));
    const composesScreen = isView && !unmarkedRoots.has(file) && [...(reach.get(file) ?? [])].some((f) =>
      markers.some((m) => m.file === f && m.root && UI_TYPES.has(elements.get(m.id)?.type)));
    if ((!markers.some(rootOk) || unmarkedRoots.has(file)) && !composesScreen) {
      errors.push({
        rule: "missing-marker",
        at: relative(REPO, file),
        message: `renders a screen but its root JSX element carries no ${ATTR}="SCR-*"`,
      });
    }
  }

  // Rule 4 — every part of an annotated element that is implemented in this
  // tree is annotated too.
  for (const [childId, child] of elements) {
      if (annotated.has(childId) || !UI_TYPES.has(child.type) || child.status === "deprecated") continue;
      const parent = [...(containers.get(childId) ?? [])].find((id) => annotated.has(id));
      if (!parent) continue;
      const implemented = child.provenance.filter((p) => existsSync(join(REPO, p)));
      if (implemented.length === 0) continue; // not implemented in this tree
      errors.push({
        rule: "missing-marker",
        at: implemented[0],
        message: `${childId} ("${child.file}") is a part of the rendered ${parent} but carries no ${ATTR}`,
      });
  }

  // Rule 5 — the bundler did not strip the attribute. A source-only lint
  // must explicitly opt out with --no-built; the acceptance command checks
  // the production export and must never pass without one.
  //
  // The id has to survive as the *value of this attribute*, not merely as a
  // string somewhere in a chunk: every id is also a `data-testid`, a CSS
  // class or a fixture string somewhere, so `includes(id)` would stay green
  // for a JSX transform that dropped the prop on its way to
  // `createElement`. Both shapes the build can emit are accepted — the
  // minified props object (`"data-spec-id":"SCR-006"`, quotes either way,
  // whitespace optional) and the pre-rendered HTML attribute
  // (`data-spec-id="SCR-006"`).
  if (opts.checkBuilt && !existsSync(opts.built)) {
    errors.push({ rule: "not-built", at: relative(REPO, opts.built), message: "production build directory is missing" });
  } else if (opts.checkBuilt) {
    // @implements REQ-006 — production props can contain conditional values;
    // parse their expressions so both literals must survive as this prop.
    const carried = new Set();
    let bundle = "";
    for (const file of walk(opts.built, (name) => /\.(js|html)$/.test(name))) {
      const text = readFileSync(file, "utf8");
      bundle += text;
      if (file.endsWith(".html")) {
        for (const match of text.matchAll(/data-spec-id=["']([^"']+)["']/g)) carried.add(match[1]);
        continue;
      }
      const source = ts.createSourceFile(file, text, ts.ScriptTarget.Latest, true, ts.ScriptKind.JS);
      const values = (node) => {
        if (ts.isStringLiteral(node)) carried.add(node.text);
        else if (ts.isParenthesizedExpression(node)) values(node.expression);
        else if (ts.isConditionalExpression(node)) { values(node.whenTrue); values(node.whenFalse); }
      };
      const visit = (node) => {
        if (ts.isPropertyAssignment(node) && (ts.isStringLiteral(node.name) || ts.isIdentifier(node.name)) && node.name.text === ATTR) values(node.initializer);
        ts.forEachChild(node, visit);
      };
      visit(source);
    }
    // Only modules reachable from a web entry point can render in production.
    // An unused import is not evidence that an otherwise unmounted view was
    // bundled. Source rules still cover new, unregistered views/widgets.
    for (const [id, occurrences] of annotated) {
      if (entries.length && !occurrences.some((m) => renderedFiles.has(m.file))) continue;
      if (carried.has(id)) continue;
      errors.push({
        rule: "not-built",
        at: where(occurrences[0]),
        message: bundle.includes(id)
          ? `${id} survives into ${relative(REPO, opts.built)} but not as a ${ATTR} value — the build kept the id and dropped the attribute`
          : `${id} is absent from the build in ${relative(REPO, opts.built)} — breakpoint bindings cannot resolve it`,
      });
    }
  }

  return { errors, markers, annotated, files };
}

// ──────────────────────────────────────────────────────────────────────

function main() {
  const opts = parseArgs(process.argv.slice(2));
  if (!opts.explicitModel && !existsSync(opts.model)) {
    console.log(
      `check-spec-id-markup: skipped (${relative(REPO, opts.model)} absent in public checkout)`,
    );
    return;
  }
  const { errors, markers, annotated, files } = check(opts);

  if (errors.length > 0) {
    console.error(`${ATTR} contract violated (REQ-006) — ${errors.length} problem(s):\n`);
    for (const error of errors) console.error(`  [${error.rule}] ${error.at}: ${error.message}`);
    console.error("\nSee aspects/non_functional/REQ-006.md for the contract.");
    process.exit(1);
  }

  console.log(
    `${ATTR} contract holds (REQ-006): ${markers.length} marker(s) for ` +
      `${annotated.size} element(s) across ${files.length} web UI source file(s).`,
  );
}

// Only when run as a script. Imported (by the render test, which wants the
// model reader and nothing else) this file must stay side-effect free.
if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main();
}

export { loadModel, check, UI_TYPES, UI_PREFIX, ATTR, REPO };
