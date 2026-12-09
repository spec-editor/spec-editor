/**
 * proHostApi.ts — the typed contract `extension.ts` passes to a plugin's
 * VS Code contribution at load time (see `proLoader.ts`). The plugin's own
 * VS Code module re-declares these same shapes structurally — it can't
 * import this file at build time (a separate esbuild package, only ever
 * `require()`d as a built CommonJS bundle) — mirroring
 * `packages/frontend/src/shell/types.ts`'s doc comment for the same
 * reason one layer up the plugin stack. Keep the two in sync by hand; a
 * mismatch only breaks at runtime, not at either package's own `typecheck`.
 *
 * Phase 11.3b: the OSS extension ships only the Spec (Reqs) tree, the
 * analysis-team half of the Agents tree, and element-version history/
 * diffing. Everything else — the Ops tab, blobs, `reengineer`, and
 * implementation-team task pause, plus a range of other plugin-only
 * capabilities — loads at runtime from the plugin's VS Code bundle, once
 * the MCP server's `/capabilities` reports `plugins[].vscode.entry_path`.
 */
import * as vscode from "vscode";

/** A tree provider shape both the OSS placeholder (`OpsPlaceholderProvider`)
 * and the plugin's real `OpsTreeProvider` satisfy. */
export interface OpsLikeProvider {
  getTreeItem(element: vscode.TreeItem): vscode.TreeItem | Thenable<vscode.TreeItem>;
  getParent?(element: vscode.TreeItem): vscode.ProviderResult<vscode.TreeItem>;
  getChildren(element?: vscode.TreeItem): vscode.ProviderResult<vscode.TreeItem[]>;
  onDidChangeTreeData: vscode.Event<vscode.TreeItem | undefined | void>;
  refresh(): void | Promise<void>;
}

/** A whole OSS tab a plugin takes over entirely (today: only "ops"). */
export interface ProTreeSection {
  tabId: "ops";
  provider: OpsLikeProvider;
}

export interface ProHostApi {
  vscode: typeof vscode;
  context: vscode.ExtensionContext;
  mcp: {
    callTool(name: string, args?: Record<string, unknown>): Promise<string>;
    callToolJson<T = unknown>(name: string, args?: Record<string, unknown>): Promise<T>;
    readonly port: number;
    readonly baseUrl: string;
  };
  log: {
    info(msg: string): void;
    warn(msg: string): void;
    error(msg: string): void;
  };
  registerTreeSection(section: ProTreeSection): void;
  registerCommand(id: string, fn: (...args: unknown[]) => unknown): vscode.Disposable;
  registerUriRoute(prefix: string, fn: (uri: vscode.Uri) => void): void;
  registerDocumentProvider(scheme: string, provider: vscode.TextDocumentContentProvider): vscode.Disposable;
  refreshTrees(): void;
  openElement(id: string): Promise<void>;
  activateTab(tabId: "reqs" | "agents" | "ops"): void;
  workspaceRoot(): string | undefined;
  cli: {
    resolve(): string;
    buildRunEnv(): Record<string, string>;
  };
  runControl: {
    isActive(): boolean;
    begin(shellCommand: string, opts: { name: string; statusText: string; tooltip: string; cwd?: string }): void;
    end(): void;
  };
  blob: {
    readonly scheme: string;
    buildUriString(elementId: string, hash: string | null, label: string): string;
  };
  agentTasks: {
    isPaused(taskId: string): boolean;
    setPaused(taskId: string, paused: boolean): void;
  };
}

export interface ProContribution {
  dispose?(): void;
}

/** The shape `proLoader.ts` expects a plugin entry module (the `require()`d
 * `.js` file) to export. */
export interface ProModule {
  activate(api: ProHostApi): ProContribution | void;
  deactivate?(): void;
  requiresCore?: string;
}
