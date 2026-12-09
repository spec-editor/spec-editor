// @vitest-environment jsdom
/**
 * @implements WID-068
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import qrcode from "qrcode-generator";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { RemoteControlPanel } from "../RemoteControlPanel";

/** Independently recomputes the module grid for `text` (same encoding the
 * component uses) so a test can check the *rendered* QR against the exact
 * string under test, instead of trusting the component's own `qrGrid`. */
function expectedQrGrid(text: string): boolean[][] {
  const qr = qrcode(0, "M");
  qr.addData(text);
  qr.make();
  const count = qr.getModuleCount();
  return Array.from({ length: count }, (_, row) =>
    Array.from({ length: count }, (_, col) => qr.isDark(row, col)),
  );
}

/** Reconstructs the boolean grid actually rendered in the DOM from the
 * `<rect>` elements the panel draws — the white background rect (no
 * `fill="var(--qr-fg)"`) is excluded, everything else is a dark module at (x, y). */
function renderedQrGrid(svg: SVGSVGElement): boolean[][] {
  const size = Number(svg.getAttribute("viewBox")!.split(" ")[2]);
  const grid = Array.from({ length: size }, () => Array(size).fill(false));
  svg.querySelectorAll("rect").forEach((rect) => {
    if (rect.getAttribute("fill") !== "var(--qr-fg)") return;
    const x = Number(rect.getAttribute("x"));
    const y = Number(rect.getAttribute("y"));
    grid[y][x] = true;
  });
  return grid;
}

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
    root.render(<RemoteControlPanel />);
  });
}

async function flush() {
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
  });
}

beforeEach(() => {
  callToolJson.mockReset();
  container = document.createElement("div");
  document.body.appendChild(container);
});

afterEach(() => {
  act(() => root?.unmount());
  container.remove();
  root = undefined;
});

describe("RemoteControlPanel (WID-068)", () => {
  it("carries the WID-068 marker on its root", async () => {
    callToolJson.mockReturnValue(new Promise(() => {}));
    await mount();
    const panel = container.querySelector('[data-testid="remote-control-panel"]')!;
    expect(panel.getAttribute("data-spec-id")).toBe("WID-068");
  });

  it("asks spec_editor_system for the session URL", async () => {
    callToolJson.mockResolvedValue({ status: "ok", url: null });
    await mount();
    await flush();
    expect(callToolJson).toHaveBeenCalledWith("spec_editor_system", {
      command: "remote_control_session_url",
    });
  });

  it("shows the empty state and no link/QR when there is no active session", async () => {
    callToolJson.mockResolvedValue({ status: "ok", url: null });
    await mount();
    await flush();

    expect(container.querySelector('[data-testid="remote-control-empty"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="remote-control-link"]')).toBeNull();
    expect(container.querySelector('[data-testid="remote-control-qr"]')).toBeNull();
  });

  it("renders a link and QR sharing the same session URL, opened externally", async () => {
    const url = "https://claude.ai/code/session/abc123";
    callToolJson.mockResolvedValue({ status: "ok", url });
    await mount();
    await flush();

    const link = container.querySelector('[data-testid="remote-control-link"]') as HTMLAnchorElement;
    expect(link.getAttribute("href")).toBe(url);
    expect(link.getAttribute("target")).toBe("_blank");
    expect(link.getAttribute("rel")).toBe("noopener");

    const qr = container.querySelector('[data-testid="remote-control-qr"]')!;
    expect(qr.getAttribute("aria-label")).toContain(url);
    expect(qr.querySelectorAll("rect").length).toBeGreaterThan(1);

    expect(container.querySelector("iframe")).toBeNull();
  });

  it("QR grid encodes exactly the href URL", async () => {
    const url = "https://claude.ai/code/session/abc123";
    callToolJson.mockResolvedValue({ status: "ok", url });
    await mount();
    await flush();

    const link = container.querySelector('[data-testid="remote-control-link"]') as HTMLAnchorElement;
    const href = link.getAttribute("href")!;
    expect(href).toBe(url);

    const svg = container.querySelector('[data-testid="remote-control-qr"]') as unknown as SVGSVGElement;
    expect(renderedQrGrid(svg)).toEqual(expectedQrGrid(href));
  });
});
