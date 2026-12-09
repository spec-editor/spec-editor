// @vitest-environment jsdom
/**
 * TC-CR-061 / TC-CR-062 — the Reqs tree's own wiring of `TruncatedLabel`
 * (WID-014/016).
 *
 * `TruncatedLabel.test.tsx` covers the label primitive in isolation; this
 * file covers what ElementTree does with it: a clipped element title
 * reveals its FULL text through the shared delayed tooltip, a title that
 * fits stays silent (TC-CR-061), and attaching the label neither swallows
 * the tree's own interactions nor leaks a tooltip across the background
 * refresh (TC-CR-062 — see that describe block's own comment).
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { LOAD_WINDOW_MS, invalidateElementList } from "@/mcp/elementList";
import { LOADING_TIMEOUT_MS } from "@/config/uiPresentation";
import { TREE_EXPANDED_ASPECTS_STORAGE_KEY } from "@/components/sidebar/treeModel";
import { TOOLTIP_DELAY_MS, TooltipLayer } from "../Tooltip";
import { ElementTree } from "../ElementTree";

// `vi.hoisted` so the mock factory below (which vitest hoists above the
// imports) can reach the spy without hitting its temporal dead zone. The
// stand-in client is a single stable object, like the real provider's —
// a fresh one per render would re-arm ElementTree's `load` effect
// forever.
const { mcp, callToolJson, sse } = vi.hoisted(() => {
  const callToolJson = vi.fn(async (_tool?: string, _args?: unknown): Promise<any> => ({
    elements: ELEMENTS,
  }));
  // The callbacks ElementTree last handed `useSseEvents`, so a test can
  // fire the real thing (see `fireElementUpdated`).
  const sse: { callbacks: Record<string, ((data: unknown) => void) | undefined> } = {
    callbacks: {},
  };
  return { callToolJson, mcp: { callToolJson }, sse };
});

vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));
// jsdom has no EventSource, so the transport itself is stubbed out (it has
// its own tests) — but the callbacks are captured rather than dropped, so
// the TC-CR-062 cases below can drive a real background refresh.
vi.mock("@/mcp/useSseEvents", () => ({
  useSseEvents: (callbacks: Record<string, ((data: unknown) => void) | undefined>) => {
    sse.callbacks = callbacks;
  },
}));

/** Reads of the element list; the tree's separate `list_trace` call is not one. */
const listReads = () => callToolJson.mock.calls.filter(([tool]) => tool !== "list_trace").length;

const LONG_TITLE = "A module whose title is far too long to fit in the narrow sidebar";
const SHORT_TITLE = "Login";

const ELEMENTS = [
  { id: "MOD-001", aspect: "modules", element_type: "module", title: LONG_TITLE, status: "draft" },
  { id: "MOD-002", aspect: "modules", element_type: "module", title: SHORT_TITLE, status: "draft" },
];

// WID-061 fixture: MOD-002 and SRC-001 have no relationships, MOD-001 and
// SRC-002 (a different aspect, so its group must also disappear when
// filtered) do.
const UNLINKED_ELEMENTS = [
  { id: "MOD-001", aspect: "modules", element_type: "module", title: "Linked module", status: "draft", is_unlinked: false },
  { id: "MOD-002", aspect: "modules", element_type: "module", title: "Orphan module", status: "draft", is_unlinked: true },
  { id: "SRC-001", aspect: "source", element_type: "requirement", title: "Orphan requirement", status: "draft", is_unlinked: true },
  { id: "SRC-002", aspect: "source", element_type: "requirement", title: "Linked requirement", status: "draft", is_unlinked: false },
];
const UNLINKED_IDS = ["MOD-002", "SRC-001"];
const FILTER_GROUPS = [
  { id: "MOD-001", aspect: "modules", element_type: "module", title: "Shared target", status: "draft", is_unlinked: true },
  { id: "SRC-196", aspect: "source", element_type: "requirement", title: "Shared target source", status: "draft", is_unlinked: true },
  { id: "SRC-197", aspect: "source", element_type: "requirement", title: "Other source", status: "confirmed", is_unlinked: false },
  { id: "SCN-001", aspect: "scenarios", element_type: "scenario", title: "Shared target scenario", status: "draft", is_unlinked: true },
];

/** A `callToolJson` mock that answers `list_all_elements` the way the real
 * server does — `unlinked_count` plus a per-element `is_unlinked` flag, on
 * the one unfiltered response the whole page load shares (REQ-038), so the
 * tree's WID-061 filter never needs a second call. */
function mockUnlinkedAware() {
  callToolJson.mockImplementation(async () => ({
    elements: UNLINKED_ELEMENTS,
    unlinked_count: UNLINKED_IDS.length,
  }));
}

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

/** jsdom does no layout, so the two properties `isClipped` reads are 0 on
 * every element. Fake a monospace-ish layout instead — each label is
 * `PANEL_PX` wide and its text `CHAR_PX` per character — so that within
 * one rendered tree the long title (and the aspect header's label)
 * overflow while the short title doesn't. */
const CHAR_PX = 10;
const PANEL_PX = 80;

let layerContainer: HTMLDivElement;
let layerRoot: Root;
let container: HTMLDivElement;
let root: Root;

function titleOf(elementId: string): HTMLElement {
  return container.querySelector(
    `[data-element-id="${elementId}"] .element-title`,
  ) as HTMLElement;
}

function aspectLabel(): HTMLElement {
  return container.querySelector('[data-aspect-header="modules"] .aspect-label') as HTMLElement;
}

function currentTooltip(): HTMLElement | null {
  return document.querySelector(".ui-tooltip");
}

function click(el: HTMLElement) {
  act(() => {
    el.dispatchEvent(new MouseEvent("click", { bubbles: true }));
  });
}

function hover(el: HTMLElement) {
  act(() => {
    el.dispatchEvent(new MouseEvent("mouseover", { bubbles: true }));
  });
  act(() => {
    vi.advanceTimersByTime(TOOLTIP_DELAY_MS);
  });
}

/**
 * Mounts the tree and waits out its initial `list_all_elements` fetch —
 * on REAL timers, since React's async `act()` never settles while they're
 * faked. Fake timers are installed afterwards, for the tooltip delay the
 * tests then step through.
 */
async function renderTree(props: Partial<ElementTreeTestProps> = {}) {
  await act(async () => {
    root = createRoot(container);
    root.render(<ElementTree {...props} />);
  });
  // REQ-073: the light list asks one task after the mount, not in it.
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  // Only the clock the tooltip delay runs on — leaving microtasks real so
  // `await act(async () => ...)` still settles the refetches below.
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
}

interface ElementTreeTestProps {
  onSelectElement: (id: string) => void;
  onSelectAspect: (aspect: string) => void;
}

/** Drives the background refresh the way the server does: an
 * `element_updated` SSE event, after which `load()` refetches whatever
 * `callToolJson` now returns. */
async function fireElementUpdated() {
  await act(async () => {
    sse.callbacks.onElementUpdated?.({
      action: "update",
      elementId: "MOD-002",
      aspect: "modules",
    });
    // REQ-073: the refetch is asked one (faked) task later.
    await vi.advanceTimersByTimeAsync(0);
  });
}

/** Types into the tree's filter box through the native value setter, which
 * is what React's synthetic `onChange` listens for. */
function typeFilter(value: string) {
  const input = container.querySelector("input") as HTMLInputElement;
  const setValue = Object.getOwnPropertyDescriptor(
    window.HTMLInputElement.prototype,
    "value",
  )!.set!;
  act(() => {
    setValue.call(input, value);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
}

beforeEach(() => {
  // Each test is its own page load: REQ-038's shared
  // `list_all_elements` result is cached until invalidated.
  invalidateElementList();
  callToolJson.mockReset();
  callToolJson.mockImplementation(async () => ({ elements: ELEMENTS }));
  window.localStorage.clear();
  // WID-061: ElementTree now reads/writes its filters to the URL — reset
  // between tests so one test's `replaceState` can't leak into the next.
  window.history.replaceState(null, "", "/");
  vi.spyOn(HTMLElement.prototype, "scrollWidth", "get").mockImplementation(function (
    this: HTMLElement,
  ) {
    return (this.textContent ?? "").length * CHAR_PX;
  });
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(PANEL_PX);
  // jsdom doesn't implement scrollIntoView (used by the focusAspect/
  // selectedId scroll-into-view effects) — stub it so those effects don't
  // throw in the background rAF callback they run in.
  HTMLElement.prototype.scrollIntoView = vi.fn();
  layerContainer = document.createElement("div");
  document.body.appendChild(layerContainer);
  container = document.createElement("div");
  document.body.appendChild(container);
  act(() => {
    layerRoot = createRoot(layerContainer);
    layerRoot.render(<TooltipLayer />);
  });
});

afterEach(() => {
  vi.useRealTimers();
  act(() => {
    root?.unmount();
    layerRoot.unmount();
  });
  layerContainer.remove();
  container.remove();
  vi.restoreAllMocks();
});

describe("ElementTree — truncated element titles (TC-CR-061)", () => {
  it("reveals the full title of a clipped row through the shared tooltip", async () => {
    await renderTree();
    const title = titleOf("MOD-001");
    expect(title.textContent).toBe(LONG_TITLE);

    act(() => {
      title.dispatchEvent(new MouseEvent("mouseover", { bubbles: true }));
    });
    act(() => {
      vi.advanceTimersByTime(TOOLTIP_DELAY_MS - 200);
    });
    expect(currentTooltip()).toBeNull(); // still inside the standard delay

    act(() => {
      vi.advanceTimersByTime(200);
    });
    expect(currentTooltip()?.textContent).toBe(LONG_TITLE);
    // CON-004 clause 7: the layer owns the ARIA wiring — the label itself
    // gets no `aria-label` mirror, its DOM text is already the full string.
    expect(title.getAttribute("aria-describedby")).toBe(currentTooltip()?.id);
    expect(title.hasAttribute("aria-label")).toBe(false);
  });

  it("stays silent for a title that is not truncated", async () => {
    await renderTree();
    const title = titleOf("MOD-002");
    hover(title);
    expect(currentTooltip()).toBeNull();
    expect(title.hasAttribute("data-tip")).toBe(false);
  });

  it("still selects the element when its title is clicked", async () => {
    const onSelectElement = vi.fn();
    await renderTree({ onSelectElement });
    const title = titleOf("MOD-001");
    hover(title);
    act(() => {
      title.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    expect(onSelectElement).toHaveBeenCalledWith("MOD-001");
  });
});

describe("ElementTree — truncated aspect headers", () => {
  it("shows the full group label rather than the header's generic tip", async () => {
    await renderTree();
    hover(aspectLabel());
    expect(currentTooltip()?.textContent).toBe("🧩 Modules");
  });
});

/**
 * TC-CR-062 — the tooltip wrappers must be inert with respect to the tree's
 * own behaviour, and must not outlive the rows they're attached to.
 *
 * The two halves below are the two ways a tooltip can go wrong once it's
 * wrapped around a live control rather than a static button: it can EAT an
 * interaction (the wrapper sits between the pointer and the row's own
 * handler), or it can OUTLIVE its anchor (the row is replaced by the
 * background refresh while the pointer still rests on it, so no `mouseout`
 * ever arrives — the case `hideTooltip()` exists for).
 */
describe("ElementTree — tooltips don't intercept interactions (TC-CR-062)", () => {
  it("temporarily reveals a matching collapsed aspect and restores browsing state", async () => {
    window.localStorage.setItem("specEditor.expandedAspects", JSON.stringify(["modules"]));
    await renderTree();
    const chevron = container.querySelector('[data-aspect-header="modules"] .aspect-chevron') as HTMLElement;
    click(chevron);
    expect(titleOf("MOD-001")).toBeNull();

    typeFilter("Login");
    expect(titleOf("MOD-002")).not.toBeNull();
    typeFilter("");
    expect(titleOf("MOD-001")).toBeNull();
    expect(titleOf("MOD-002")).toBeNull();
  });

  it("still expands and collapses the group from a header carrying a label", async () => {
    await renderTree();
    const chevron = container.querySelector(
      '[data-aspect-header="modules"] .aspect-chevron',
    ) as HTMLElement;
    hover(aspectLabel()); // tooltip live on the label next to the chevron
    expect(currentTooltip()).not.toBeNull();

    click(chevron);
    expect(titleOf("MOD-001")).toBeNull();
    click(chevron);
    expect(titleOf("MOD-001")).not.toBeNull();
  });

  it("still selects the aspect when the click lands on the label itself", async () => {
    const onSelectAspect = vi.fn();
    await renderTree({ onSelectAspect });
    const label = aspectLabel();
    hover(label);
    click(label);
    expect(onSelectAspect).toHaveBeenCalledWith("modules");
  });

  it("still filters the tree while labels carry tooltips", async () => {
    await renderTree();
    hover(titleOf("MOD-001")); // tag MOD-001's label with a live tip

    typeFilter("Login");
    expect(titleOf("MOD-001")).toBeNull();
    expect(titleOf("MOD-002")).not.toBeNull();

    typeFilter("");
    expect(titleOf("MOD-001")).not.toBeNull();
  });
});

describe("ElementTree — filtering reveals matches and preserves browsing state (WID-014)", () => {
  beforeEach(() => {
    callToolJson.mockImplementation(async () => ({ elements: FILTER_GROUPS }));
  });

  it("reveals matching rows in a collapsed aspect, including multiple matching groups, then restores expansion", async () => {
    window.localStorage.setItem(TREE_EXPANDED_ASPECTS_STORAGE_KEY, JSON.stringify(["scenarios"]));
    await renderTree();

    // Sources starts collapsed in the saved browsing state.
    expect(titleOf("SRC-196")).toBeNull();
    typeFilter("Shared target");
    expect(titleOf("SRC-196")).not.toBeNull();
    expect(titleOf("MOD-001")).not.toBeNull();
    expect(titleOf("SCN-001")).not.toBeNull();
    expect(container.querySelectorAll("[data-aspect-header]")).toHaveLength(3);

    typeFilter("");
    expect(titleOf("SRC-196")).toBeNull();
    expect(titleOf("MOD-001")).toBeNull();
    expect(titleOf("SCN-001")).not.toBeNull();
  });

  it("combines text, status, and unlinked filters and shows empty state only when no rows match", async () => {
    await renderTree();
    typeFilter("Shared target");
    click(container.querySelector('[data-testid="tree-unlinked-toggle"]') as HTMLElement);
    const status = container.querySelector('[data-testid="tree-status-filter"]') as HTMLSelectElement;
    act(() => {
      status.value = "draft";
      status.dispatchEvent(new Event("change", { bubbles: true }));
    });

    expect(titleOf("MOD-001")).not.toBeNull();
    expect(titleOf("SRC-196")).not.toBeNull();
    expect(container.querySelector(".tree-list .empty-state")).toBeNull();

    typeFilter("no such element");
    expect(container.querySelector(".tree-list .empty-state")?.textContent).toBe("All elements have links");
    expect(container.querySelectorAll("[data-element-id]")).toHaveLength(0);
  });
});

describe("ElementTree — tooltips don't leak across a refresh (TC-CR-062)", () => {
  it("re-renders on element_updated with the tooltip still working", async () => {
    await renderTree();
    await fireElementUpdated();
    expect(listReads()).toBe(2); // initial load + refresh
    // The row survived the refresh, and so does its tooltip.
    hover(titleOf("MOD-001"));
    expect(currentTooltip()?.textContent).toBe(LONG_TITLE);
  });

  it("drops a shown tooltip when its row vanishes under the pointer", async () => {
    await renderTree();
    hover(titleOf("MOD-001"));
    expect(currentTooltip()).not.toBeNull();

    // The refresh returns a list without MOD-001: the hovered row unmounts
    // without ever firing `mouseout`.
    callToolJson.mockImplementation(async () => ({ elements: [ELEMENTS[1]] }));
    await fireElementUpdated();

    expect(titleOf("MOD-001")).toBeNull();
    expect(currentTooltip()).toBeNull();
  });

  it("never fires a tooltip whose row was dropped mid-delay", async () => {
    await renderTree();
    act(() => {
      titleOf("MOD-001").dispatchEvent(new MouseEvent("mouseover", { bubbles: true }));
    });
    act(() => {
      vi.advanceTimersByTime(TOOLTIP_DELAY_MS - 200);
    });
    expect(currentTooltip()).toBeNull(); // timer armed, nothing shown yet

    callToolJson.mockImplementation(async () => ({ elements: [ELEMENTS[1]] }));
    await fireElementUpdated();

    // The pending timer must have been cancelled with the row, not merely
    // been beaten to the finish line.
    act(() => {
      vi.advanceTimersByTime(TOOLTIP_DELAY_MS);
    });
    expect(currentTooltip()).toBeNull();
    expect(vi.getTimerCount()).toBe(0);
  });
});

describe("ElementTree — journal-sourced element_updated is deduped with onJournalEvent", () => {
  it('does not reload when `source` is "journal" (onJournalEvent already covers it)', async () => {
    await renderTree();
    expect(listReads()).toBe(1); // initial load only

    await act(async () => {
      sse.callbacks.onElementUpdated?.({
        action: "changed",
        elementId: "MOD-002",
        aspect: "modules",
        source: "journal",
      });
    });

    expect(listReads()).toBe(1); // no extra reload triggered
  });

  // @implements REQ-099 — a change journaled while the screen loads does not read the list twice.
  it("waits with a journal event's reload until the list just read is old enough", async () => {
    await renderTree();
    act(() => sse.callbacks.onJournalEvent?.({ kind: "element/changed", elements: ["MOD-002"] }));
    await act(async () => {
      vi.advanceTimersByTime(1_000);
    });
    expect(listReads()).toBe(1); // initial load only

    const later = Date.now() + LOAD_WINDOW_MS;
    const now = vi.spyOn(Date, "now").mockReturnValue(later);
    try {
      await act(async () => {
        vi.advanceTimersByTime(LOAD_WINDOW_MS);
      });
      await act(async () => {
        vi.advanceTimersByTime(1);
      });
      expect(listReads()).toBe(2); // the one deferred refresh
    } finally {
      now.mockRestore();
    }
  });

  it("still reloads for a direct write/delete call (no `source` tag)", async () => {
    await renderTree();
    await fireElementUpdated();
    expect(listReads()).toBe(2); // initial load + refresh
  });
});

describe("ElementTree — 'Unlinked' toggle (WID-061)", () => {
  function toggle(): HTMLButtonElement {
    return container.querySelector('[data-testid="tree-unlinked-toggle"]') as HTMLButtonElement;
  }
  function resetBtn(): HTMLButtonElement {
    return container.querySelector('[data-testid="tree-reset-filters"]') as HTMLButtonElement;
  }
  function elementIds(): string[] {
    return Array.from(container.querySelectorAll("[data-element-id]")).map((el) =>
      el.getAttribute("data-element-id"),
    ) as string[];
  }
  function aspectHeaders(): string[] {
    return Array.from(container.querySelectorAll("[data-aspect-header]")).map((el) =>
      el.getAttribute("data-aspect-header"),
    ) as string[];
  }
  /** Only the first aspect auto-expands on mount (unrelated pre-existing
   * behavior) — expand a group's rows explicitly so its elements render. */
  function expandAspect(aspect: string) {
    click(container.querySelector(`[data-aspect-header="${aspect}"]`) as HTMLElement);
  }

  beforeEach(() => {
    mockUnlinkedAware();
  });

  it("shows the found-count badge even before the toggle is switched on", async () => {
    await renderTree();
    expect(toggle().textContent).toContain(String(UNLINKED_IDS.length));
  });

  it("filters to only unlinked elements and hides aspect groups left empty", async () => {
    await renderTree();
    expandAspect("source");
    click(toggle());
    await act(async () => {}); // flush the state update

    expect(elementIds().sort()).toEqual([...UNLINKED_IDS].sort());
    // "modules" survives (MOD-002 is unlinked); every "source" element
    // (SRC-002) that isn't unlinked is gone too, but SRC-001 keeps the
    // group alive.
    expect(aspectHeaders().sort()).toEqual(["modules", "source"]);
  });

  it("combines with the text filter by logical AND", async () => {
    await renderTree();
    click(toggle());
    await act(async () => {});
    typeFilter("Orphan module");

    expect(elementIds()).toEqual(["MOD-002"]);
    expect(aspectHeaders()).toEqual(["modules"]);
  });

  it("resets by clicking the toggle again", async () => {
    await renderTree();
    expandAspect("source");
    click(toggle());
    await act(async () => {});
    expect(elementIds().sort()).toEqual([...UNLINKED_IDS].sort());

    click(toggle());
    expect(elementIds().sort()).toEqual(UNLINKED_ELEMENTS.map((e) => e.id).sort());
  });

  it("resets via the 'Reset filters' button, alongside the text filter", async () => {
    await renderTree();
    expandAspect("source");
    typeFilter("Orphan");
    click(toggle());
    await act(async () => {});

    click(resetBtn());

    expect(elementIds().sort()).toEqual(UNLINKED_ELEMENTS.map((e) => e.id).sort());
    expect(toggle().className).not.toContain("active");
  });

  it('shows "All elements have links" instead of an empty tree when nothing is unlinked', async () => {
    callToolJson.mockImplementation(async () => ({ elements: ELEMENTS, unlinked_count: 0 }));
    await renderTree();
    click(toggle());
    await act(async () => {});

    expect(container.textContent).toContain("All elements have links");
  });
});

// @implements WID-063 — the tree shows no suspect state at all (SRC-166).
describe("ElementTree — no suspect state (WID-063)", () => {
  it("tree renders no suspect badge or toggle", async () => {
    callToolJson.mockImplementation(async () => ({
      elements: [
        { id: "MOD-002", aspect: "modules", element_type: "module", title: "Suspect module", status: "draft", has_suspect_relationships: true },
      ],
      suspect_count: 1,
    }));
    await renderTree();
    expect(container.querySelector('[data-testid="tree-suspect-toggle"]')).toBeNull();
    expect(container.querySelector('[data-testid="tree-element-suspect-badge"]')).toBeNull();
    expect(container.querySelector('[data-testid="tree-suspect-empty"]')).toBeNull();
    expect(container.textContent).not.toMatch(/suspect links/i);
    expect(container.textContent).toContain("MOD-002");
  });
});

describe("ElementTree — external filterRequest (SCR-008 AC-3 / WID-060 heatmap click-through)", () => {
  /** Mounts with the given `focusAspect`/`filterRequest`, waiting out the
   * initial fetch on real timers first (mirrors `renderTree` above, which
   * can't be reused here since its prop type doesn't cover these two). */
  async function mount(
    focusAspect: string | null,
    filterRequest: { unlinkedOnly: boolean; onlyThisAspect: boolean } | null,
  ) {
    await act(async () => {
      root = createRoot(container);
      root.render(<ElementTree focusAspect={focusAspect} filterRequest={filterRequest} />);
    });
    // REQ-073: the light list asks one task after the mount, not in it.
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  }

  function elementIds(): string[] {
    return Array.from(container.querySelectorAll("[data-element-id]")).map((el) =>
      el.getAttribute("data-element-id"),
    ) as string[];
  }
  function aspectHeaders(): string[] {
    return Array.from(container.querySelectorAll("[data-aspect-header]")).map((el) =>
      el.getAttribute("data-aspect-header"),
    ) as string[];
  }
  function unlinkedToggle(): HTMLElement {
    return container.querySelector('[data-testid="tree-unlinked-toggle"]') as HTMLElement;
  }

  beforeEach(() => {
    mockUnlinkedAware();
  });

  it("applies both the aspect scope and the unlinked-only toggle on a heatmap cell click", async () => {
    // Mount plain first (as the tree already is, open, before the click)
    // then apply the click's focusAspect + filterRequest — matching how
    // `pages/index.tsx`'s `handleNavigateToUncovered` drives an already-
    // mounted tree, rather than racing the initial-load auto-expand.
    await mount(null, null);
    await act(async () => {});

    await act(async () => {
      root.render(
        <ElementTree
          focusAspect="source"
          filterRequest={{ unlinkedOnly: true, onlyThisAspect: true }}
        />,
      );
    });
    await act(async () => {}); // flush the state update

    // Scoped to "source" (onlyThisAspect) AND unlinked-only: only SRC-001
    // survives — SRC-002 is linked, and "modules" is a different aspect.
    expect(aspectHeaders()).toEqual(["source"]);
    expect(elementIds()).toEqual(["SRC-001"]);
    expect(unlinkedToggle().className).toContain("active");
  });

  it("re-applies on a new filterRequest object with the same values (clicking the same cell twice)", async () => {
    await mount("modules", null);
    await act(async () => {});
    expect(unlinkedToggle().className).not.toContain("active");

    await act(async () => {
      root.render(
        <ElementTree
          focusAspect="source"
          filterRequest={{ unlinkedOnly: true, onlyThisAspect: true }}
        />,
      );
    });
    await act(async () => {});

    expect(unlinkedToggle().className).toContain("active");
    expect(aspectHeaders()).toEqual(["source"]);
  });
});

/**
 * CON-020 — the sidebar was the reported site of an indefinite
 * "Loading agents…": a source that never answers used to leave the tree
 * spinning with no way out but a page reload.
 */
describe("ElementTree — finite loading state (CON-020)", () => {
  it("gives up on a source that never answers and retries in place", async () => {
    callToolJson.mockImplementation(() => new Promise<never>(() => {}));
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });

    await act(async () => {
      root = createRoot(container);
      root.render(<ElementTree />);
    });
    expect(container.querySelector(".loading-state")).toBeTruthy();

    act(() => {
      vi.advanceTimersByTime(LOADING_TIMEOUT_MS);
    });

    const timeout = container.querySelector('[data-testid="loading-timeout"]');
    expect(timeout).toBeTruthy();
    // The reason names the source that did not answer…
    expect(timeout!.textContent).toContain("list_all_elements");

    // …and the retry re-runs the read itself — no reload involved.
    const callsBefore = callToolJson.mock.calls.length;
    await act(async () => {
      (timeout!.querySelector("button") as HTMLElement).dispatchEvent(
        new MouseEvent("click", { bubbles: true }),
      );
    });
    expect(callToolJson.mock.calls.length).toBeGreaterThan(callsBefore);
  });
});
