/**
 * MCP JSON-RPC client over HTTP.
 *
 * Communicates with the spec-editor MCP server (Python backend).
 * Used by the frontend to call MCP tools directly — replaces REST API.
 *
 * Usage:
 *   const mcp = new McpClient("http://127.0.0.1:5123/mcp");
 *   const result = await mcp.callTool("read_element", { element_id: "MOD-001" });
 */

import { applyPollAnswer, isPolledTool, isUnknownCursorRefusal, type PollAnswer } from "./pollDelta";

export interface McpResponse {
  content: Array<{ type: string; text: string }>;
  isError?: boolean;
}

export interface ToolDef {
  name: string;
  description: string;
  inputSchema: Record<string, unknown>;
}

export interface RequestOptions {
  signal?: AbortSignal;
  timeoutMs?: number;
  /** Shared sources own their request generations and can bypass transport coalescing. */
  coalesce?: boolean;
  /** `high`: the read the open view waits on; never queued behind ordinary calls. */
  priority?: "high";
}

/**
 * A browser keeps six HTTP/1.x connections per host and the shared SSE
 * stream holds one for good. Ordinary calls use at most four of the other
 * five, so a priority read (the opened card's `load_card`) always finds a
 * free connection instead of waiting behind slow widget reads.
 *
 * @implements COM-515
 */
const ORDINARY_SLOTS = 4;

/** Longest an ordinary call yields to an in-flight priority read (REQ-048 budget minus transport). */
const PRIORITY_HOLD_MS = 150;

interface ConnectionGate {
  ordinary: number;
  queued: Array<() => void>;
  priorityActive: number;
  priorityIdle: Array<() => void>;
}

/**
 * The browser's connection pool is per host, not per client: the shell's
 * context client, the Atlas host and plugin clients share one gate per
 * server URL, or their ordinary reads together fill all six connections.
 *
 * @implements COM-515
 */
const gates = new Map<string, ConnectionGate>();

function gateFor(serverUrl: string): ConnectionGate {
  let gate = gates.get(serverUrl);
  if (!gate) {
    gate = { ordinary: 0, queued: [], priorityActive: 0, priorityIdle: [] };
    gates.set(serverUrl, gate);
  }
  return gate;
}

/** Read-only tools whose identical concurrent calls share one request. */
const COALESCED_TOOL = /^(read_|list_|get_|search_|find_|element_|duty_|gate_status|inbox|tree$|economy_|registry_|projection_)/;

let callerConnection: string | undefined;

/** Attribute every browser/editor request to its page connection and screen. @implements COM-1047 */
function callerHeaders(serverUrl: string): Record<string, string> {
  if (typeof window === "undefined") return {};
  callerConnection ??= `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
  return {
    "X-Client-Kind": serverUrl.startsWith("vscode:") ? "vscode" : "web_ui",
    "X-Client-Screen": `${window.location.pathname ?? "/"}${window.location.search ?? ""}`,
    "X-Connection-Id": callerConnection,
  };
}

/**
 * @implements REQ-073
 * Concurrent identical read calls (same tool + args) are coalesced into one
 * MCP request, so several components needing the same data cost one call.
 */
export class McpClient {
  private inflight = new Map<string, Promise<unknown>>();
  private serverUrl: string;
  private requestId = 0;
  private projectPath: string;
  private gate: ConnectionGate;
  /** @implements REQ-393 — cursors belong to this client, project and read arguments. */
  private pollAnswers = new Map<string, PollAnswer>();
  private tools?: Promise<ToolDef[]>;

  constructor(serverUrl: string, projectPath?: string) {
    this.serverUrl = serverUrl;
    this.projectPath = projectPath || "";
    this.gate = gateFor(serverUrl);
  }

  /** Set the project path for multi-project MCP calls. */
  setProjectPath(path: string): void {
    this.projectPath = path;
  }

  /** Scope persisted explicit-action identities to their server and project. */
  get requestScope(): string {
    return `${this.serverUrl}:${this.projectPath}`;
  }

  /**
   * Connect to the server. The HTTP transport is stateless, so the shared
   * `tools/list` read is the handshake: a screen's connection check and its
   * control guards cost one protocol request, not an `initialize` as well.
   *
   * @implements REQ-099
   */
  async initialize(): Promise<void> {
    await this.listTools();
  }

  /**
   * List all available tools. The server's tool set is fixed for a session,
   * so every control guard on a screen shares one `tools/list` request; a
   * failed read is dropped so the next caller retries.
   *
   * @implements REQ-099
   */
  listTools(): Promise<ToolDef[]> {
    if (!this.tools) {
      const pending = this.sendRequest<{ tools: ToolDef[] }>("tools/list", {}).then((r) => r.tools);
      pending.catch(() => {
        if (this.tools === pending) this.tools = undefined;
      });
      this.tools = pending;
    }
    return this.tools;
  }

  /** Call an MCP tool by name with arguments.
   *  Automatically injects project_path for stateful tools. */
  async callTool(
    toolName: string,
    args: Record<string, unknown>,
    options?: RequestOptions,
  ): Promise<unknown> {
    // Multi-project: auto-inject project_path for stateful tools
    const STATELESS = new Set(["list_projects", "get_project_info", "analyze_image", "list_diagram_types"]);
    if (this.projectPath && !STATELESS.has(toolName) && !args.project_path) {
      args = { project_path: this.projectPath, ...args };
    }
    const send = () =>
      this.sendRequest("tools/call", { name: toolName, arguments: args }, true, options);
    if (
      options?.signal || options?.timeoutMs !== undefined ||
      options?.coalesce === false || !COALESCED_TOOL.test(toolName)
    ) return send();
    const key = `${toolName}:${JSON.stringify(args)}`;
    let pending = this.inflight.get(key);
    if (!pending) {
      pending = send().finally(() => this.inflight.delete(key));
      this.inflight.set(key, pending);
    }
    return pending;
  }

  /**
   * Call a tool and parse the result as JSON.
   * MCP wraps tool results in content[0].text as JSON string.
   * @implements REQ-393 — repeat reads send the last cursor and merge only changes.
   * @implements REQ-504 — a refused cursor is dropped and the read repeated once without it.
   * @implements REQ-504.recover_unknown_cursor
   */
  async callToolJson<T = unknown>(
    toolName: string,
    args: Record<string, unknown>,
    options?: RequestOptions,
  ): Promise<T> {
    const polling = args.poll !== false && isPolledTool(toolName, args);
    const key = `${this.requestScope}:${toolName}:${JSON.stringify(args, Object.keys(args).sort())}`;
    let previous = polling ? this.pollAnswers.get(key) : undefined;
    const read = async () => {
      const request = polling ? { ...args, poll: true, ...(previous ? { poll_cursor: previous.cursor } : {}) } : args;
      return (await this.callTool(toolName, request, options)) as McpResponse;
    };
    let raw = await read();
    if (previous && isUnknownCursorRefusal(raw.content[0]?.text)) {
      // A newer cursor installed by a concurrent reader stays.
      if (this.pollAnswers.get(key) === previous) this.pollAnswers.delete(key);
      previous = undefined;
      raw = await read();
    }
    if (raw.isError) {
      throw new Error(raw.content[0]?.text ?? "MCP error");
    }
    const answer = JSON.parse(raw.content[0].text);
    if (polling && answer && typeof answer === "object" && !answer.error) {
      const next = applyPollAnswer(answer, previous);
      if (next) {
        // Concurrent readers merge against their own received base. A late
        // response cannot overwrite a newer cursor already installed by a peer.
        if (this.pollAnswers.get(key) === previous) this.pollAnswers.set(key, next);
        return next.data as T;
      }
    }
    return answer as T;
  }

  // ── VSCode WebView transport ───────────────────────────────────────

  private _vscodeApi: any = null;

  private getVscodeApi(): any {
    if (!this._vscodeApi && typeof window !== "undefined") {
      const win = window as any;
      if (typeof win.acquireVsCodeApi === "function") {
        this._vscodeApi = win.acquireVsCodeApi();
      }
    }
    return this._vscodeApi;
  }

  private sendViaVscode<T = unknown>(
    body: Record<string, unknown>,
  ): Promise<T> {
    const vscodeMcp = (window as any).__vscode_mcp;
    if (!vscodeMcp) {
      return Promise.reject(new Error("VSCode MCP bridge not available"));
    }
    return vscodeMcp(body.method, body.params);
  }

  // ── Internal ─────────────────────────────────────────────────────────

  private async sendRequest<T = unknown>(
    method: string,
    params: Record<string, unknown>,
    isToolCall = false,
    options?: RequestOptions,
  ): Promise<T> {
    const controller = new AbortController();
    const abort = () => controller.abort(options?.signal?.reason ?? new Error("Request cancelled"));
    let timer: ReturnType<typeof setTimeout> | undefined;
    let rejectAbort!: (reason: unknown) => void;
    const aborted = new Promise<never>((_, reject) => { rejectAbort = reject; });
    const onAbort = () => rejectAbort(controller.signal.reason);
    controller.signal.addEventListener("abort", onAbort, { once: true });
    options?.signal?.addEventListener("abort", abort, { once: true });
    if (options?.signal?.aborted) abort();
    if (options?.timeoutMs !== undefined) {
      timer = setTimeout(() => controller.abort(new Error("MCP request wait limit exceeded")), options.timeoutMs);
    }
    try {
      // Race the entire response, including JSON decoding. Some embedded
      // bridges cannot abort fetch; the caller's wait still has a deadline.
      return await Promise.race([
        aborted,
        controller.signal.aborted ? aborted : this.fetchRequest<T>(method, params, controller.signal, options?.priority === "high"),
      ]);
    } finally {
      clearTimeout(timer);
      options?.signal?.removeEventListener("abort", abort);
      controller.signal.removeEventListener("abort", onAbort);
    }
  }

  /**
   * Ordinary calls wait (at most PRIORITY_HOLD_MS) for an in-flight priority
   * read, so the server answers it alone; a hung card never blocks the rest.
   */
  private async awaitPriorityIdle(signal: AbortSignal): Promise<void> {
    const gate = this.gate;
    if (gate.priorityActive === 0) return;
    await new Promise<void>((resolve, reject) => {
      const done = () => {
        clearTimeout(timer);
        signal.removeEventListener("abort", cancel);
        gate.priorityIdle.splice(gate.priorityIdle.indexOf(done), 1);
        resolve();
      };
      const cancel = () => {
        clearTimeout(timer);
        gate.priorityIdle.splice(gate.priorityIdle.indexOf(done), 1);
        reject(signal.reason);
      };
      const timer = setTimeout(done, PRIORITY_HOLD_MS);
      gate.priorityIdle.push(done);
      signal.addEventListener("abort", cancel, { once: true });
    });
  }

  /** Wait for one of the ordinary connections; a freed one is handed over in order. */
  private async takeSlot(signal: AbortSignal): Promise<void> {
    // Widget reads and the card's `load_card` start in one effects flush;
    // look for the priority read only after that flush, not before it.
    await Promise.resolve();
    await this.awaitPriorityIdle(signal);
    const gate = this.gate;
    if (gate.ordinary < ORDINARY_SLOTS) {
      gate.ordinary++;
      return;
    }
    await new Promise<void>((resolve, reject) => {
      const wake = () => {
        signal.removeEventListener("abort", cancel);
        resolve();
      };
      const cancel = () => {
        gate.queued.splice(gate.queued.indexOf(wake), 1);
        reject(signal.reason);
      };
      gate.queued.push(wake);
      signal.addEventListener("abort", cancel, { once: true });
    });
  }

  private freeSlot(): void {
    const next = this.gate.queued.shift();
    if (next) next();
    else this.gate.ordinary--;
  }

  private async fetchRequest<T = unknown>(
    method: string,
    params: Record<string, unknown>,
    signal: AbortSignal,
    priority = false,
  ): Promise<T> {
    // The VSCode bridge uses postMessage, not the browser's connection pool.
    const gated = !priority && this.serverUrl !== "vscode://mcp";
    if (gated) await this.takeSlot(signal);
    else if (priority) this.gate.priorityActive++;
    let held = true;
    // An aborted request gives its connection back at once: the gate is
    // shared, and a bridge that ignores AbortSignal would otherwise hold
    // the slot for good.
    const release = () => {
      if (!held) return;
      held = false;
      signal.removeEventListener("abort", release);
      if (gated) this.freeSlot();
      else if (priority && --this.gate.priorityActive === 0) [...this.gate.priorityIdle].forEach((wake) => wake());
    };
    if (signal.aborted) release();
    else signal.addEventListener("abort", release, { once: true });
    try {
      return await this.fetchJson<T>(method, params, signal);
    } finally {
      release();
    }
  }

  private async fetchJson<T = unknown>(
    method: string,
    params: Record<string, unknown>,
    signal: AbortSignal,
  ): Promise<T> {
    const body = {
      jsonrpc: "2.0",
      id: ++this.requestId,
      method,
      params,
    };

    console.log(`[spec-editor] sendRequest ${method} url=${this.serverUrl}`);

    // VSCode WebView: bridge.js intercepts fetch("vscode://mcp") and
    // handles postMessage. We use regular fetch — bridge does the rest.
    // (Do NOT call acquireVsCodeApi() here — bridge already owns it.)

    let response: Response;
    try {
      response = await fetch(this.serverUrl, {
        method: "POST",
        headers: { "Content-Type": "application/json", ...projectKeyHeaders(), ...callerHeaders(this.serverUrl) },
        body: JSON.stringify(body),
        signal,
      });
    } catch (err) {
      const reason = err instanceof Error ? err.message : String(err);
      throw new Error(`MCP ${this.serverUrl}: network error: ${reason}`);
    }

    if (!response.ok) {
      throw new Error(
        `MCP ${this.serverUrl}: HTTP ${response.status} ${response.statusText}`.trim(),
      );
    }

    const json = await response.json();

    if (json.error) {
      throw new Error(
        `MCP error: ${json.error.message ?? JSON.stringify(json.error)}`,
      );
    }

    return json.result as T;
  }
}

/**
 * `X-Project-Key` of the page's own project (`window.__SPEC_EDITOR_PROJECT_KEY__`,
 * injected by `spec-editor ui`), so with two registered projects each engine
 * accepts the calls of its own web interface.
 * @implements COM-2057
 */
export function projectKeyHeaders(): Record<string, string> {
  if (typeof window === "undefined") return {};
  const key = (window as unknown as Record<string, unknown>).__SPEC_EDITOR_PROJECT_KEY__;
  return typeof key === "string" && key ? { "X-Project-Key": key } : {};
}

/**
 * Auto-detect MCP server URL based on adapter.
 *
 * In VSCode Webview: uses window.__SPEC_EDITOR_MCP_PORT__
 * In JetBrains JCEF: uses window.__SPEC_EDITOR_MCP_PORT__
 * Behind nginx (Docker): uses relative /api/mcp
 * Otherwise: the same-origin /api/mcp proxy; next.config.js points it at the
 * stand's mcp_url (HOST-* element, REQ-112), so no port is hard-coded here.
 * @implements REQ-115
 */
export function getMcpUrl(): string {
  const result = (() => {
    if (typeof window !== "undefined") {
      const win = window as unknown as Record<string, unknown>;
      if (
        window.location.protocol === "vscode-webview:" ||
        typeof (win as any).acquireVsCodeApi !== "undefined"
      ) {
        return "vscode://mcp";
      }
      if (typeof win.__SPEC_EDITOR_MCP_BASE__ === "string" && win.__SPEC_EDITOR_MCP_BASE__.trim()) {
        return `${win.__SPEC_EDITOR_MCP_BASE__.trim().replace(/\/$/, "")}/mcp`;
      }
      if (win.__SPEC_EDITOR_MCP_PORT__) {
        return `http://127.0.0.1:${win.__SPEC_EDITOR_MCP_PORT__}/mcp`;
      }
      if (isBehindNginx()) {
        return "/api/mcp";
      }
      // Static export served by a plain file server: the deploy injects
      // window.__SPEC_EDITOR_MCP_PORT__ (REQ-115); no port is hard-coded here.
      return "";
    }
    return "/api/mcp";
  })();
  console.log("[spec-editor] getMcpUrl =>", result);
  return result;
}

/**
 * Base URL for a plugin-owned HTTP ingress (task 9.5): `GET
 * /breakpoints/ui-config`, `POST /hooks/breakpoint`, `GET
 * /hooks/breakpoint/<id>/status` — same MCP HTTP server `getMcpUrl()`
 * talks to, minus the `/mcp` suffix (those routes live at the server
 * root, not under `/mcp`). Mirrors `getMcpUrl()`'s three cases:
 *
 * - VSCode/JetBrains webview: the host injects its MCP port. Plugin
 *   discovery, module imports and HTTP ingress use that same server.
 *   An embedded host without an HTTP endpoint returns `null`.
 * - Behind nginx (Docker): `/api` (`nginx.conf` proxies `/api/breakpoints/`
 *   and `/api/hooks/` to the MCP server's own routes of the same name,
 *   alongside its existing `/api/mcp`/`/api/events`).
 * - `window.__SPEC_EDITOR_MCP_PORT__`: `http://127.0.0.1:<port>`; otherwise `/api`.
 */
export function getMcpBaseUrl(): string | null {
  if (typeof window === "undefined") return null;
  const win = window as unknown as Record<string, unknown>;
  if (typeof win.__SPEC_EDITOR_MCP_BASE__ === "string" && win.__SPEC_EDITOR_MCP_BASE__.trim()) {
    return win.__SPEC_EDITOR_MCP_BASE__.trim().replace(/\/$/, "");
  }
  if (win.__SPEC_EDITOR_MCP_PORT__) {
    return `http://127.0.0.1:${win.__SPEC_EDITOR_MCP_PORT__}`;
  }
  if (
    window.location.protocol === "vscode-webview:" ||
    typeof (win as any).acquireVsCodeApi !== "undefined"
  ) {
    return null;
  }
  if (win.__SPEC_EDITOR_NGINX_PROXY__ || isBehindNginx()) {
    return "/api";
  }
  return "/api";
}

function isBehindNginx(): boolean {
  if (typeof window !== "undefined") {
    const port = window.location.port;
    return port === "80" || port === "" || port === "3000";
  }
  return false;
}

/**
 * Auto-detect project path for multi-project MCP.
 *
 * Priority:
 * 1. window.__SPEC_EDITOR_PROJECT_PATH__ (set by VSCode/JetBrains extension)
 * 2. window.__vscode_workspace_path (VS Code webview context)
 * 3. Empty string (will cause MCP to return error if project_path is required)
 */
export function getProjectPath(): string {
  if (typeof window !== "undefined") {
    const win = window as unknown as Record<string, unknown>;
    if (typeof win.__SPEC_EDITOR_PROJECT_PATH__ === "string") {
      return win.__SPEC_EDITOR_PROJECT_PATH__ as string;
    }
    if (typeof (win as any).__vscode_workspace_path === "string") {
      return (win as any).__vscode_workspace_path;
    }
  }
  return "";
}

/**
 * SSE endpoint for real-time events.
 */
export function getSseUrl(): string {
  if (typeof window !== "undefined") {
    const win = window as unknown as Record<string, unknown>;
    if (win.__SPEC_EDITOR_MCP_PORT__) {
      // EventSource sends no headers: the project key goes in the query (COM-2057).
      const key = projectKeyHeaders()["X-Project-Key"];
      const query = key ? `?project=${encodeURIComponent(key)}` : "";
      return `http://127.0.0.1:${win.__SPEC_EDITOR_MCP_PORT__}/events${query}`;
    }
    if (win.__SPEC_EDITOR_NGINX_PROXY__ || isBehindNginx()) {
      return "/api/events";
    }
  }
  return "/api/events";
}
