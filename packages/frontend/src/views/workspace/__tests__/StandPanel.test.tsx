// @vitest-environment jsdom
/**
 * @implements WID-065
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { invalidateElementList } from "@/mcp/elementList";
import { invalidateElementAttributes } from "@/mcp/elementAttributes";
import { StandPanel, ENVIRONMENT_TIMEOUT_MS } from "../StandPanel";

const { callToolJson, mcp } = vi.hoisted(() => {
  const callToolJson = vi.fn();
  return { callToolJson, mcp: { callToolJson } };
});

vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root | undefined;

async function mount() {
  await act(async () => {
    root = createRoot(container);
    root.render(<StandPanel />);
  });
}

async function flush() {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 15));
  });
}

function mockHosts(answer: { elements: ReturnType<typeof hostElement>[] }) {
  callToolJson.mockImplementation((tool: string) => Promise.resolve(tool === "element_attributes"
    ? { attributes: Object.fromEntries(answer.elements.map((el) => [el.id, el.attributes])) }
    : answer));
}

function hostElement(id: string, baseUrl: string | null, title = id) {
  return {
    id,
    aspect: "implementation",
    element_type: "host",
    title,
    status: "reviewed",
    parent: null,
    children: [],
    relationships: {},
    derived_from: [],
    tags: [],
    attributes: baseUrl === null ? { kind: "test" } : { kind: "test", base_url: baseUrl },
  };
}

beforeEach(() => {
  // Each test is its own page load: REQ-038's shared
  // `list_all_elements` result is cached until invalidated.
  invalidateElementList();
  invalidateElementAttributes();
  callToolJson.mockReset();
  window.history.replaceState(null, "", "/?view=workspace&tab=stand");
  container = document.createElement("div");
  document.body.appendChild(container);
});

afterEach(() => {
  act(() => root?.unmount());
  vi.useRealTimers();
  container.remove();
  root = undefined;
});

describe("StandPanel (WID-065)", () => {

  it("skips hosts without a usable address without changing the URL", async () => {
    mockHosts({ elements: [hostElement("HOST-empty", null), hostElement("HOST-live", "https://stand.example/")] });
    await mount();
    await flush();
    expect(container.querySelector("iframe")?.getAttribute("src")).toBe("https://stand.example/");
    expect(window.location.search).toBe("?view=workspace&tab=stand");
  });

  it("bounds a hung attributes read, ignores its late answer and retries with fresh data", async () => {
    vi.useFakeTimers();
    let finish!: (value: unknown) => void;
    callToolJson.mockImplementation((tool: string) => tool === "element_attributes"
      ? new Promise((resolve) => { finish = resolve; })
      : Promise.resolve({ elements: [hostElement("HOST-1", null)] }));
    await mount();
    await act(async () => { await vi.advanceTimersByTimeAsync(ENVIRONMENT_TIMEOUT_MS); });
    expect(container.textContent).toContain("did not answer within");
    expect(container.textContent).toContain("then retry");
    await act(async () => { finish({ attributes: { "HOST-1": { base_url: "https://late.example/" } } }); });
    expect(container.querySelector("iframe")).toBeNull();
    mockHosts({ elements: [hostElement("HOST-1", "https://fresh.example/")] });
    await act(async () => {
      (container.querySelector('[data-testid="stand-panel-retry"]') as HTMLButtonElement).click();
      await vi.advanceTimersByTimeAsync(10);
    });
    expect(container.querySelector("iframe")?.getAttribute("src")).toBe("https://fresh.example/");
  });

  it("carries the WID-065 marker on its root", async () => {
    callToolJson.mockReturnValue(new Promise(() => {}));
    await mount();
    const panel = container.querySelector('[data-testid="workspace-panel-stand"]')!;
    expect(panel.getAttribute("data-spec-id")).toBe("WID-065");
  });

  it("shows a placeholder naming the missing environment when there are none", async () => {
    mockHosts({ elements: [] });
    await mount();
    await flush();

    expect(container.querySelector('[data-testid="stand-panel-missing-env"]')).not.toBeNull();
    expect(container.textContent).toContain("host element");
    expect(container.querySelector('[data-testid="stand-panel-iframe"]')).toBeNull();
  });

  it("renders the iframe at the single environment's base_url with no picker", async () => {
    callToolJson.mockImplementation((tool: string) => tool === "element_attributes"
      ? Promise.resolve({ attributes: { "HOST-1": { base_url: "https://product.example/" } } })
      : Promise.resolve({ elements: [{ ...hostElement("HOST-1", null), attributes: undefined }] }));
    await mount();
    await flush();

    const iframe = container.querySelector('[data-testid="stand-panel-iframe"]') as HTMLIFrameElement;
    expect(iframe.getAttribute("src")).toBe("https://product.example/");
    expect(container.querySelector('[data-testid="stand-panel-env-select"]')).toBeNull();
  });

  it("shows a picker with more than one environment and persists the choice to ?host=", async () => {
    mockHosts({
      elements: [
        hostElement("HOST-1", "https://stand-1.example/"),
        hostElement("HOST-2", "https://stand-2.example/"),
      ],
    });
    await mount();
    await flush();

    const select = container.querySelector('[data-testid="stand-panel-env-select"] select') as HTMLSelectElement;
    expect(select).not.toBeNull();
    expect(window.location.search).not.toContain("host=");

    await act(async () => {
      select.value = "HOST-2";
      select.dispatchEvent(new Event("change", { bubbles: true }));
    });

    expect(window.location.search).toContain("host=HOST-2");
    const iframe = container.querySelector('[data-testid="stand-panel-iframe"]') as HTMLIFrameElement;
    expect(iframe.getAttribute("src")).toBe("https://stand-2.example/");
  });

  it("resolves the env already on the URL instead of defaulting to the first one", async () => {
    window.history.replaceState(null, "", "/?view=workspace&tab=stand&host=HOST-2");
    mockHosts({
      elements: [
        hostElement("HOST-1", "https://stand-1.example/"),
        hostElement("HOST-2", "https://stand-2.example/"),
      ],
    });
    await mount();
    await flush();

    const iframe = container.querySelector('[data-testid="stand-panel-iframe"]') as HTMLIFrameElement;
    expect(iframe.getAttribute("src")).toBe("https://stand-2.example/");
  });

  it("shows a placeholder naming the missing base_url attribute, with a retry button, instead of an empty iframe", async () => {
    mockHosts({ elements: [hostElement("HOST-1", null)] });
    await mount();
    await flush();

    expect(container.querySelector('[data-testid="stand-panel-iframe"]')).toBeNull();
    const placeholder = container.querySelector('[data-testid="stand-panel-missing-url"]')!;
    expect(placeholder.textContent).toContain("HOST-1");
    expect(placeholder.textContent).toContain("base_url");
    expect(container.querySelector('[data-testid="stand-panel-retry"]')).not.toBeNull();
  });

  // REQ-054: the panel never embeds the spec-editor itself.
  it("refuses an address pointing back at the app, naming the checked address and the attribute", async () => {
    const own = `${window.location.origin}/`;
    window.history.replaceState(null, "", "/?view=workspace&tab=stand&host=HOST-1");
    callToolJson.mockImplementation((tool: string) => tool === "element_attributes"
      ? Promise.resolve({ attributes: { "HOST-1": { base_url: own } } })
      : Promise.resolve({ elements: [{ ...hostElement("HOST-1", null), attributes: undefined }] }));
    await mount();
    await flush();

    expect(container.querySelector('[data-testid="stand-panel-iframe"]')).toBeNull();
    const placeholder = container.querySelector('[data-testid="stand-panel-self-reference"]')!;
    expect(placeholder.textContent).toContain(own);
    expect(placeholder.textContent).toContain("base_url");
    expect(placeholder.textContent).toContain("HOST-1");
    expect(container.querySelector('[data-testid="stand-panel-retry"]')).not.toBeNull();
  });

  it("drops the iframe when the loaded document turns out to be the spec-editor, at any frame depth", async () => {
    mockHosts({ elements: [hostElement("HOST-1", "https://stand.example/")] });
    await mount();
    await flush();

    const iframe = container.querySelector('[data-testid="stand-panel-iframe"]') as HTMLIFrameElement;
    const app = document.implementation.createHTMLDocument("Stand");
    app.body.innerHTML = '<div data-spec-id="SCR-020"></div>';
    const loaded = document.implementation.createHTMLDocument("Stand");
    const nested = loaded.createElement("iframe");
    Object.defineProperty(nested, "contentDocument", { value: app, configurable: true });
    loaded.body.appendChild(nested);
    Object.defineProperty(iframe, "contentDocument", { value: loaded, configurable: true });

    act(() => {
      iframe.dispatchEvent(new Event("load", { bubbles: true }));
    });

    expect(container.querySelector('[data-testid="stand-panel-iframe"]')).toBeNull();
    const placeholder = container.querySelector('[data-testid="stand-panel-self-reference"]')!;
    expect(placeholder.textContent).toContain("nesting level");
    expect(placeholder.textContent).toContain("base_url");
  });

  it("keeps embedding a stand whose loaded document is not the spec-editor", async () => {
    mockHosts({ elements: [hostElement("HOST-1", "https://stand.example/")] });
    await mount();
    await flush();

    const iframe = container.querySelector('[data-testid="stand-panel-iframe"]') as HTMLIFrameElement;
    const loaded = document.implementation.createHTMLDocument("Product stand");
    Object.defineProperty(iframe, "contentDocument", { value: loaded, configurable: true });

    act(() => {
      iframe.dispatchEvent(new Event("load", { bubbles: true }));
    });

    expect(container.querySelector('[data-testid="stand-panel-iframe"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="stand-panel-self-reference"]')).toBeNull();
  });

  it("swaps to the unavailable placeholder when the iframe fails to load, and retry brings it back", async () => {
    mockHosts({ elements: [hostElement("HOST-1", "https://stand.example/")] });
    await mount();
    await flush();

    const iframe = container.querySelector('[data-testid="stand-panel-iframe"]')!;
    act(() => {
      iframe.dispatchEvent(new Event("error"));
    });

    expect(container.querySelector('[data-testid="stand-panel-iframe"]')).toBeNull();
    const placeholder = container.querySelector('[data-testid="stand-panel-missing-url"]')!;
    expect(placeholder.textContent).toContain("unreachable");

    const retry = container.querySelector('[data-testid="stand-panel-retry"]') as HTMLButtonElement;
    act(() => {
      retry.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });

    expect(container.querySelector('[data-testid="stand-panel-iframe"]')).not.toBeNull();
  });
});
