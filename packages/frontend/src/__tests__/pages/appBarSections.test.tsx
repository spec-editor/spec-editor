// @vitest-environment jsdom
/**
 * @implements WID-056
 * @implements REQ-135
 *
 * Routing-level integration test: mounts the real shell page
 * (`pages/index.tsx`), drives it through every registered section via the
 * real `AxisMatrix` clicks (the same navigation a user drives), and
 * asserts the slim toolbar (`.slim-toolbar`, which replaced the app bar's
 * `.appbar-actions` row) holds every registered header action exactly once
 * (a plugin's "Breakpoint" button in production; stood in here by a
 * throwaway registration, per this package's core/plugin boundary — see
 * `check_public_tree.py` — which never names a private plugin's own
 * features) and no Inbox control — the Inbox is a tile of the AxisMatrix
 * (CON-104) — plus Spec's own authoring action (`EditToolbar`/"＋ New
 * element") while, and only while, the Spec section is active.
 *
 * Heavy per-view content (`Sidebar`, `MermaidDiagram`, `ElementDetail`,
 * `ValidationPanel`) is mocked out: none of it is part of the App bar
 * under test, and mounting it for real would make this a test of the
 * Spec tree/diagram/validation panels instead. `EditToolbar` is the real component — it IS the App bar action
 * this suite exists to pin.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { invalidateElementList } from "@/mcp/elementList";
import { registerHeaderAction, registerSection } from "@/shell/registry";
import Home from "@/pages/index";

const { mcp, callToolJson, listTools } = vi.hoisted(() => {
  const callToolJson = vi.fn();
  const listTools = vi.fn();
  return { callToolJson, listTools, mcp: { initialize: vi.fn(), callToolJson, listTools } };
});

vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));
vi.mock("@/mcp/useSseEvents", () => ({ useSseEvents: () => {} }));
vi.mock("@/components/MermaidDiagram", () => ({ MermaidDiagram: () => null }));
vi.mock("@/components/sidebar/Sidebar", () => ({ Sidebar: () => null }));
vi.mock("@/components/ElementDetail", () => ({ ElementDetail: () => null }));
vi.mock("@/components/ValidationPanel", () => ({ ValidationPanel: () => null }));

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

// ── A stand-in for a plugin's global header action ("Breakpoint" in
// production) — a throwaway id/label, never a real plugin feature name, so
// this suite tests the GENERIC "header actions render globally, exactly
// once" contract without naming anything `scripts/check_public_tree.py`
// would flag. ──────────────────────────────────────────────────────────
function FakeGlobalAction() {
  return <button data-testid="fake-global-action">Fake global action</button>;
}

function Noop() {
  return null;
}

// Real id "spec": `pages/index.tsx` hardcodes `sidebarTab === "spec"` to
// gate `EditToolbar` — the one thing under test that needs the real id,
// not a throwaway. The other two stand in for "any other section",
// generically (order 20/30, never a named plugin screen).
registerSection({
  id: "spec",
  label: "Spec",
  order: 10,
  views: [{ id: "diagram", label: "Diagram", tip: "", timeAxis: "design", mediaAxis: "text", component: Noop }],
});
registerSection({
  id: "sec-b",
  label: "Section B",
  order: 20,
  views: [{ id: "view-b", label: "View B", tip: "", component: Noop, timeAxis: "design", mediaAxis: "image" }],
});
registerSection({
  id: "sec-c",
  label: "Section C",
  order: 30,
  views: [{ id: "view-c", label: "View C", tip: "", component: Noop, timeAxis: "run", mediaAxis: "text" }],
});
registerHeaderAction(FakeGlobalAction);

let container: HTMLDivElement;
let root: Root | undefined;

async function flush() {
  await act(async () => {
    await new Promise((r) => setTimeout(r, 0));
    await new Promise((r) => setTimeout(r, 0));
  });
}

async function mount() {
  await act(async () => {
    root = createRoot(container);
    root.render(<Home />);
  });
  await flush();
}

function click(el: Element) {
  act(() => {
    el.dispatchEvent(new MouseEvent("click", { bubbles: true }));
  });
}

function toolbar(): HTMLElement {
  return container.querySelector('.slim-toolbar[data-spec-id="WID-056"]')!;
}

/** The toolbar holds each header action once and no Inbox control (CON-104). */
function expectGlobalActions() {
  expect(container.querySelector(".appbar-actions")).toBeNull();
  expect(container.querySelectorAll('[data-spec-id="WID-056"]')).toHaveLength(1);
  expect(toolbar().querySelectorAll('[data-testid="fake-global-action"]')).toHaveLength(1);
  expect(container.querySelectorAll('[data-testid="fake-global-action"]')).toHaveLength(1);
  expect(toolbar().querySelector('[data-spec-id="CON-103"]')).toBeNull();
  expect(container.querySelectorAll('[data-spec-id="CON-103"]')).toHaveLength(1);
}

// Each section's single view above is tagged with a distinct (timeAxis,
// mediaAxis) pair so clicking the two `AxisMatrix` (COM-510) toggles can
// reach it.
const SECTION_AXES: Record<string, { time: "design" | "run"; media: "text" | "image" | "dynamic" }> = {
  spec: { time: "design", media: "text" },
  "sec-b": { time: "design", media: "image" },
  "sec-c": { time: "run", media: "text" },
};

async function goToSection(id: string) {
  const axes = SECTION_AXES[id];
  click(container.querySelector(`[data-testid="axis-time-${axes.time}"]`)!);
  await flush();
  click(container.querySelector(`[data-testid="axis-media-${axes.media}"]`)!);
  await flush();
}

function newElementButtons(): Element[] {
  return [...container.querySelectorAll("button")].filter((b) => b.textContent === "＋ New element");
}

beforeEach(() => {
  vi.stubGlobal("matchMedia", vi.fn(() => ({
    matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn(),
  })));
  // Each test is its own page load: REQ-038's shared
  // `list_all_elements` result is cached until invalidated, and the page
  // address keeps the axes the previous test left in it (COM-510).
  invalidateElementList();
  window.localStorage.clear();
  // These checks start in Spec; the bare root opens Inbox (REQ-193).
  window.history.replaceState(null, "", "/?view=diagram");
  callToolJson.mockReset();
  callToolJson.mockImplementation(async (tool: string) => {
    if (tool === "get_methodology") return { aspects: [] };
    if (tool === "list_questions") return { questions: [] };
    return {};
  });
  listTools.mockReset();
  listTools.mockResolvedValue([{ name: "write_element" }]);
  container = document.createElement("div");
  document.body.appendChild(container);
});

afterEach(() => {
  act(() => root?.unmount());
  container.remove();
  root = undefined;
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("App bar across every section (WID-056)", () => {
  /** @implements SRC-1256 */
  it("keeps each screen title in the shell header across section changes", async () => {
    await mount();
    for (const [id, label] of [["spec", "Diagram"], ["sec-b", "View B"], ["sec-c", "View C"], ["spec", "Diagram"]]) {
      await goToSection(id);
      const title = toolbar().querySelector('[data-testid="screen-title"]');
      // CON-149: the header holds the view's question line, not its name.
      expect(title?.querySelectorAll('[data-spec-id="CON-149"]')).toHaveLength(1);
      expect(title?.textContent).not.toBe(label);
      expect(container.querySelectorAll('[data-testid="screen-title"]')).toHaveLength(1);
      expect(container.querySelector('.page-content [data-testid="screen-title"]')).toBeNull();
    }
  });

  it("shows every registered header action exactly once and no Inbox control, in the slim toolbar, on first render", async () => {
    await mount();

    expectGlobalActions();
  });

  it("shows New element only while Spec is active, and hides — not disables — it everywhere else", async () => {
    await mount();

    // Starts on Spec (the lowest-order registered section).
    expect(newElementButtons()).toHaveLength(1);
    expect(toolbar().contains(newElementButtons()[0])).toBe(true);

    await goToSection("sec-b");
    expect(newElementButtons()).toHaveLength(0);
    // Hidden, not present-but-disabled: no trace of the control at all.
    expect(container.querySelector('[data-tip="Open a form to create a new element in the current aspect."]')).toBeNull();

    await goToSection("sec-c");
    expect(newElementButtons()).toHaveLength(0);

    await goToSection("spec");
    expect(newElementButtons()).toHaveLength(1);
  });

  it("keeps every header action present, exactly once, and no Inbox control, across every section", async () => {
    await mount();

    for (const id of ["spec", "sec-b", "sec-c"]) {
      await goToSection(id);
      expectGlobalActions();
    }
  });

  it("never renders New element more than once anywhere in the document, across any section", async () => {
    await mount();

    for (const id of ["spec", "sec-b", "sec-c", "spec"]) {
      await goToSection(id);
      expect(newElementButtons().length).toBeLessThanOrEqual(1);
    }
  });

  // @implements COM-3232
  it("publish_action calls POST /api/publish and displays the live link", async () => {
    const fetchMock = vi.fn(async () =>
      new Response(JSON.stringify({ ok: true, url: "https://live.example/snap/abc123" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    await mount();

    const btn = toolbar().querySelector('[data-testid="publish-action-button"]') as HTMLButtonElement | null;
    expect(btn).not.toBeNull();
    click(btn!);
    await flush();

    expect(fetchMock).toHaveBeenCalledWith("/api/publish", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    const link = document.body.querySelector('[data-testid="publish-action-link"]') as HTMLAnchorElement | null;
    expect(link?.getAttribute("href")).toBe("https://live.example/snap/abc123");
    expect(link?.textContent).toBe("https://live.example/snap/abc123");
  });
});
