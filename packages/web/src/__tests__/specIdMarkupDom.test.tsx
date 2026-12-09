// @implements REQ-006 — render the web UI and check its data-spec-id markup against the model:
// every screen/widget/control root carries an existing SCR-/WID-/CTL-(CON-) id and DOM nesting
// mirrors the model hierarchy. Removing a marker must fail the check.
import { execFileSync } from "node:child_process";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { App } from "../App";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

// The shared model reader (also used by the frontend lint) reads import.meta.url, so run it in a
// plain Node child process rather than through vite-node's jsdom transform.
const script = resolve(process.cwd(), "../../scripts/check-spec-id-markup.mjs");
const dump = `
  const m = await import(${JSON.stringify(pathToFileURL(script).href)});
  const { elements, containers } = m.loadModel(m.REPO + "/aspects");
  console.log(JSON.stringify({
    types: [...elements].map(([id, e]) => [id, e.type]),
    containers: [...containers].map(([id, set]) => [id, [...set]]),
    uiTypes: [...m.UI_TYPES],
    prefix: m.UI_PREFIX.source,
  }));`;
const model = JSON.parse(execFileSync(process.execPath, ["--input-type=module", "-e", dump], { encoding: "utf8" })) as {
  types: Array<[string, string | null]>;
  containers: Array<[string, string[]]>;
  uiTypes: string[];
  prefix: string;
};
const elements = new Map(model.types.map(([id, type]) => [id, { type }]));
const containers = new Map(model.containers.map(([id, set]) => [id, new Set(set)]));
const UI_TYPES = new Set(model.uiTypes);
const UI_PREFIX = new RegExp(model.prefix);

/** Ids every rendered UI root must carry, found by a marker-independent selector. */
const ROOTS: Array<{ id: string; selector: string }> = [
  { id: "SCR-006", selector: ".app-shell" },
  { id: "WID-031", selector: "button[aria-pressed]" },
];

function violations(container: HTMLElement): string[] {
  const out: string[] = [];
  for (const { id, selector } of ROOTS) {
    const node = container.querySelector(selector);
    if (!node) out.push(`${selector}: not rendered`);
    else if (node.getAttribute("data-spec-id") !== id) out.push(`${selector}: missing data-spec-id="${id}"`);
  }
  for (const node of container.querySelectorAll("[data-spec-id]")) {
    const id = node.getAttribute("data-spec-id") ?? "";
    const el = elements.get(id);
    if (!UI_PREFIX.test(id) || !el || !UI_TYPES.has(el.type ?? "")) {
      out.push(`unknown-id: ${id}`);
      continue;
    }
    const parent = node.parentElement?.closest("[data-spec-id]")?.getAttribute("data-spec-id");
    const allowed = containers.get(id) ?? new Set<string>();
    if (parent ? !allowed.has(parent) : el.type !== "screen") out.push(`nesting: ${id} inside ${parent ?? "nothing"}`);
  }
  return out;
}

let container: HTMLDivElement;
let root: Root;

beforeEach(async () => {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => {
    root.render(<App breakpointsReady={Promise.resolve(true)} />);
  });
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

describe("data-spec-id markup (REQ-006)", () => {
  it("every rendered root carries an existing model id and nests per the model", () => {
    expect(violations(container)).toEqual([]);
  });

  it("fails when a marker is removed", () => {
    container.querySelector("button[aria-pressed]")!.removeAttribute("data-spec-id");
    expect(violations(container)).toContain('button[aria-pressed]: missing data-spec-id="WID-031"');
  });

  it("fails when the screen marker is removed (widget loses its container)", () => {
    container.querySelector(".app-shell")!.removeAttribute("data-spec-id");
    expect(violations(container).length).toBeGreaterThan(0);
  });
});
