// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { BreakpointPayload, SpecEditorSdkConfig } from "@spec-editor/sdk-web";

const destroyMock = vi.fn();
let capturedConfig: SpecEditorSdkConfig | null = null;

vi.mock("@spec-editor/sdk-web", () => ({
  init: vi.fn((config: SpecEditorSdkConfig) => {
    capturedConfig = config;
    return {
      start: vi.fn(),
      stop: vi.fn(),
      capture: vi.fn(),
      status: vi.fn(),
      destroy: destroyMock,
      sessionId: "sess-1",
    };
  }),
}));

const callToolJson = vi.fn();
vi.mock("@/mcp/McpContext", () => ({
  useMcp: () => ({ callToolJson }),
}));

const fetchElementList = vi.fn();
const invalidateElementList = vi.fn();
vi.mock("@/mcp/elementList", () => ({
  fetchElementList: (...args: unknown[]) => fetchElementList(...args),
  invalidateElementList: () => invalidateElementList(),
}));

import { OssFeedbackWidget } from "../OssFeedbackWidget";
import { formatWhen } from "@/views/board/DeliveryColumns";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  capturedConfig = null;
  destroyMock.mockClear();
  callToolJson.mockReset();
  fetchElementList.mockReset();
  invalidateElementList.mockClear();
  delete (window as unknown as Record<string, unknown>).__specEditorProductSdk;
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

describe("OssFeedbackWidget", () => {
  it("initializes @spec-editor/sdk-web in local panel-then-pick mode with existing sources, app state, rich context, and destroys on unmount", async () => {
    window.history.replaceState({}, "", "/?view=inbox&filter=SRC-5025&element=SRC-5025");
    fetchElementList.mockResolvedValueOnce({
      elements: [
        { id: "SRC-101", aspect: "sources", title: "Legacy untagged non-widget source", status: "draft", tags: [] },
        { id: "SRC-2078", aspect: "sources", title: "Spec about feedback widget", status: "draft", tags: ["feedback-widget"] },
        { id: "SRC-102", aspect: "sources", title: "Newest tagged bug", status: "verified", tags: ["widget-feedback"] },
        { id: "SRC-103", aspect: "sources", title: "Hidden deprecated", status: "deprecated", tags: ["widget-feedback"] },
        { id: "MOD-001", aspect: "modules", title: "Not a source", status: "draft", tags: ["widget-feedback"] },
        { id: "SRC-104", aspect: "sources", title: "Tagged feedback item", status: "reviewed", tags: ["widget-feedback"] },
        { id: "SRC-107", aspect: "sources", title: "Tested feedback item", status: "tested", tags: ["widget-feedback"] },
        { id: "SRC-108", aspect: "sources", title: "Confirmed feedback item", status: "confirmed", tags: ["widget-feedback"] },
        { id: "SRC-109", aspect: "sources", title: "Blocked feedback item", status: "blocked", tags: ["widget-feedback"] },
      ],
    });
    callToolJson
      .mockResolvedValueOnce({
        elements: [
          { id: "SRC-100", aspect: "sources", title: "Legacy widget bug", status: "draft", parent: null },
          { id: "SRC-106", aspect: "sources", title: "Decomposed child duplicate", status: "draft", parent: "SRC-100" },
          { id: "SRC-102", aspect: "sources", title: "Duplicate newest tagged bug", status: "verified", parent: null },
          { id: "SRC-105", aspect: "sources", title: "Deprecated legacy bug", status: "deprecated", parent: null },
          { id: "REQ-001", aspect: "requirements", title: "Non-source with marker", status: "draft", parent: null },
        ],
      })
      .mockResolvedValueOnce({ project_key: "demo", project_path: "/proj" })
      .mockResolvedValueOnce({ id: "SRC-777" })
      .mockResolvedValueOnce({ status: "ok" });

    await act(async () => {
      root.render(<OssFeedbackWidget />);
    });

    expect(capturedConfig).not.toBeNull();
    expect(capturedConfig?.captureMode).toBe("local");
    expect(capturedConfig?.buttonAction).toBe("panel");
    expect(capturedConfig?.addOwnAction).toBe("pick");
    expect(capturedConfig?.requestListEnabled).toBe(true);
    expect(capturedConfig?.button).toBe(true);
    expect(typeof capturedConfig?.state).toBe("function");
    expect(typeof capturedConfig?.onListLocalRequests).toBe("function");

    const listed = await capturedConfig!.onListLocalRequests!();
    expect(callToolJson).toHaveBeenNthCalledWith(1, "search_elements", {
      query: "## UI Context",
    });
    expect(listed).toEqual([
      { id: "SRC-109", title: "Blocked feedback item", state: "in work", likes: 0, app: "spec-editor" },
      { id: "SRC-108", title: "Confirmed feedback item", state: "done", likes: 0, app: "spec-editor" },
      { id: "SRC-107", title: "Tested feedback item", state: "done", likes: 0, app: "spec-editor" },
      { id: "SRC-104", title: "Tagged feedback item", state: "in work", likes: 0, app: "spec-editor" },
      { id: "SRC-102", title: "Newest tagged bug", state: "done", likes: 0, app: "spec-editor" },
      { id: "SRC-100", title: "Legacy widget bug", state: "asked", likes: 0, app: "spec-editor" },
    ]);

    const state = await capturedConfig!.state!();
    expect(state?.entities).toEqual(
      expect.arrayContaining([
        { type: "element", id: "SRC-5025" },
        { type: "view", id: "inbox" },
      ]),
    );
    expect(state?.filters).toEqual(
      expect.objectContaining({
        view: "inbox",
        filter: "SRC-5025",
        element: "SRC-5025",
      }),
    );

    const payload: BreakpointPayload = {
      schema: "spec-editor/breakpoint-capture/v1",
      app: "spec-editor",
      version: "2.2.0",
      commit: "abc123",
      session_id: "sess-1",
      captured_at: "2026-12-22T07:00:00Z",
      screen: { route: "/?view=inbox&element=SRC-5025", title: "Spec Editor", spec_id: "SCR-001" },
      element: {
        spec_id: "WID-158",
        path: "div.duty-summary-panel",
        role: "region",
        text: "Duty summary",
        bounds: { x: 10, y: 20, w: 300, h: 40 },
      },
      state,
      note: "Compact the duty summary header",
    };

    const res = await capturedConfig!.onLocalCapture!(payload);
    expect(res).toEqual({
      id: "SRC-777",
      deep_links: { web: "?element=SRC-777" },
    });
    expect(callToolJson).toHaveBeenNthCalledWith(4, "write_element", expect.objectContaining({
      project_key: "demo",
      project_path: "/proj",
      intent: "create",
      id: "SRC-777",
      aspect: "sources",
      element_type: "source",
      title: "Compact the duty summary header",
      status: "draft",
      tags: ["widget-feedback"],
      derived_from: ["WID-158"],
      attributes: {
        ui_place: "/?view=inbox&element=SRC-5025 → WID-158",
        elements: ["WID-158", "SCR-001"],
      },
    }));
    expect(invalidateElementList).toHaveBeenCalledTimes(1);
    const writtenContent = String(callToolJson.mock.calls[3][1].content);
    expect(writtenContent).toContain("## UI Context");
    expect(writtenContent).toContain("Screen Spec ID: `SCR-001`");
    expect(writtenContent).toContain("Element Spec ID: `WID-158`");
    expect(writtenContent).toContain("Element role: `region`");
    expect(writtenContent).toContain("Element text: Duty summary");
    expect(writtenContent).toContain("Bounds: x=10, y=20, w=300, h=40");
    expect(writtenContent).toContain("Active entities: `element:SRC-5025`, `view:inbox`");
    expect(writtenContent).toContain('"filter":"SRC-5025"');
    expect(writtenContent).toContain("Session ID: `sess-1`");
    expect(writtenContent).toContain(`Captured at: ${formatWhen("2026-12-22T07:00:00Z")}`);
    expect(writtenContent).not.toContain("2026-12-22T07:00:00Z");

    act(() => root.unmount());
    expect(destroyMock).toHaveBeenCalledTimes(1);
    // Prevent afterEach from unmounting a second time.
    root = createRoot(container);
  });

  it("defers when a plugin breakpoint SDK is already mounted", async () => {
    (window as unknown as Record<string, unknown>).__specEditorProductSdk = { sessionId: "plugin" };
    await act(async () => {
      root.render(<OssFeedbackWidget />);
    });
    expect(capturedConfig).toBeNull();
  });
});
