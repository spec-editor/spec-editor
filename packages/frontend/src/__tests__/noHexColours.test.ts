/**
 * @implements REQ-128
 * Audit: every UI colour comes from a CSS custom property. Hex literals are
 * allowed only inside custom-property declarations (`--name: #abc;`) and in
 * test files.
 */
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

const SRC = join(__dirname, "..");
const PLUGINS = join(__dirname, "../../../../plugins");
const HEX = /#[0-9a-fA-F]{3,8}\b/;

function walk(dir: string, out: string[] = []): string[] {
  let names: string[] = [];
  try {
    names = readdirSync(dir);
  } catch {
    return out;
  }
  for (const n of names) {
    if (n === "node_modules" || n === "__tests__" || n === "test") continue;
    const p = join(dir, n);
    if (statSync(p).isDirectory()) walk(p, out);
    else if (/\.(tsx?|css)$/.test(n) && !/\.test\.tsx?$/.test(n)) out.push(p);
  }
  return out;
}

function offending(file: string): string[] {
  const text = readFileSync(file, "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
  return text
    .split("\n")
    .filter((l) => HEX.test(l) && !/^\s*--[\w-]+\s*:/.test(l))
    .map((l) => `${file}: ${l.trim()}`);
}

describe("theme colour audit", () => {
  it("has no hex colours outside custom-property declarations", () => {
    let plugins: string[] = [];
    try {
      plugins = readdirSync(PLUGINS);
    } catch {
      plugins = [];
    }
    const pluginUis = plugins.map((p) => join(PLUGINS, p, "ui/src"));
    const bad = [walk(SRC), ...pluginUis.map((d) => walk(d))].flat().flatMap(offending);
    expect(bad).toEqual([]);
  });

  it("defines dark, light and prefers-color-scheme overrides", () => {
    const css = readFileSync(join(SRC, "styles/globals.css"), "utf8");
    expect(css).toContain('[data-theme="dark"]');
    expect(css).toContain('[data-theme="light"]');
    expect(css).toMatch(/@media \(prefers-color-scheme: dark\)\s*{\s*:root:not\(\[data-theme\]\)/);
  });
});
