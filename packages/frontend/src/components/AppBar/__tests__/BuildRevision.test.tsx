// @vitest-environment jsdom
/** @implements REQ-219 */
import { act } from "react";
import { createRoot } from "react-dom/client";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import { ThemeSwitch } from "../ThemeSwitch";

async function render() {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  const host = document.createElement("div");
  document.body.appendChild(host);
  await act(async () => { createRoot(host).render(<ThemeSwitch />); });
  return host;
}

describe("build revision hint", () => {
  it("build revision hint shows snapshot id, build time and commit on a second line", async () => {
    process.env.NEXT_PUBLIC_BUILD_REVISION = "snap-1";
    process.env.NEXT_PUBLIC_BUILD_TIME = "2026-10-27T00:00:00Z";
    process.env.NEXT_PUBLIC_BUILD_COMMIT = "abcdef1234567890";
    const host = await render();
    const btn = host.querySelector("[data-testid=theme-switch]") as HTMLElement;
    expect(btn.getAttribute("data-tip")).toBe("Snapshot snap-1 · Built 2026-10-27T00:00:00Z\nCommit abcdef1234567890");
    expect(btn.getAttribute("title")).toBe(btn.getAttribute("data-tip"));
    expect(btn.getAttribute("aria-label")).toBeTruthy();
    expect(host.querySelector("[data-testid=about-open]")).toBeNull();
    const before = btn.getAttribute("data-theme-choice");
    await act(async () => { btn.click(); });
    expect(btn.getAttribute("data-theme-choice")).not.toBe(before);
  });

  it("build revision hint values are non-empty strings and no line of its own is rendered", async () => {
    delete process.env.NEXT_PUBLIC_BUILD_REVISION;
    process.env.NEXT_PUBLIC_BUILD_TIME = "  ";
    process.env.NEXT_PUBLIC_BUILD_COMMIT = "abcdef1";
    const host = await render();
    const tip = (host.querySelector("[data-testid=theme-switch]") as HTMLElement).getAttribute("data-tip")!;
    expect(tip).toBe("Snapshot unknown · Built unknown\nCommit abcdef1");
    expect(host.querySelector("[data-testid=build-revision]")).toBeNull();
  });

  it("build revision hint leaves nothing above the axis matrix and no About or build line in the page", () => {
    const page = readFileSync(resolve(__dirname, "../../../pages/index.tsx"), "utf8");
    const corner = page.indexOf('className="axis-matrix-corner"');
    const shell = page.indexOf('<div className="main-content">');
    expect(corner).toBeGreaterThan(shell);
    const above = page.slice(shell, corner).replace(/\{\/\*[\s\S]*?\*\/\}/g, "");
    expect(above).not.toMatch(/BuildRevision|buildHint|buildInfo|About|build-revision/);
    // the only sibling before the matrix is the optional project ticker
    expect(above).toContain("<ProjectTicker");
    expect(page).not.toMatch(/about-open|build-revision|BuildLine/);
  });
});
