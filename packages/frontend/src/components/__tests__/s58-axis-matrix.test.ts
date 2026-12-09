// @vitest-environment node
/** @implements CON-071 — s58-axis-matrix: tiles, hover, collapse, hover vs held, height (read from globals.css). */
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

const css = readFileSync(join(__dirname, "../../styles/globals.css"), "utf8");
const rule = (sel: string) => css.split("}").find((b) => b.includes(sel) && b.includes("{")) ?? "";

describe("s58-axis-matrix (CON-071)", () => {
  it("s58-axis-matrix tiles: bordered, min 44x32, 8px gap, one equal width", () => {
    const tab = rule(".axis-switcher .section-tab {");
    expect(tab).toMatch(/min-width: 44px/);
    expect(tab).toMatch(/min-height: 32px/);
    expect(tab).toMatch(/border: 1px solid var\(--border\)/);
    expect(tab).toMatch(/background: var\(--bg-input\)/);
    expect(tab).toMatch(/text-decoration: none/);
    expect(css).toMatch(/\.axis-switcher-group \{[^}]*gap: 8px/);
    const wide = css.slice(css.indexOf("@media (min-width: 900px)"));
    expect(wide).toMatch(/grid-template-columns: repeat\(3, 1fr\)/);
    expect(wide).toMatch(/\.axis-switcher \.section-tab \{[^}]*width: 100%/);
  });

  it("s58-axis-matrix hover: the slim-toolbar hover token", () => {
    expect(css).toMatch(/\.axis-switcher \.section-tab:not\(:disabled\):hover,[^}]*\{ background: var\(--header-btn-hover\)/);
  });

  it("s58-axis-matrix collapse: path chips below 900px", () => {
    const m = css.slice(css.indexOf("@media (max-width: 899px)"));
    expect(m).toMatch(/\.axis-switcher-path \{ display: flex/);
    expect(m).toMatch(/\.axis-switcher:not\(\.expanded\) \.axis-switcher-group \{ display: none/);
  });

  it("s58-axis-matrix hover vs held: a hovered selected cell stays active, a held cell uses the held token", () => {
    expect(css).toMatch(/\.axis-switcher \.section-tab\.active:not\(:disabled\):hover \{ background: var\(--tile-bg-active\)/);
    expect(css).toMatch(/\.axis-switcher \.section-tab\.pressed:not\(:disabled\):hover \{ background: var\(--tile-bg-held\)/);
    expect(css).not.toMatch(/\.section-tab:not\(:disabled\):hover,[^}]*\{ background: var\(--tile-bg-held\)/);
  });

  it("s58-axis-matrix height: set by the tiles, no fixed matrix height", () => {
    expect(css).toMatch(/grid-template-columns: repeat\(3, 1fr\); align-items: start/);
    expect(css).not.toMatch(/\.axis-switcher(?:\.expanded)?\s*\{[^}]*(?<!min-)height: \d+px/);
  });
});
