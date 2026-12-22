// @vitest-environment node
/** @implements CON-071 @implements CON-103 @implements CON-103.render_inbox_tile @implements CON-134 — AxisMatrix tile styling contract, read from globals.css. */
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

const css = readFileSync(join(__dirname, "../../styles/globals.css"), "utf8");
const rule = (sel: string) => css.split("}").find((b) => b.includes(sel) && b.includes("{")) ?? "";

describe("AxisMatrix tiles (CON-071)", () => {
  it("tiles are bordered, min 44x32, 8px gap", () => {
    const tab = rule(".axis-switcher .section-tab {");
    expect(tab).toMatch(/min-width: 44px/);
    expect(tab).toMatch(/min-height: 32px/);
    expect(tab).toMatch(/(?<!min-)height: 32px/);
    expect(tab).toMatch(/border: 1px solid var\(--border\)/);
    expect(tab).toMatch(/background: var\(--bg-input\)/);
    expect(tab).toMatch(/text-decoration: none/);
    expect(css).toMatch(/\.axis-switcher-group \{[^}]*gap: 8px/);
    expect(css).toMatch(/\.axis-switcher \{ display: flex;[^}]*gap: 8px/);
  });
  it("touch tiles are 44px tall", () => {
    expect(css).toMatch(/pointer: coarse\)\s*\{\s*\.axis-switcher \.section-tab \{ min-height: 44px; height: 44px/);
  });
  it("hover uses the slim-toolbar hover token and differs from active", () => {
    expect(css).toMatch(/\.section-tab:not\(:disabled\):hover,[^}]*\{ background: var\(--header-btn-hover\)/);
    expect(css).toMatch(/\.section-tab\.active \{ background: var\(--accent\)/);
  });
  it("3 equal columns sized by the widest label, height set by tiles", () => {
    expect(css).toMatch(/grid-template-columns: repeat\(3, 1fr\); align-items: start/);
    expect(css).not.toMatch(/\.axis-switcher(?:\.expanded)?\s*\{[^}]*(?<!min-)height: \d+px/);
  });
  it("every tile fills an equal track set by the widest label of the whole matrix", () => {
    const wide = css.slice(css.indexOf("@media (min-width: 900px)"));
    expect(wide).toMatch(/\.axis-switcher \{ display: grid; width: max-content;[^}]*grid-template-columns: repeat\(3, 1fr\)/);
    expect(wide).toMatch(/\.axis-switcher \.section-tab \{[^}]*width: 100%/);
    expect(css).toMatch(/\.axis-switcher \.axis-cell-sizer \{ grid-column: 1; grid-row: 1; \}/);
  });
  it("hidden cells and empty slots keep their grid place, sized like a tile", () => {
    expect(css).toMatch(/\.axis-switcher \.axis-cell-hidden,\s*\.axis-switcher \.axis-cell-sizer \{ visibility: hidden; pointer-events: none; \}/);
    // slots carry .section-tab, so they take the 32 px tile height of Design x Graph
    const tab = rule(".axis-switcher .section-tab {");
    expect(tab).toMatch(/(?<!min-)height: 32px/);
    expect(tab).not.toMatch(/display: none/);
    const src = readFileSync(join(__dirname, "../AxisMatrix.tsx"), "utf8");
    expect(src).toMatch(/className="section-tab axis-cell-hidden"[^>]*aria-hidden="true"\s*style=\{\{ gridColumn: 1, gridRow: i \+ 1 \}\} data-axis-hidden=\{`slot-\$\{i\}`\}/);
  });
  it("collapses to path chips below 900px", () => {
    const m = css.slice(css.indexOf("@media (max-width: 899px)"));
    expect(m).toMatch(/\.axis-switcher-path \{ display: flex/);
    expect(m).toMatch(/\.axis-switcher:not\(\.expanded\) \.axis-switcher-group \{ display: none/);
  });
  // @implements CON-103 @implements CON-103.render_inbox_tile @implements CON-134
  it("inbox tile centers label when counter empty", () => {
    expect(css).not.toMatch(/\.axis-inbox-tile[^{]*::(?:after|before)/);
    expect(css).toMatch(/\.axis-switcher-inbox \{ display: grid; grid-template-columns: minmax\(max-content, 1fr\); \}/);
    expect(css).toMatch(/\.axis-switcher-inbox > \.axis-inbox-tile \{ grid-column: 1; grid-row: 1; text-align: center; \}/);
    const src = readFileSync(join(__dirname, "../AxisMatrix.tsx"), "utf8");
    expect(src).toMatch(/className="axis-switcher-group axis-switcher-inbox"/);
    expect(src).toMatch(/<span className="section-tab axis-cell-sizer" aria-hidden="true">\s*\{uiText\("axisInboxLabel"\)\}\s*<span className="axis-inbox-count">00<\/span>\s*<\/span>/);
  });
});
