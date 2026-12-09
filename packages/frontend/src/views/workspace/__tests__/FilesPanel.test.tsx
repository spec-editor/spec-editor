// @vitest-environment jsdom
/**
 * @implements WID-066
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FilesPanel } from "../FilesPanel";

vi.mock("@/mcp/McpClient", () => ({
  getMcpBaseUrl: () => "http://127.0.0.1:8088",
}));

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root | undefined;
let fetchMock: ReturnType<typeof vi.fn>;

function treeResponse(entries: unknown[]) {
  return { ok: true, json: async () => ({ entries }) };
}

function textResponse(text: string) {
  return { ok: true, text: async () => text };
}

async function mount() {
  await act(async () => {
    root = createRoot(container);
    root.render(<FilesPanel />);
  });
}

async function flush() {
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();
  });
}

beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
  fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  act(() => root?.unmount());
  container.remove();
  root = undefined;
  vi.unstubAllGlobals();
});

describe("FilesPanel (WID-066)", () => {
  it("carries the WID-066 marker on its root", async () => {
    fetchMock.mockReturnValue(new Promise(() => {}));
    await mount();
    const panel = container.querySelector('[data-testid="workspace-panel-files"]')!;
    expect(panel.getAttribute("data-spec-id")).toBe("WID-066");
  });

  it("fetches the logs/ and e2e/ trees from the MCP HTTP server", async () => {
    fetchMock.mockResolvedValue(treeResponse([]));
    await mount();
    await flush();

    const urls = fetchMock.mock.calls.map((call) => call[0] as string);
    expect(urls).toContain("http://127.0.0.1:8088/files/tree?root=logs");
    expect(urls).toContain("http://127.0.0.1:8088/files/tree?root=e2e");
  });

  it("shows a no-files state for an empty root", async () => {
    fetchMock.mockResolvedValue(treeResponse([]));
    await mount();
    await flush();

    expect(container.textContent).toContain("No files");
  });

  it("renders the tree and opens a text file's content in the viewer", async () => {
    fetchMock.mockImplementation((url: string) => {
      if (url.includes("/files/content")) {
        return Promise.resolve(textResponse("line one\nline two"));
      }
      if (url.includes("/files/tree?root=logs")) {
        return Promise.resolve(
          treeResponse([{ name: "run.log", path: "run.log", type: "file", size: 12 }]),
        );
      }
      return Promise.resolve(treeResponse([]));
    });
    await mount();
    await flush();

    const fileButton = container.querySelector('[data-testid="files-panel-file-logs-run.log"]') as HTMLButtonElement;
    expect(fileButton).not.toBeNull();

    await act(async () => {
      fileButton.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    await flush();

    expect(fetchMock).toHaveBeenCalledWith("http://127.0.0.1:8088/files/content?root=logs&path=run.log");
    const textPane = container.querySelector('[data-testid="files-panel-text"]')!;
    expect(textPane.textContent).toContain("line one");
    expect(container.querySelector('[data-testid="files-panel-video"]')).toBeNull();
  });

  it("renders a video element pointed at /files/stream for a video file, without fetching its content", async () => {
    fetchMock.mockImplementation((url: string) => {
      if (url.includes("root=e2e")) {
        return Promise.resolve(
          treeResponse([{ name: "run.webm", path: "run.webm", type: "file", size: 1000 }]),
        );
      }
      return Promise.resolve(treeResponse([]));
    });
    await mount();
    await flush();

    const fileButton = container.querySelector('[data-testid="files-panel-file-e2e-run.webm"]') as HTMLButtonElement;
    await act(async () => {
      fileButton.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    await flush();

    const video = container.querySelector('[data-testid="files-panel-video"]') as HTMLVideoElement;
    expect(video).not.toBeNull();
    expect(video.getAttribute("src")).toBe("http://127.0.0.1:8088/files/stream?root=e2e&path=run.webm");
    expect(fetchMock.mock.calls.some((call) => (call[0] as string).includes("/files/content"))).toBe(false);
  });

  it("lists a scenario demo under its scenario id and plays it with the poster", async () => {
    fetchMock.mockImplementation((url: string) => {
      if (url.includes("root=media")) {
        return Promise.resolve(
          treeResponse([
            {
              name: "DSC-001",
              path: "DSC-001",
              type: "dir",
              size: 0,
              children: [
                {
                  name: "run1",
                  path: "DSC-001/run1",
                  type: "dir",
                  size: 0,
                  children: [
                    { name: "demo.webm", path: "DSC-001/run1/demo.webm", type: "file", size: 1000 },
                    { name: "poster.png", path: "DSC-001/run1/poster.png", type: "file", size: 10 },
                  ],
                },
              ],
            },
          ]),
        );
      }
      return Promise.resolve(treeResponse([]));
    });
    await mount();
    await flush();

    expect(container.textContent).toContain("DSC-001/");
    const fileButton = container.querySelector(
      '[data-testid="files-panel-file-media-DSC-001/run1/demo.webm"]',
    ) as HTMLButtonElement;
    await act(async () => {
      fileButton.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    await flush();

    const video = container.querySelector('[data-testid="files-panel-video"]') as HTMLVideoElement;
    expect(video.getAttribute("src")).toContain("root=media&path=DSC-001%2Frun1%2Fdemo.webm");
    expect(video.getAttribute("poster")).toContain("path=DSC-001%2Frun1%2Fposter.png");
  });

  it("re-fetches both trees when refresh is clicked", async () => {
    fetchMock.mockResolvedValue(treeResponse([]));
    await mount();
    await flush();
    fetchMock.mockClear();

    const refresh = container.querySelector('[data-testid="files-panel-refresh"]') as HTMLButtonElement;
    await act(async () => {
      refresh.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    await flush();

    const urls = fetchMock.mock.calls.map((call) => call[0] as string);
    expect(urls).toContain("http://127.0.0.1:8088/files/tree?root=logs");
    expect(urls).toContain("http://127.0.0.1:8088/files/tree?root=e2e");
  });
});
