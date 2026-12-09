import { afterEach, describe, expect, it, vi } from "vitest";
import { McpClient, getMcpUrl, getMcpBaseUrl, getSseUrl } from "../McpClient";

describe("McpClient failure messages", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.useRealTimers();
  });

  it("identifies the caller screen and shares its connection across clients (COM-1047)", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ result: { content: [{ type: "text", text: "{}" }] } })));
    vi.stubGlobal("fetch", fetchMock);
    vi.stubGlobal("window", { location: { pathname: "/", search: "?time=run&media=text" } });
    try {
      await new McpClient("/api/mcp").callToolJson("read_element", {});
      await new McpClient("/api/mcp").callToolJson("read_element", {});
      const headers = fetchMock.mock.calls.map((call) => (call as unknown as [unknown, RequestInit])[1].headers as Record<string, string>);
      expect(headers[0]["X-Client-Kind"]).toBe("web_ui");
      expect(headers[0]["X-Client-Screen"]).toBe("/?time=run&media=text");
      expect(headers[0]["X-Connection-Id"]).toBeTruthy();
      expect(headers[1]["X-Connection-Id"]).toBe(headers[0]["X-Connection-Id"]);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("bounds an unanswered response even when a bridge ignores AbortSignal", async () => {
    vi.useFakeTimers();
    const fetchMock = vi.fn((_url: RequestInfo | URL, _options?: RequestInit) => new Promise<Response>(() => {}));
    vi.stubGlobal("fetch", fetchMock);
    const client = new McpClient("/api/mcp");
    const pending = client.callToolJson("slow-action", {}, { timeoutMs: 10_000 });
    const assertion = expect(pending).rejects.toThrow("wait limit exceeded");
    await vi.advanceTimersByTimeAsync(10_000);
    await assertion;
    expect(fetchMock.mock.calls[0][1]!.signal!.aborted).toBe(true);
    expect(vi.getTimerCount()).toBe(0);
    vi.unstubAllGlobals();
  });

  it("bounds response decoding and supports cancellation without affecting another call", async () => {
    vi.useFakeTimers();
    const signals: AbortSignal[] = [];
    vi.stubGlobal("fetch", vi.fn((_url, options) => {
      signals.push(options.signal);
      return Promise.resolve({ ok: true, json: () => new Promise(() => {}) });
    }));
    const client = new McpClient("/api/mcp");
    const controller = new AbortController();
    const first = client.callToolJson("read_element", {}, { signal: controller.signal, timeoutMs: 10_000 });
    const second = client.callToolJson("read_element", {}, { timeoutMs: 10_000 });
    const cancelled = expect(first).rejects.toThrow("Stopped waiting");
    controller.abort(new Error("Stopped waiting"));
    await cancelled;
    expect(signals[0].aborted).toBe(true);
    expect(signals[1].aborted).toBe(false);
    const timedOut = expect(second).rejects.toThrow("wait limit exceeded");
    await vi.advanceTimersByTimeAsync(10_000);
    await timedOut;
    expect(vi.getTimerCount()).toBe(0);
    vi.unstubAllGlobals();
  });

  it("keeps a connection free for a priority read behind four ordinary calls (COM-515)", async () => {
    const answers = new Map<string, () => void>();
    const tools: string[] = [];
    vi.stubGlobal("fetch", vi.fn((_url, options) => {
      const tool = JSON.parse(options.body).params.name;
      tools.push(tool);
      return new Promise((resolve) => answers.set(tool, () => resolve({
        ok: true, json: async () => ({ result: { content: [{ type: "text", text: "{}" }] } }),
      })));
    }));
    const client = new McpClient("/api/mcp");
    const ordinary = ["inbox", "list_trace", "pipeline_status", "code_bindings", "get_methodology"]
      .map((tool) => client.callToolJson(tool, {}, { coalesce: false }));
    const card = client.callToolJson("load_card", { element_id: "MOD-1" }, { priority: "high" });
    await vi.waitFor(() => expect(tools).toHaveLength(5));
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect([...tools].sort()).toEqual(["code_bindings", "inbox", "list_trace", "load_card", "pipeline_status"]);
    answers.get("inbox")!();
    await expect(ordinary[0]).resolves.toEqual({});
    await vi.waitFor(() => expect(tools).toContain("get_methodology"));
    answers.forEach((answer) => answer());
    await Promise.all([...ordinary, card]);
    vi.unstubAllGlobals();
  });

  it("shares the connection gate between clients of one server (COM-515)", async () => {
    const answers: Array<() => void> = [];
    const tools: string[] = [];
    vi.stubGlobal("fetch", vi.fn((_url, options) => {
      tools.push(JSON.parse(options.body).params.name);
      return new Promise((resolve) => answers.push(() => resolve({
        ok: true, json: async () => ({ result: { content: [{ type: "text", text: "{}" }] } }),
      })));
    }));
    const shell = new McpClient("/api/mcp");
    const atlas = new McpClient("/api/mcp");
    const ordinary = [
      ...["inbox", "list_trace", "pipeline_status"].map((tool) => shell.callToolJson(tool, {}, { coalesce: false })),
      ...["code_bindings", "get_methodology"].map((tool) => atlas.callToolJson(tool, {}, { coalesce: false })),
    ];
    await vi.waitFor(() => expect(tools).toHaveLength(4));
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(tools).toHaveLength(4);
    answers.splice(0).forEach((answer) => answer());
    await vi.waitFor(() => expect(tools).toHaveLength(5));
    answers.forEach((answer) => answer());
    await Promise.all(ordinary);
    vi.unstubAllGlobals();
  });

  it("holds ordinary calls started in the same tick as a priority read (COM-515)", async () => {
    const answers = new Map<string, () => void>();
    const tools: string[] = [];
    vi.stubGlobal("fetch", vi.fn((_url, options) => {
      const tool = JSON.parse(options.body).params.name;
      tools.push(tool);
      return new Promise((resolve) => answers.set(tool, () => resolve({
        ok: true, json: async () => ({ result: { content: [{ type: "text", text: "{}" }] } }),
      })));
    }));
    const client = new McpClient("/api/mcp");
    const inbox = client.callToolJson("inbox", {}, { coalesce: false });
    const card = client.callToolJson("load_card", { element_id: "MOD-1" }, { priority: "high" });
    await vi.waitFor(() => expect(tools).toContain("load_card"));
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(tools).toEqual(["load_card"]);
    answers.get("load_card")!();
    await card;
    await vi.waitFor(() => expect(tools).toEqual(["load_card", "inbox"]));
    answers.get("inbox")!();
    await inbox;
    vi.unstubAllGlobals();
  });

  it("mcp unavailable shows url and status when the call is answered 501", async () => {
    (global as any).fetch = vi.fn().mockResolvedValue({
      ok: false,
      status: 501,
      statusText: "Not Implemented",
    });
    const client = new McpClient("http://127.0.0.1:8088/mcp");
    await expect(client.callTool("list_aspect", {})).rejects.toThrow(
      "MCP http://127.0.0.1:8088/mcp: HTTP 501 Not Implemented",
    );
  });

  it("names the URL and the reason on a network error", async () => {
    (global as any).fetch = vi.fn().mockRejectedValue(new TypeError("Failed to fetch"));
    const client = new McpClient("/api/mcp");
    await expect(client.callTool("list_aspect", {})).rejects.toThrow(
      "MCP /api/mcp: network error: Failed to fetch",
    );
  });

  it("getMcpUrl uses /api/mcp behind nginx", () => {
    vi.stubGlobal("window", { location: { protocol: "http:", port: "80" } });
    try {
      expect(getMcpUrl()).toBe("/api/mcp");
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("getMcpUrl honours the injected port on a file-served export", () => {
    vi.stubGlobal("window", {
      location: { protocol: "file:", port: "8123" },
      __SPEC_EDITOR_MCP_PORT__: 5999,
    });
    try {
      expect(getMcpUrl()).toBe("http://127.0.0.1:5999/mcp");
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("embedded editors discover plugins and stream events from their injected server", () => {
    vi.stubGlobal("window", {
      location: { protocol: "vscode-webview:", port: "" },
      acquireVsCodeApi: () => ({}),
      __SPEC_EDITOR_MCP_PORT__: 5999,
    });
    try {
      expect(getMcpUrl()).toBe("vscode://mcp");
      expect(getMcpBaseUrl()).toBe("http://127.0.0.1:5999");
      expect(getSseUrl()).toBe("http://127.0.0.1:5999/events");
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("send_project_key: every call and the event stream carry the injected project key (COM-2057)", async () => {
    const fetchMock = vi.fn<typeof fetch>(async () => new Response(JSON.stringify({ result: { content: [{ type: "text", text: "{}" }] } }), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    vi.stubGlobal("window", {
      location: { protocol: "http:", port: "4998" },
      __SPEC_EDITOR_MCP_PORT__: 4999,
      __SPEC_EDITOR_PROJECT_KEY__: "se-second",
    });
    try {
      await new McpClient("http://127.0.0.1:4999/mcp").callToolJson("read_element", {}, { timeoutMs: 5_000 });
      const init = fetchMock.mock.calls[0][1] as RequestInit;
      expect((init.headers as Record<string, string>)["X-Project-Key"]).toBe("se-second");
      expect(getSseUrl()).toBe("http://127.0.0.1:4999/events?project=se-second");
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("getMcpUrl has no 8088 fallback off nginx without an injected port", () => {
    vi.stubGlobal("window", { location: { protocol: "http:", port: "8123" } });
    try {
      const url = getMcpUrl();
      expect(url).not.toContain("8088");
      expect(url).not.toBe("/api/mcp");
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
