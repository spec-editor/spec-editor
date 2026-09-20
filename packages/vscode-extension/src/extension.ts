import * as vscode from "vscode";
import { ChildProcess, spawn } from "child_process";
import * as path from "path";
import * as fs_log from "fs";
import { BlobDocumentProvider, BLOB_SCHEME, buildBlobUriString } from "./blobDocuments";
import { ProContribution, ProHostApi, ProTreeSection, OpsLikeProvider } from "./proHostApi";
import { loadProModule } from "./proLoader";

const MCP_PORT = 8088;

// ── Tracing & UI delay constants ──────────────────────────────────────────
// Single source of truth for delays after user actions that trigger
// asynchronous tree/diagram updates. Use these instead of magic numbers.
const UI_DELAY = {
  /** After fire(undefined) — wait for VSCode to re-render the tree. */
  TREE_REFRESH: 100,
  /** Delay before first reveal() attempt after tree refresh. */
  TREE_RESTORE_FIRST: 100,
  /** Second retry for reveal() */
  TREE_RESTORE_SECOND: 300,
  /** Final retry for reveal() */
  TREE_RESTORE_FINAL: 600,
  /** After delete — total wait before reading expanded state in tests. */
  DELETE_RESTORE_WAIT: 1000,
  /** After project switch — wait for loadElements to finish. */
  PROJECT_SWITCH: 2000,
  /** After MCP server start — wait for port to be ready. */
  MCP_READY_POLL: 300,
  /** Max MCP ready wait cycles */
  MCP_READY_CYCLES: 15,
  /** Between MCP call retries. */
  MCP_RETRY: 500,
  /** Docker mode health-check interval. */
  DOCKER_CHECK: 2000,
  /** MCP auto-restart delay after crash. */
  MCP_RESTART: 2000,
  /** Dialog timeout for showOpenDialog. */
  DIALOG_TIMEOUT: 30000,
  /** How long the green Start button stays visible after changes. */
  PENDING_LOAD_DELAY: 2000,
} as const;

// ── Project path resolution ───────────────────────────────────────────────
/**
 * Resolve a directory to a spec-editor project path.
 *
 * Checks for methodology.yaml in the given directory, and if not found,
 * tries a ``spec-editor`` subdirectory (common when spec-editor files
 * live in a subfolder of the main project).
 *
 * If methodology.yaml exists in both the root and the subfolder, prefers
 * the one that has actual data (an ``aspects/`` directory with content).
 *
 * Returns the resolved path if found, or null.
 */
function resolveProjectPath(candidate: string): string | null {
  const rootMethod = path.join(candidate, "methodology.yaml");
  const rootAspects = path.join(candidate, "aspects");
  const rootHasMethod = require("fs").existsSync(rootMethod);
  const rootHasData = rootHasMethod &&
    require("fs").existsSync(rootAspects) &&
    require("fs").readdirSync(rootAspects).length > 0;

  const sub = path.join(candidate, "spec-editor");
  const subMethod = path.join(sub, "methodology.yaml");
  const subAspects = path.join(sub, "aspects");
  const subHasMethod = require("fs").existsSync(subMethod);
  const subHasData = subHasMethod &&
    require("fs").existsSync(subAspects) &&
    require("fs").readdirSync(subAspects).length > 0;

  // Prefer subfolder if root has methodology but no data, and subfolder has both
  if (subHasMethod && subHasData && (!rootHasData || !rootHasMethod)) {
    return sub;
  }

  // Prefer root if it has methodology (with or without data)
  if (rootHasMethod) {
    return candidate;
  }

  // Subfolder with methodology but no data — still a valid project
  if (subHasMethod) {
    return sub;
  }

  return null;
}

// Log file with timestamp so each run gets its own file.
// Format: /tmp/spec-editor-2026-06-14T12-34-56.log
function makeLogPath(): string {
  const prefix = process.env.VSCODE_TEST ? "spec-editor-test" : "spec-editor";
  const ts = new Date().toISOString().replace(/:/g, "-").replace(/\..+/, "");
  return `/tmp/${prefix}-${ts}.log`;
}

// Symlink to the latest log for convenience: tail -f /tmp/spec-editor-latest.log
function updateLatestSymlink(logPath: string): void {
  const latest = process.env.VSCODE_TEST
    ? "/tmp/spec-editor-test-latest.log"
    : "/tmp/spec-editor-latest.log";
  try {
    fs_log.unlinkSync(latest);
  } catch {
    // doesn't exist yet
  }
  try {
    fs_log.symlinkSync(logPath, latest);
  } catch {
    // symlink may fail on some platforms — ignore
  }
}

const LOG_FILE = makeLogPath();
updateLatestSymlink(LOG_FILE);

// Re-init log file on each activation (VSCode caches extension modules,
// so module-level code only runs once. activate() is called each time).
let _logFile: string = LOG_FILE;
let _logInitDone = false;

function initLogging(): void {
  // Only create a new log file on the FIRST activate call.
  // Subsequent hot-reloads reuse the same file.
  if (!_logInitDone) {
    _logInitDone = true;
    return; // LOG_FILE already set at module load
  }
  // Hot reload: create a fresh log file for this session.
  _logFile = makeLogPath();
  updateLatestSymlink(_logFile);
  // Write a marker so we can confirm logging works.
  try {
    fs_log.appendFileSync(
      _logFile,
      `[${new Date().toISOString()}] START Logging initialized\n`,
    );
  } catch {
    // ignore
  }
}

function logEvent(level: string, msg: string): void {
  const ts = new Date().toISOString();
  const line = `[${ts}] ${level} ${msg}\n`;
  try {
    fs_log.appendFileSync(_logFile, line);
  } catch {
    // ignore
  }
  // Always write to output channel for headless test visibility
  try {
    if (outputChannel) {
      outputChannel.info(`${level} ${msg}`);
    }
  } catch {
    // ignore
  }
  // Also write to a known trace file for test debugging
  try {
    const traceFile = "/tmp/spec-editor-trace.log";
    fs_log.appendFileSync(traceFile, line);
  } catch {
    // ignore
  }
}

let mcpProcess: ChildProcess | undefined;
let mcpPort: number = MCP_PORT;
let activeMcpPort: number = MCP_PORT;
let pythonPath: string = "python3";
let detectedPythonPath: string = "";

/** Resolve the spec-editor CLI command from the current environment.
 *  Priority: pip binary > workspace .venv > extension .venv > PATH > python3 -m
 */
function resolveSpecEditorCli(): string {
  try {
    const fs = require("fs");

    // 1. Try spec-editor binary next to detected Python
    const py = detectedPythonPath || pythonPath;
    const bin = path.join(path.dirname(py), "spec-editor");
    if (fs.existsSync(bin)) return bin;

    // 2. Search workspace + parent dirs for .venv/bin/spec-editor
    // Also check sibling dirs (e.g. spec-editor2 next to the user's project)
    const folders = vscode.workspace.workspaceFolders;
    if (folders) {
      for (const f of folders) {
        for (let d = f.uri.fsPath; d !== path.dirname(d); d = path.dirname(d)) {
          const venvBin = path.join(d, ".venv", "bin", "spec-editor");
          if (fs.existsSync(venvBin)) return venvBin;
          // Also check siblings at each level
          try {
            const siblings = fs.readdirSync(d, { withFileTypes: true });
            for (const sib of siblings) {
              if (!sib.isDirectory()) continue;
              const sibVenv = path.join(d, sib.name, ".venv", "bin", "spec-editor");
              if (fs.existsSync(sibVenv)) return sibVenv;
            }
          } catch { /* skip unreadable dirs */ }
        }
      }
    }

    // 3. Search extension's own install path + parents for .venv/bin/spec-editor
    try {
      for (let d = extensionContext.extensionUri.fsPath; d !== path.dirname(d); d = path.dirname(d)) {
        const venvBin = path.join(d, ".venv", "bin", "spec-editor");
        if (fs.existsSync(venvBin)) return venvBin;
        if (d === "/") break;
      }
    } catch { /* ignore */ }

    // 4. Try pip-installed spec-editor from PATH
    const which = require("child_process").spawnSync("which", ["spec-editor"], { timeout: 2000 });
    if (which.status === 0 && which.stdout) {
      const binPath = which.stdout.toString().trim();
      if (binPath && fs.existsSync(binPath)) return binPath;
    }
  } catch (_) { /* ignore */ }

  // Fallback: python3 module
  return `${detectedPythonPath || pythonPath} -m spec_editor`;
}
let detectionTrace: string[] = [];
let outputChannel: vscode.LogOutputChannel;
let mcpReady: Promise<void> = Promise.resolve();
let extensionContext: vscode.ExtensionContext;
let treeProvider: SpecTreeProvider;
let treeView: vscode.TreeView<SpecTreeItem>;
let currentTab: "reqs" | "agents" | "ops" = "reqs";
let agentTreeProvider: AgentTreeProvider;
let opsTreeProvider: OpsLikeProvider;
let tabbedProvider: TabbedProvider;
let activePanel: vscode.WebviewPanel | undefined;
let statusBar: vscode.StatusBarItem;
let mcpConnected: boolean = false;
let mcpStatusTooltip: string = "";
let runTerminal: vscode.Terminal | undefined;
let runActive: boolean = false;
let sseReconnectTimer: NodeJS.Timeout | undefined;
let sseDebounceTimer: NodeJS.Timeout | undefined;

// ── Pro plugin loading (phase 11.3b) ──────────────────────────────────
// The OSS extension ships only the Spec functionality; the Ops tab,
// `reengineer`, implementation-team task pause, and a range of other
// Pro-only capabilities load at runtime from a plugin's VS Code bundle,
// once `GET /capabilities` reports one (see `proHostApi.ts`/`proLoader.ts`).
let proContribution: ProContribution | undefined;
let proWarningShown = false;
/** Handlers a loaded Pro module registered for the command ids OSS
 * pre-registers a routed stub for below (see `registerProRoutedCommand`).
 * Empty until Pro loads — every routed command shows "Available with
 * the spec-editor Pro plugin" until then. */
const proCommandHandlers = new Map<string, (...args: any[]) => any>();
/** URI-path prefixes a loaded plugin module handles — see the
 * `vscode.window.registerUriHandler` call below. */
const proUriRoutes: Array<{ prefix: string; fn: (uri: vscode.Uri) => void }> = [];

/** Register `id` once, at activation, dispatching to whatever handler a
 * loaded Pro module registered for it (via `ProHostApi.registerCommand`)
 * — or a one-line "Available with the spec-editor Pro plugin" message
 * when none has (module not loaded yet, load failed, or no plugin at
 * all). `package.json` still declares `id` unconditionally — VS Code
 * needs static command contributions regardless of which module ends up
 * handling the click. */
function registerProRoutedCommand(id: string): vscode.Disposable {
  return vscode.commands.registerCommand(id, async (...args: any[]) => {
    const handler = proCommandHandlers.get(id);
    if (handler) return handler(...args);
    vscode.window.showInformationMessage(
      "Available with the spec-editor Pro plugin.",
    );
  });
}

function _setPendingChanges(): void {
  logEvent("TRACE", "_setPendingChanges: setting pendingChanges=true");
  outputChannel.info("Elements updated — pending changes set");
  vscode.commands.executeCommand(
    "setContext",
    "specEditor.pendingChanges",
    true,
  );
  // Notify WebView so diagram can auto-refresh or show Update button
  if (activePanel) {
    activePanel.webview.postMessage({
      type: "specEditor",
      event: "elementsChanged",
    });
  }
}

let tempElementFiles: Map<
  string,
  { aspect: string; elementType: string; id: string; title: string }
> = new Map();

function parseYamlFrontmatter(raw: string): Record<string, string> {
  const result: Record<string, string> = {};
  const lines = raw.split("\n");
  let inYaml = false;
  let currentKey = "";
  let currentValue = "";
  for (const line of lines) {
    if (line === "---") {
      if (!inYaml) {
        inYaml = true;
        continue;
      } else break;
    }
    if (!inYaml) continue;
    const match = line.match(/^(\w+):\s*(.*)$/);
    if (match) {
      if (currentKey) result[currentKey] = currentValue.trim();
      currentKey = match[1];
      currentValue = match[2];
    } else if (currentKey) {
      currentValue += "\n" + line;
    }
  }
  if (currentKey) result[currentKey] = currentValue.trim();
  // Unquote
  for (const key of Object.keys(result)) {
    let v = result[key];
    if (
      (v.startsWith("'") && v.endsWith("'")) ||
      (v.startsWith('"') && v.endsWith('"'))
    ) {
      v = v.slice(1, -1);
    }
    result[key] = v;
  }
  return result;
}

async function syncAgentConfig(): Promise<void> {
  const wsRoot = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
  if (!wsRoot) return;
  const agentsPath: string = path.join(wsRoot, "agents.yaml");
  if (!require("fs").existsSync(agentsPath)) return;
  const cfg: vscode.WorkspaceConfiguration =
    vscode.workspace.getConfiguration("specEditor");
  const readAgent = (pfx: string) => ({
    provider: cfg.get<string>(`${pfx}.provider`),
    model: cfg.get<string>(`${pfx}.model`),
    temperature: cfg.get<number>(`${pfx}.temperature`),
    max_tokens: cfg.get<number>(`${pfx}.maxTokens`),
  });
  const yaml: string =
    [
      "agents:",
      "  agent_1:",
      ...Object.entries(readAgent("reasoningModel")).map(([k, v]) => `    ${k}: ${v}`),
      "  agent_2:",
      ...Object.entries(readAgent("chatModel")).map(([k, v]) => `    ${k}: ${v}`),
      "  orchestrator:",
      ...Object.entries(readAgent("orchestrator")).map(
        ([k, v]) => `    ${k}: ${v}`,
      ),
      "max_rounds: 20",
      "max_time_minutes: 30",
    ].join("\n") + "\n";
  require("fs").writeFileSync(agentsPath, yaml);
  outputChannel.info("agents.yaml synced from VSCode settings");
  logEvent("INFO", "agents.yaml synced");
  if (mcpProcess) {
    mcpProcess.kill();
    mcpProcess = undefined;
  }
  const config: vscode.WorkspaceConfiguration =
    vscode.workspace.getConfiguration("specEditor");
  mcpReady = startMcpServer(config).catch((err: Error) =>
    outputChannel.error(`Failed to restart MCP: ${err.message}`),
  );
}

function notifyWebView(event: string): void {
  if (activePanel) {
    activePanel.webview.postMessage({ type: "specEditor", event });
  }
}

export async function activate(context: vscode.ExtensionContext): Promise<void> {
  initLogging();
  extensionContext = context;
  outputChannel = vscode.window.createOutputChannel("Spec Editor", {
    log: true,
  });
  outputChannel.info("Spec Editor extension activated");

  // Resolve spec-editor CLI on activation
  const cliPath = resolveSpecEditorCli();
  outputChannel.info(`Spec Editor CLI: ${cliPath}`);

  // ── Channel sync poller: every 60s, pull/push all tracker channels ──
  const syncInterval = setInterval(() => {
    const wsRoot = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
    if (!wsRoot || runActive) return; // don't poll during active run
    const cli = resolveSpecEditorCli();
    const { exec } = require("child_process");
    exec(`${cli} sync -p "${wsRoot}"`, { timeout: 30000 }, (err: any, stdout: string) => {
      if (!err && stdout.trim()) {
        outputChannel.info(`[sync] ${stdout.trim()}`);
      }
    });
  }, 60_000);
  context.subscriptions.push({ dispose: () => clearInterval(syncInterval) });

  // ── Chat watcher: auto-capture requirements from Copilot chat ──
  // Watches ALL Copilot sessions. When a new message appears, checks if the
  // session's cwd is a spec-editor project (has methodology.yaml). If so,
  // captures the requirement into THAT project — even if it's not the
  // currently open workspace.
  let lastChatTurnId = 0;
  const chatWatchInterval = setInterval(async () => {
    if (!mcpConnected) return;

    try {
      const dbPath = path.join(
        require("os").homedir(),
        "Library/Application Support/Code/User/globalStorage/github.copilot-chat/session-store.db",
      );
      if (!require("fs").existsSync(dbPath)) return;

      const cli = resolveSpecEditorCli();
      const python = cli.includes(".venv")
        ? cli.replace(/\/spec-editor$/, "/python")
        : "python3";

      const { execSync } = require("child_process");
      // Fetch ALL new turns with their session cwd — no workspace filter.
      // We'll resolve each cwd to a spec-editor project path in JS below.
      const script =
        `import sqlite3,json;db=sqlite3.connect(${JSON.stringify(dbPath)});` +
        `rows=db.execute(` +
          `'SELECT t.id,t.user_message,s.cwd FROM turns t JOIN sessions s ON t.session_id=s.id WHERE t.id>? ORDER BY t.id ASC',` +
          `[${lastChatTurnId}]` +
        `).fetchall();print(json.dumps([[r[0],r[1][:500],r[2]] for r in rows[-10:]]))`;
      const result = execSync(
        `${python} -c "${script.replace(/"/g, '\\"')}"`,
        { timeout: 5000, encoding: "utf-8" },
      ).trim();

      if (!result || result === "[]") return;
      const rows: [number, string, string][] = JSON.parse(result);

      let capturedAny = false;
      for (const [turnId, msg, cwd] of rows) {
        lastChatTurnId = Math.max(lastChatTurnId, turnId);
        if (msg.length < 20) continue;

        // Check if this session's cwd is a spec-editor project
        const projPath = cwd ? resolveProjectPath(cwd) : null;
        if (!projPath) continue; // not a spec-editor project — skip

        try {
          await callMcp("spec_editor_system", {
            command: "capture_requirement",
            text: msg,
            title: msg.substring(0, 80).replace(/\n/g, " "),
            project_path: projPath,
          });
          logEvent("INFO", `chatWatcher: captured SRC from turn ${turnId} → ${projPath}`);
          capturedAny = true;
        } catch { /* dup or error */ }
      }
      if (capturedAny) {
        treeProvider.loadElements();
      }
    } catch { /* DB locked, Python missing, etc. */ }
  }, 30_000);
  context.subscriptions.push({ dispose: () => clearInterval(chatWatchInterval) });

  context.subscriptions.push(
    vscode.workspace.onDidSaveTextDocument(async (doc: vscode.TextDocument) => {
      const fp: string = doc.uri.fsPath;
      const info = tempElementFiles.get(fp);

      if (info) {
        // Temp file edited via createElement/editElement
        const rawContent: string = doc.getText();
        const bodyContent = rawContent.replace(/^---\n[\s\S]*?\n---\n*/, "");
        const yaml = parseYamlFrontmatter(rawContent);
        const title = yaml["title"] || info.title;
        const parent = yaml["parent"] || undefined;
        try {
          await callMcp("write_element", {
            aspect: info.aspect,
            element_type: info.elementType,
            id: info.id,
            title,
            content: bodyContent,
            parent,
          });
          logEvent("INFO", `createElement: saved ${info.id}`);
          // Show update indicator + pending changes flag
          treeView.message = `$(sync~spin) Updating ${info.id}...`;
          _setPendingChanges();
          setTimeout(() => {
            treeProvider.loadElements();
          }, UI_DELAY.TREE_REFRESH);
        } catch (e: any) {
          outputChannel.warn(`Failed to sync ${info.id}: ${e.message}`);
        }
        return;
      }

      // Temp file opened directly (not through editElement command)
      if (fp.includes("/spec-editor-temp/") && fp.endsWith(".md")) {
        const fileName: string = path.basename(fp, ".md");
        const match = fileName.match(/^([A-Z]+-\S+)/);
        if (match) {
          const elementId: string = match[1];
          const rawContent: string = doc.getText();
          const bodyContent = rawContent.replace(/^---\n[\s\S]*?\n---\n*/, "");
          const yaml = parseYamlFrontmatter(rawContent);
          const aspect = yaml["aspect"] || "";
          const elementType = yaml["element_type"] || "";
          const title = yaml["title"] || elementId;
          const parent = yaml["parent"] || undefined;
          if (aspect && elementType) {
            try {
              await callMcp("write_element", {
                aspect,
                element_type: elementType,
                id: elementId,
                title,
                content: bodyContent,
                parent,
              });
              logEvent("INFO", `tempSave: synced ${elementId}`);
              treeView.message = `$(sync~spin) Syncing ${elementId}...`;
              _setPendingChanges();
              setTimeout(() => {
                treeProvider.loadElements();
              }, UI_DELAY.TREE_REFRESH);
            } catch (e: any) {
              outputChannel.warn(
                `Failed to sync temp file ${elementId}: ${e.message}`,
              );
            }
          }
        }
        return;
      }

      // Any .md file in aspects/ folder — edited externally (e.g. opened from tree)
      if (fp.includes("/aspects/") && fp.endsWith(".md")) {
        const fileName: string = path.basename(fp, ".md");
        const match = fileName.match(/^([A-Z]+-\S+)/);
        if (match) {
          const elementId: string = match[1];
          const rawContent: string = doc.getText();
          const bodyContent = rawContent.replace(/^---\n[\s\S]*?\n---\n*/, "");
          const yaml = parseYamlFrontmatter(rawContent);
          const aspect = yaml["aspect"] || "";
          const elementType = yaml["element_type"] || "";
          const title = yaml["title"] || fileName;
          const parent = yaml["parent"] || undefined;
          if (aspect && elementType) {
            try {
              await callMcp("write_element", {
                aspect,
                element_type: elementType,
                id: elementId,
                title,
                content: bodyContent,
                parent,
              });
              logEvent(
                "INFO",
                `externalSave: synced ${elementId} in ${aspect}`,
              );
              treeView.message = `$(sync~spin) Syncing ${elementId}...`;
              _setPendingChanges();
              setTimeout(() => {
                treeProvider.loadElements();
              }, UI_DELAY.TREE_REFRESH);
            } catch (e: any) {
              outputChannel.warn(
                `Failed to sync external file ${elementId}: ${e.message}`,
              );
            }
          }
        }
      }
    }),
  );

  context.subscriptions.push(
    vscode.workspace.onDidChangeConfiguration(
      async (e: vscode.ConfigurationChangeEvent) => {
        if (!e.affectsConfiguration("specEditor")) return;
        logEvent("INFO", "Config changed: syncing to agents.yaml");
        await syncAgentConfig();
      },
    ),
  );

  logEvent("START", "Extension activated");

  // Auto-configure MCP server for Copilot on first activation
  await _ensureMcpJson();

  // Init context keys to safe defaults
  vscode.commands.executeCommand(
    "setContext",
    "specEditor.pendingChanges",
    false,
  );
  vscode.commands.executeCommand("setContext", "specEditor.runActive", false);

  statusBar = vscode.window.createStatusBarItem(
    vscode.StatusBarAlignment.Right,
    100,
  );
  statusBar.text = "$(error) Spec Editor";
  logEvent("INFO", "StatusBar init: $(error) (activate)");
  statusBar.tooltip = "MCP server not connected — click to open project";
  statusBar.command = "specEditor._quickOpen";
  statusBar.color = new vscode.ThemeColor("statusBarItem.errorForeground");
  statusBar.show();

  // Question notification badge
  const questionBar = vscode.window.createStatusBarItem(
    vscode.StatusBarAlignment.Right,
    99,
  );
  questionBar.command = "specEditor.viewQuestions";
  questionBar.hide();
  context.subscriptions.push(questionBar);

  // Register showLog command — opens latest log file
  context.subscriptions.push(
    vscode.commands.registerCommand("specEditor.showLog", async () => {
      const latestLog = "/tmp/spec-editor-latest.log";
      if (require("fs").existsSync(latestLog)) {
        const doc: vscode.TextDocument =
          await vscode.workspace.openTextDocument(vscode.Uri.file(latestLog));
        vscode.window.showTextDocument(doc, { preview: false });
      } else {
        vscode.window.showInformationMessage(
          "No log file found. The extension creates /tmp/spec-editor-latest.log after activation.",
        );
      }
    }),
    vscode.commands.registerCommand("specEditor.tabReqs", async () => {
      switchTab("reqs");
    }),
    vscode.commands.registerCommand("specEditor.tabAgents", async () => {
      switchTab("agents");
    }),
    vscode.commands.registerCommand("specEditor.tabOps", async () => {
      switchTab("ops");
    }),
    vscode.commands.registerCommand("specEditor.openAgentChat", async (agentKey: string) => {
      openAgentChat(agentKey);
    }),
    vscode.commands.registerCommand("specEditor.openAgentSettings", async (agentKey: string) => {
      openAgentSettings(agentKey);
    }),
    vscode.commands.registerCommand("specEditor.toggleAgentPaused", async (arg: any) => {
      // Inline context menu passes AgentTreeItem as first arg; command click passes key string
      const agentKey: string =
        typeof arg === "string" ? arg : arg?.agentKey || "";
      if (agentKey) await toggleAgentPaused(agentKey);
    }),
    // ── Pro-routed commands (Ops tab, implementation-team task pause,
    // and a range of other Pro-only capabilities) — package.json
    // declares all of these ids since VS Code needs static
    // contributions; each shows "Available with the spec-editor Pro
    // plugin" until the plugin's VS Code bundle registers its real
    // handler (see
    // `registerProRoutedCommand`/`proCommandHandlers` and `proHostApi.ts`).
    registerProRoutedCommand("specEditor.toggleTaskPaused"),
    registerProRoutedCommand("specEditor.showChanges"),
    vscode.commands.registerCommand(
      "specEditor.showChangesForElement",
      async (...args: any[]) => {
        // Same "context menu passes the tree item, command palette passes
        // a plain id string" convention as specEditor.editElement above.
        let elementId: string = args[0];
        if (typeof elementId !== "string") {
          const item: SpecTreeItem | undefined = args[0];
          elementId = item?.id || "";
        }
        await showHistoryForElement(elementId);
      },
    ),
    registerProRoutedCommand("specEditor.showCodeForElement"),
    vscode.commands.registerCommand("specEditor.refreshTree", async () => {
      logEvent("INFO", "refreshTree: manual refresh triggered");
      await Promise.all([treeProvider.loadElements(), opsTreeProvider.refresh()]);
      vscode.window.showInformationMessage(
        `Tree refreshed: ${treeProvider.elements.length} elements`,
      );
    }),
  );

  // vscode://spec-editor.spec-editor-vscode/<prefix>/... deep links (the
  // VSCode counterpart of the web `?view=&element=` one). The registration
  // itself stays OSS (package.json declares `onUri`); each path prefix is
  // resolved by whichever plugin module registered it through
  // `proUriRoutes` (see `registerUriRoute` in `buildProHostApi`). A link
  // nobody handles gets one generic message rather than a silent no-op.
  context.subscriptions.push(
    vscode.window.registerUriHandler({
      handleUri(uri: vscode.Uri) {
        const route = proUriRoutes.find((r) => uri.path.startsWith(r.prefix));
        if (route) {
          route.fn(uri);
          return;
        }
        vscode.window.showWarningMessage(
          `Spec Editor: no installed plugin handles the link ${uri.path}.`,
        );
      },
    }),
  );

  // File watcher: auto-refresh tree when aspects/ files change on disk
  const aspectsWatcher: vscode.FileSystemWatcher =
    vscode.workspace.createFileSystemWatcher("**/aspects/**/*.md");
  let _refreshTimer: ReturnType<typeof setTimeout> | null = null;
  const debouncedRefresh = (): void => {
    if (_refreshTimer) clearTimeout(_refreshTimer);
    _refreshTimer = setTimeout(() => {
      logEvent("INFO", "refreshTree: aspects file changed on disk");
      treeProvider.loadElements();
    }, 1000); // debounce 1s
  };
  aspectsWatcher.onDidCreate(debouncedRefresh);
  aspectsWatcher.onDidChange(debouncedRefresh);
  aspectsWatcher.onDidDelete(debouncedRefresh);
  context.subscriptions.push(aspectsWatcher);

  context.subscriptions.push(
    vscode.commands.registerCommand("specEditor.open", handleOpenProject),
    vscode.commands.registerCommand("specEditor.newProject", handleNewProject),
    vscode.commands.registerCommand(
      "specEditor.viewDiagram",
      handleViewDiagram,
    ),
    vscode.commands.registerCommand("specEditor.resetProject", async () => {
      const confirm = await vscode.window.showWarningMessage(
        "Reset all aspects except sources? This deletes all generated specification elements.",
        { modal: true },
        "Reset",
      );
      if (confirm !== "Reset") return;

      try {
        const elementsStr: any = await callMcp("list_all_elements", {});
        const data =
          typeof elementsStr === "string"
            ? JSON.parse(elementsStr)
            : elementsStr;
        const elements = data.elements || data;
        let deleted = 0;
        for (const el of elements) {
          if (!el.id.startsWith("SRC-")) {
            try {
              await callMcp("delete_element", {
                element_id: el.id,
                force: true,
              });
              deleted++;
            } catch {}
          }
        }
        treeProvider.loadElements();
        // Clean up run artifacts (checkpoint + log)
        const wsRoot = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
        if (wsRoot) {
          const fs = require("fs");
          const path = require("path");
          const checkpointFile = path.join(
            wsRoot,
            ".spec-editor-checkpoint.json",
          );
          const runLogFile = path.join(wsRoot, ".spec-editor-run.log");
          try {
            fs.unlinkSync(checkpointFile);
          } catch {}
          try {
            fs.unlinkSync(runLogFile);
          } catch {}
        }
        vscode.window.showInformationMessage(
          `Reset complete: ${deleted} elements deleted. Sources preserved.`,
        );
      } catch (e: any) {
        vscode.window.showErrorMessage(`Reset failed: ${e.message}`);
      }
    }),
    vscode.commands.registerCommand("specEditor.createElement", async () => {
      let aspects: string[] = [];
      try {
        const methodData: string = await callMcp("get_methodology", {});
        const data2: any = JSON.parse(methodData);
        aspects = (data2.aspects || []).map((a: any) => a.name);
      } catch {
        aspects = [
          "modules",
          "user_scenarios",
          "user_interface",
          "data_entities",
          "nfr",
          "implementation",
          "metrics",
          "sources",
        ];
      }
      if (aspects.length === 0) {
        vscode.window.showErrorMessage(
          "No aspects found. Create a project first.",
        );
        return;
      }
      const aspect: string | undefined = await vscode.window.showQuickPick(
        aspects,
        {
          placeHolder: "Select aspect for new element",
        },
      );
      if (!aspect) return;

      let elementType: string = "module";
      try {
        const methodData: string = await callMcp("get_methodology", {});
        const md: any = JSON.parse(methodData);
        const asp = (md.aspects || []).find((a: any) => a.name === aspect);
        if (asp?.element_types?.length > 0) {
          elementType = asp.element_types[0].name;
        }
      } catch {
        // ignore, use default
      }

      const title: string | undefined = await vscode.window.showInputBox({
        prompt: "Element title",
        placeHolder: "My new element",
      });
      if (title === undefined) return;

      const result: string = await callMcp("write_element", {
        aspect,
        element_type: elementType,
        id: "",
        title,
        content: "",
      });
      const data: any = JSON.parse(result);
      const generatedId: string = data.element_id || "unknown";

      const tmpDir: string = path.join(
        require("os").tmpdir(),
        "spec-editor-temp",
      );
      require("fs").mkdirSync(tmpDir, { recursive: true });
      const tmpFile: string = path.join(tmpDir, `${generatedId}.md`);
      const template: string = `---
id: ${generatedId}
aspect: ${aspect}
element_type: ${elementType}
title: ${title}
status: draft

---

(Write your content here)
`;
      require("fs").writeFileSync(tmpFile, template);
      tempElementFiles.set(tmpFile, {
        aspect,
        elementType,
        id: generatedId,
        title,
      });

      const doc: vscode.TextDocument = await vscode.workspace.openTextDocument(
        vscode.Uri.file(tmpFile),
      );
      vscode.window.showTextDocument(doc);

      treeProvider.loadElements();
      outputChannel.info(`Created element ${generatedId} in ${aspect}`);
      logEvent("INFO", `createElement: ${generatedId} / ${aspect}`);
    }),
    vscode.commands.registerCommand("specEditor._openMethodology", async () => {
      const wsRoot: string | undefined =
        vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
      if (!wsRoot) return;
      const methodPath: vscode.Uri = vscode.Uri.file(
        path.join(wsRoot, "methodology.yaml"),
      );
      const doc: vscode.TextDocument =
        await vscode.workspace.openTextDocument(methodPath);
      vscode.window.showTextDocument(doc);
    }),
    vscode.commands.registerCommand(
      "specEditor.selectMethodology",
      async () => {
        const wsRoot: string | undefined =
          vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
        if (!wsRoot) return;

        const methodPath: string = path.join(wsRoot, "methodology.yaml");
        const exists: boolean = require("fs").existsSync(methodPath);

        if (exists) {
          const confirm: string | undefined =
            await vscode.window.showWarningMessage(
              "A methodology.yaml already exists. Selecting a new methodology will OVERWRITE the file and replace all aspect definitions. Any custom aspect configuration will be lost. Continue?",
              { modal: true },
              "Overwrite",
            );
          if (confirm !== "Overwrite") return;
        }

        const methodologies: string[] = ["waterfall", "agile", "api_first"];
        const method: string | undefined = await vscode.window.showQuickPick(
          methodologies,
          { placeHolder: "Select methodology" },
        );
        if (!method) return;

        const template: string = getMethodologyTemplate(method);
        require("fs").writeFileSync(methodPath, template);
        require("fs").mkdirSync(path.join(wsRoot, "aspects"), {
          recursive: true,
        });

        vscode.window.showInformationMessage(
          `Methodology set to ${method}. Tree will reload.`,
        );
        treeProvider.loadElements();
        logEvent("INFO", `selectMethodology: ${method}`);
      },
    ),
    vscode.commands.registerCommand("specEditor.validate", handleValidate),
    vscode.commands.registerCommand("specEditor.startMcp", async () => {
      const cfg: vscode.WorkspaceConfiguration =
        vscode.workspace.getConfiguration("specEditor");
      try {
        await startMcpServer(cfg);
      } catch (err: any) {
        vscode.window.showErrorMessage(
          `MCP server failed to start: ${err.message}`,
        );
      }
    }),
    vscode.commands.registerCommand(
      "specEditor._testDelete",
      async (elementId: string) => {
        logEvent("TRACE", `_testDelete: START id=${elementId}`);
        if (!elementId) return;
        await callMcp("delete_element", { element_id: elementId });
        logEvent("TRACE", `_testDelete: MCP deleted ${elementId}`);
        treeProvider.removeElement(elementId);
        logEvent("TRACE", `_testDelete: removeElement called`);
        const elsAfter: string = await callMcp("list_all_elements", {});
        const data: any = JSON.parse(elsAfter);
        const list: any[] = data.elements || [];
        const found: any[] = list.filter((e: any) => e.id === elementId);
        logEvent(
          "TRACE",
          `_testDelete: list has ${list.length} elements, deleted found=${found.length}`,
        );
      },
    ),
    // Internal: expose expanded aspects for E2E testing
    vscode.commands.registerCommand("specEditor._getExpandedAspects", () => {
      return [...treeProvider._expandedAspects];
    }),
    // Internal: programmatically expand an aspect for E2E testing
    vscode.commands.registerCommand(
      "specEditor._expandAspect",
      (aspect: string) => {
        treeProvider.expandAspect(aspect);
      },
    ),
    vscode.commands.registerCommand(
      "specEditor._testSwitchProject",
      async (projectPath: string) => {
        // Multi-project: project_path is auto-injected by callMcp.
        // Just reload elements to verify the project is accessible.
        treeProvider.loadElements();
        mcpConnected = true;
        mcpStatusTooltip = `MCP server on port ${activeMcpPort || mcpPort}`;
        statusBar.text = "$(checklist) Spec Editor";
        statusBar.tooltip = mcpStatusTooltip;
        statusBar.color = undefined;
        logEvent(
          "OK",
          `_testSwitchProject: status bar updated for ${projectPath}`,
        );
      },
    ),
    vscode.commands.registerCommand(
      "specEditor.editElement",
      async (...args: any[]) => {
        let elementId: string = args[0];
        if (typeof elementId !== "string") {
          // Context menu passes SpecTreeItem as first arg.
          const item: SpecTreeItem | undefined = args[0];
          // Use item.id (set to element ID in constructor).
          elementId = item?.id || "";
          if (!elementId) {
            // Fallback: parse from tooltip
            elementId = args[0]?.tooltip?.match(/[A-Z]+-\d+/)?.[0] || "";
          }
        }
        if (!elementId) return;
        const tmpDir: string = path.join(
          require("os").tmpdir(),
          "spec-editor-temp",
        );
        require("fs").mkdirSync(tmpDir, { recursive: true });
        const tmpFile: string = path.join(tmpDir, `${elementId}.md`);
        // Check if already open — visible editors
        const tmpUri = vscode.Uri.file(tmpFile);
        // Check all open documents
        var realTmp = tmpFile;
        try {
          if (require("fs").existsSync(tmpFile)) {
            realTmp = require("fs").realpathSync(tmpFile);
          }
        } catch {
          realTmp = tmpFile;
        }
        logEvent("TRACE", `editElement: realTmp=${realTmp}`);
        for (const doc of vscode.workspace.textDocuments) {
          if (doc.isClosed) continue;
          var docPath = "";
          try {
            docPath = require("fs").realpathSync(doc.uri.fsPath);
          } catch {
            docPath = doc.uri.fsPath;
          }
          logEvent("TRACE", `editElement: check doc=${docPath}`);
          if (docPath === realTmp) {
            logEvent("TRACE", `editElement: FOUND existing doc, focusing`);
            await vscode.window.showTextDocument(doc, {
              preserveFocus: true,
              viewColumn: vscode.ViewColumn.One,
            });
            return;
          }
        }
        try {
          const raw: string = await callMcp("read_element", {
            element_id: elementId,
          });
          const el: any = JSON.parse(raw);

          // Build YAML frontmatter with all relationships
          let yaml = `---
id: ${elementId}
aspect: ${el.aspect || ""}
element_type: ${el.element_type || "module"}
title: ${el.title || elementId}
status: ${el.status || "draft"}
`;
          if (el.parent) yaml += `parent: ${el.parent}\n`;
          if (el.children?.length)
            yaml += `children:\n${el.children.map((c: string) => `  - ${c}`).join("\n")}\n`;
          if (el.derived_from?.length)
            yaml += `derived_from:\n${el.derived_from.map((d: string) => `  - ${d}`).join("\n")}\n`;
          if (el.tags?.length)
            yaml += `tags:\n${el.tags.map((t: string) => `  - ${t}`).join("\n")}\n`;
          if (el.relationships && Object.keys(el.relationships).length > 0) {
            yaml += "relationships:\n";
            for (const [rtype, entries] of Object.entries(el.relationships)) {
              yaml += `  ${rtype}:\n`;
              for (const e of entries as any[]) {
                yaml += `    - role: ${e.role}\n      target: ${e.target}\n`;
              }
            }
          }
          yaml += `---\n\n${el.content || ""}\n`;

          require("fs").writeFileSync(tmpFile, yaml);
          tempElementFiles.set(tmpFile, {
            aspect: el.aspect || "",
            elementType: el.element_type || "module",
            id: elementId,
            title: el.title || elementId,
          });
          const doc: vscode.TextDocument =
            await vscode.workspace.openTextDocument(vscode.Uri.file(tmpFile));
          vscode.window.showTextDocument(doc);
        } catch (e: any) {
          vscode.window.showErrorMessage(`Edit failed: ${e.message}`);
        }
      },
    ),
    vscode.commands.registerCommand(
      "specEditor.deleteElement",
      async (...args: any[]) => {
        outputChannel.info(
          "deleteElement: CALLED args=" +
            JSON.stringify(
              args.map((a: any) =>
                typeof a === "object" ? a?.id || a?.label : a,
              ),
            ),
        );
        logEvent("INFO", `deleteElement: CALLED with ${args.length} args`);

        // Collect element IDs from all args (clicked item + multi-selection)
        const ids: string[] = [];
        for (const arg of args) {
          if (!arg) continue;
          if (Array.isArray(arg)) {
            // Multi-select: arg is array of SpecTreeItem
            for (const item of arg) {
              const id =
                typeof item === "string"
                  ? item
                  : item?.id || item?.context?.elementId || "";
              if (id) ids.push(id);
            }
          } else if (typeof arg === "string") {
            ids.push(arg);
          } else if (typeof arg === "object") {
            const id = arg?.id || arg?.context?.elementId || "";
            if (id) ids.push(id);
          }
        }

        // Deduplicate
        const uniqueIds = [...new Set(ids.filter(Boolean))];
        if (uniqueIds.length === 0) return;

        const label =
          uniqueIds.length === 1
            ? `element ${uniqueIds[0]}`
            : `${uniqueIds.length} elements`;

        const confirm: string | undefined =
          await vscode.window.showWarningMessage(
            `Delete ${label}? This cannot be undone.`,
            { modal: true },
            "Delete",
          );
        if (confirm !== "Delete") {
          logEvent(
            "INFO",
            `deleteElement: cancelled for ${uniqueIds.length} elements`,
          );
          return;
        }

        let deleted = 0;
        let failed = 0;
        for (const elementId of uniqueIds) {
          try {
            const tmpFile: string = path.join(
              require("os").tmpdir(),
              "spec-editor-temp",
              `${elementId}.md`,
            );
            if (require("fs").existsSync(tmpFile)) {
              require("fs").unlinkSync(tmpFile);
              tempElementFiles.delete(tmpFile);
            }
            logEvent("INFO", `deleteElement: confirming ${elementId}`);
            const mcpResponse: string = await callMcp("delete_element", {
              element_id: elementId,
              force: true,
            });
            logEvent(
              "TRACE",
              `deleteElement: MCP response for ${elementId}: ${mcpResponse.slice(0, 200)}`,
            );
            treeProvider.removeElement(elementId);
            deleted++;
            logEvent("OK", `deleteElement: removed ${elementId}`);
          } catch (e: any) {
            failed++;
            logEvent(
              "ERROR",
              `deleteElement: failed ${elementId}: ${e.message}`,
            );
          }
        }

        if (deleted > 0) {
          vscode.window.showInformationMessage(
            `Deleted: ${deleted} element(s)${failed > 0 ? ` (${failed} failed)` : ""}`,
          );
        } else {
          vscode.window.showErrorMessage(
            `Failed to delete ${failed} element(s)`,
          );
        }
        logEvent("INFO", `deleteElement: deleted=${deleted} failed=${failed}`);
      },
    ),
    vscode.commands.registerCommand("specEditor.setApiKey", async () => {
      const key: string | undefined = await vscode.window.showInputBox({
        prompt: "Enter your LLM API key (stored securely in OS keychain)",
        placeHolder: "sk-...",
        password: true,
      });
      if (key === undefined) return;
      await extensionContext.secrets.store("specEditor.apiKey", key);
      vscode.window.showInformationMessage("API key saved securely.");
      logEvent("INFO", "API key updated");
    }),
    vscode.commands.registerCommand("specEditor.runPending", async () => {
      vscode.commands.executeCommand("specEditor.run");
    }),
    vscode.commands.registerCommand("specEditor.viewQuestions", async () => {
      const wsRoot = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
      if (!wsRoot) {
        vscode.window.showErrorMessage("No workspace folder open");
        return;
      }
      // Resolve project path
      const resolved = resolveProjectPath(wsRoot);
      const projPath = resolved || wsRoot;
      const questionsPath = path.join(projPath, "questions.jsonl");

      if (!require("fs").existsSync(questionsPath)) {
        vscode.window.showInformationMessage("No questions yet. Agents will ask when they need clarification.");
        return;
      }

      const lines = require("fs").readFileSync(questionsPath, "utf-8").trim().split("\n");
      const questions = lines.map((l: string) => { try { return JSON.parse(l); } catch { return null; } }).filter(Boolean);
      const openQuestions = questions.filter((q: any) => q.status === "open");

      if (openQuestions.length === 0) {
        vscode.window.showInformationMessage("All questions answered. ✅");
        return;
      }

      // Show quick pick to answer questions
      // Typed explicitly: `openQuestions` is `any`, and an untyped `items`
      // makes `showQuickPick` resolve to its string overload — then
      // `selected.question` fails to type-check.
      const items: Array<vscode.QuickPickItem & { question: any }> = openQuestions.map((q: any) => ({
        label: `$(comment) ${q.agent}: ${q.question.substring(0, 100)}`,
        description: q.id,
        detail: q.options?.length ? `Options: ${q.options.join(", ")}` : "Free text answer",
        question: q,
      }));

      const selected = await vscode.window.showQuickPick(items, {
        placeHolder: `Select a question to answer (${openQuestions.length} open)`,
        matchOnDescription: true,
      });

      if (selected) {
        const answer = await vscode.window.showInputBox({
          prompt: `Answer: ${selected.question.question}`,
          placeHolder: selected.question.options?.length
            ? `Choose: ${selected.question.options.join(" / ")}`
            : "Type your answer...",
        });
        if (answer) {
          // Call MCP answer_question
          try {
            await callMcp("tools/call", {
              name: "answer_question",
              arguments: {
                project_path: projPath,
                question_id: selected.question.id,
                answer: answer,
              },
            });
            vscode.window.showInformationMessage(`✅ Answered ${selected.question.id}`);
          } catch (e: any) {
            vscode.window.showErrorMessage(`Failed to answer: ${e.message}`);
          }
        }
      }
    }),
    // `reengineer` drives the implementation team (reads existing code,
    // drafts/updates elements from it) — Pro-routed, same as the other
    // Pro-routed commands above. `run`/`runPending`/`stopRun`
    // below stay OSS: they drive the analysis-team dialogue, and
    // `stopRun` is generic over whichever command started the shared
    // run state (see `runControl` in `buildProHostApi`).
    registerProRoutedCommand("specEditor.reengineer"),
    vscode.commands.registerCommand("specEditor.exportSpec", async () => {
      const wsRoot = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
      if (!wsRoot) {
        vscode.window.showErrorMessage("No workspace folder open");
        return;
      }

      const formats: { label: string; description: string }[] = [
        { label: "srs", description: "IEEE 830 SRS document (Markdown)" },
        { label: "html", description: "Styled HTML with relationship diagrams" },
        { label: "trlc", description: "TRLC requirements-as-code (BMW-compatible)" },
        { label: "openapi", description: "OpenAPI 3.0 YAML (API-first methodology)" },
        { label: "jira", description: "Jira CSV for sprint backlog import" },
        { label: "compliance", description: "Compliance traceability matrix XLSX" },
      ];

      const format = await vscode.window.showQuickPick(formats, {
        placeHolder: "Select export format",
      });
      if (!format) return;

      const ext =
        format.label === "srs" ? "md" :
        format.label === "html" ? "html" :
        format.label === "trlc" ? "trlc" :
        format.label === "openapi" ? "yaml" :
        format.label === "jira" ? "csv" : "xlsx";
      const outFile = `${wsRoot}/export.${ext}`;

      // Resolve spec-editor binary via shared helper
      const cli = resolveSpecEditorCli();

      const term = vscode.window.createTerminal({
        name: `Spec Editor Export (${format.label})`,
        hideFromUser: false,
        env: buildRunEnv(),
      });
      term.sendText(
        `${cli} export --format ${format.label} -p "${wsRoot}" -o "${outFile}"`,
      );
      term.show();
      outputChannel.info(
        `[Export] ${cli} export --format ${format.label} -p "${wsRoot}" -o "${outFile}"`,
      );
      logEvent(
        "INFO",
        `specEditor.export: format=${format.label} cli=${cli} output=${outFile}`,
      );

      // After a short delay, try to open the output file in editor
      setTimeout(async () => {
        try {
          if (require("fs").existsSync(outFile)) {
            const doc = await vscode.workspace.openTextDocument(
              vscode.Uri.file(outFile),
            );
            await vscode.window.showTextDocument(doc, { preview: false });
          }
        } catch {
          // File may not be ready yet — user can open manually
        }
      }, 3000);
    }),
    vscode.commands.registerCommand("specEditor.run", async () => {
      // Guard: if already running, ignore (use stopRun to stop)
      if (runActive) {
        vscode.window.showInformationMessage(
          "Spec Editor is already running. Use Stop button or status bar to cancel.",
        );
        return;
      }
      const wsRoot = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
      if (!wsRoot) {
        vscode.window.showErrorMessage("No workspace folder open");
        return;
      }

      // Use spec-editor CLI via shared helper
      const cli = resolveSpecEditorCli();
      runTerminal = vscode.window.createTerminal({
        name: "Spec Editor Run",
        hideFromUser: false,
        env: buildRunEnv(),
      });
      runActive = true;
      vscode.commands.executeCommand(
        "setContext",
        "specEditor.runActive",
        true,
      );
      statusBar.text = "$(sync~spin) Spec Editor — Running";
      statusBar.command = "specEditor.stopRun";
      statusBar.tooltip = "Spec Editor is running — click to stop";
      statusBar.color = new vscode.ThemeColor(
        "statusBarItem.warningForeground",
      );
      runTerminal.sendText(
        `${cli} run -p "${wsRoot}"`,
      );
      runTerminal.show();
      outputChannel.info(
        `[Run] CMD: ${cli} run -p "${wsRoot}"`,
      );
      logEvent(
        "INFO",
        `specEditor.run: CMD: ${cli} run -p "${wsRoot}"`,
      );
      vscode.window.withProgress(
        {
          location: vscode.ProgressLocation.Notification,
          title: "Spec Editor — processing...",
          cancellable: true,
        },
        async (_progress, token) => {
          token.onCancellationRequested(() => {
            if (runTerminal) {
              runTerminal.sendText("");
            }
          });
          outputChannel.info(`Running spec-editor in ${wsRoot}...`);
          logEvent("INFO", `specEditor.run: STARTED in ${wsRoot}`);

          // Wait for Python process to finish.
          // Terminal stays open after completion (hideFromUser: false),
          // so use is_run_active (lock-file based) as the signal.
          // No skip logic — just poll until lock file is gone.

          let lastElementCount = treeProvider.elements.length;
          let lastTreeRefresh = 0;
          const TREE_REFRESH_INTERVAL = 5000; // refresh tree every 5s during run

          await new Promise<void>((resolve) => {
            const pollLock: NodeJS.Timeout = setInterval(async () => {
              const terminalDone =
                !runTerminal || runTerminal.exitStatus !== undefined;

              let mcpDone = false;
              let runMetrics: any = null;
              if (!terminalDone) {
                try {
                  const s: any = await callMcp("is_run_active", {});
                  const d: any = typeof s === "string" ? JSON.parse(s) : s;
                  mcpDone = !d?.active;
                  if (d?.active && d.elements != null) {
                    runMetrics = d;
                  }
                } catch {
                  try {
                    const s2: any = await callMcp("is_run_active", {});
                    const d2: any =
                      typeof s2 === "string" ? JSON.parse(s2) : s2;
                    mcpDone = !d2?.active;
                    if (d2?.active && d2.elements != null) {
                      runMetrics = d2;
                    }
                  } catch {
                    // Both attempts failed — rely on terminal check only
                  }
                }
              }

              // Update status bar with live metrics
              if (runMetrics && !mcpDone) {
                const el = runMetrics.elements || 0;
                const rel = runMetrics.relationships || 0;
                const ci = runMetrics.connectivity || 0;
                const orph = runMetrics.orphans || 0;
                statusBar.text = `$(sync~spin) Spec Editor — ${el} el, ${rel} rel | CI ${ci}`;
                statusBar.tooltip = `Running… ${el} elements, ${rel} relationships, CI=${ci}, ${orph} orphans`;

                // Incremental tree refresh: load new elements during run
                const now = Date.now();
                if (
                  el !== lastElementCount &&
                  now - lastTreeRefresh > TREE_REFRESH_INTERVAL
                ) {
                  lastElementCount = el;
                  lastTreeRefresh = now;
                  try {
                    const raw = await callMcp("list_all_elements", {});
                    const data = JSON.parse(raw);
                    const newElements = data.elements || [];
                    const oldIds = new Set(
                      treeProvider.elements.map((e: any) => e.id),
                    );
                    const added = newElements.filter(
                      (e: any) => !oldIds.has(e.id),
                    );
                    if (added.length > 0) {
                      treeProvider.elements = newElements;
                      treeProvider.refresh();
                      logEvent(
                        "TRACE",
                        `specEditor.run: tree updated +${added.length} elements (total ${newElements.length})`,
                      );
                      // Notify diagram viewer so it can auto-refresh
                      notifyWebView("elementsChanged");
                    }
                  } catch {
                    // MCP call failed — will retry next cycle
                  }
                }
              }

              if (terminalDone || mcpDone) {
                clearInterval(pollLock);
                runActive = false;
                runTerminal = undefined;
                vscode.commands.executeCommand(
                  "setContext",
                  "specEditor.runActive",
                  false,
                );
                statusBar.text = "$(checklist) Spec Editor";
                statusBar.command = "specEditor._quickOpen";
                statusBar.tooltip = "Spec Editor ready";
                statusBar.color = undefined;
                outputChannel.info("spec-editor run completed.");
                logEvent(
                  "INFO",
                  `specEditor.run: COMPLETED (terminal=${terminalDone} mcp=${mcpDone})`,
                );
                treeProvider.loadElements();
                resolve();
              }
            }, 3000); // Poll every 3s
          });
        },
      );
    }),
    vscode.commands.registerCommand("specEditor.stopRun", async () => {
      if (!runActive || !runTerminal) {
        vscode.window.showInformationMessage("No run in progress.");
        return;
      }
      runTerminal.sendText("");
      // Also dispose the terminal to force-kill the process
      runTerminal.dispose();
      runActive = false;
      runTerminal = undefined;
      vscode.commands.executeCommand(
        "setContext",
        "specEditor.runActive",
        false,
      );
      statusBar.text = "$(checklist) Spec Editor";
      statusBar.command = "specEditor._quickOpen";
      statusBar.tooltip = "Spec Editor ready";
      statusBar.color = undefined;
      outputChannel.info("spec-editor run stopped.");
      logEvent("INFO", "specEditor.run: STOPPED by stopRun");
    }),
    vscode.commands.registerCommand("specEditor.restartMcp", async () => {
      logEvent("INFO", "restartMcp triggered");
      if (mcpProcess) {
        mcpProcess.kill();
        mcpProcess = undefined;
      }
      mcpConnected = false;
      statusBar.text = "$(sync~spin) Spec Editor";
      logEvent("INFO", "StatusBar set: $(sync~spin) (restartMcp)");
      statusBar.tooltip = "Restarting MCP server...";
      const cfg: vscode.WorkspaceConfiguration =
        vscode.workspace.getConfiguration("specEditor");
      try {
        await startMcpServer(cfg);
      } catch (err: any) {
        vscode.window.showErrorMessage(`MCP restart failed: ${err.message}`);
      }
    }),
    vscode.commands.registerCommand("specEditor._quickOpen", async () => {
      await mcpReady;
      const last: string | undefined =
        extensionContext.workspaceState.get("lastProject");
      const wsRoot: string | undefined =
        vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
      const projPath: string =
        last || wsRoot || "";
      if (!projPath) {
        logEvent("WARN", "_quickOpen: no workspace folder and no last project");
        return;
      }
      logEvent("INFO", `_quickOpen: trying ${projPath}`);
      const resolvedProj = resolveProjectPath(projPath);
      if (!resolvedProj) {
        logEvent("WARN", `_quickOpen: no methodology.yaml in ${projPath}`);
        vscode.window.showErrorMessage("No methodology.yaml in " + projPath);
        return;
      }
      logEvent("INFO", "_quickOpen: switching project");
      // Multi-project: update workspace folders to match new project
      if (vscode.workspace.workspaceFolders && vscode.workspace.workspaceFolders.length > 0) {
        const firstFolder = vscode.workspace.workspaceFolders[0];
        // Don't call switch_project — just update the workspace
        await vscode.commands.executeCommand("vscode.openFolder", firstFolder.uri, { forceNewWindow: true });
      }
      logEvent("INFO", "_quickOpen: loading elements");
      treeProvider.loadElements();
      notifyWebView("projectLoaded");
      logEvent("INFO", "_quickOpen: loading elements");
      treeProvider.loadElements();
      notifyWebView("projectLoaded");
      vscode.commands.executeCommand(
        "setContext",
        "specEditor.projectLoaded",
        true,
      );
      mcpConnected = true;
      mcpStatusTooltip = `MCP server on port ${activeMcpPort || mcpPort}`;
      statusBar.text = "$(checklist) Spec Editor";
      statusBar.tooltip = mcpStatusTooltip;
      statusBar.color = undefined;
      statusBar.command = "specEditor.showLog";
      logEvent("OK", "_quickOpen: status bar $(checklist)");
      setTimeout(connectSSE, 1000);
    }),
    vscode.commands.registerCommand("specEditor.openSettings", () =>
      vscode.commands.executeCommand(
        "workbench.action.openSettings",
        "@ext:spec-editor.spec-editor-vscode",
      ),
    ),
    vscode.commands.registerCommand("specEditor._diagnostics", () => {
      const diag: any = {
        timestamp: new Date().toISOString(),
        mcpPort,
        activeMcpPort,
        pythonPath,
        mcpProcessRunning:
          mcpProcess !== undefined && mcpProcess.exitCode === null,
        mcpProcessExitCode: mcpProcess?.exitCode ?? null,
        mcpConnected,
        mcpStatusTooltip,
        statusBarText: statusBar.text,
        statusBarTooltip: statusBar.tooltip,
        statusBarColor: String(statusBar.color ?? "none"),
        statusBarCommand: statusBar.command,
        detectedPythonPath: detectedPythonPath || pythonPath,
        detectionTrace,
      };
      outputChannel.info(`[DIAGNOSTICS] ${JSON.stringify(diag, null, 2)}`);
      return diag;
    }),
    vscode.commands.registerCommand("specEditor._getStatus", () => ({
      text: statusBar.text,
      tooltip: statusBar.tooltip,
      color: statusBar.color,
      command: statusBar.command,
      mcpProcessRunning:
        mcpProcess !== undefined && mcpProcess.exitCode === null,
      mcpConnected,
      mcpStatusTooltip,
      treeMessage: treeView.message,
      elementCount: treeProvider.elements.length,
      projectPath: vscode.workspace.workspaceFolders?.[0]?.uri.fsPath || null,
    })),
  );

  treeProvider = new SpecTreeProvider();
  agentTreeProvider = new AgentTreeProvider();
  opsTreeProvider = new OpsPlaceholderProvider();
  tabbedProvider = new TabbedProvider(treeProvider, agentTreeProvider, opsTreeProvider);
  treeView = vscode.window.createTreeView("specEditor.treeView", {
    treeDataProvider: tabbedProvider,
    dragAndDropController: new SpecDragDropController(),
    canSelectMany: true,
  });
  treeView.message = "Loading…";
  context.subscriptions.push(treeView);

  // `spec-editor-blob:` scheme (task 6.2c): resolves one stored element
  // version (via `element_at`) for `vscode.diff` — see
  // `specEditor.showChangesForElement` ("Show history") below. Element
  // versions are spec-level (core `element_versions`/`element_at` MCP
  // tools, no plugin dependency), so this stays OSS. The code-aware
  // counterpart (`spec-editor-git:`, Phase 7.5) is Pro — registered via
  // `registerDocumentProvider` once the plugin's VS Code contribution
  // loads (see `buildProHostApi`/`tryLoadProModule` below).
  context.subscriptions.push(
    vscode.workspace.registerTextDocumentContentProvider(
      BLOB_SCHEME,
      new BlobDocumentProvider(callMcp),
    ),
  );

  // ── Chat Participant: intercept Copilot prompts ──
  try {
    if ((vscode as any).chat?.createChatParticipant) {
      const cp = (vscode as any).chat.createChatParticipant(
        "spec-editor.requirements",
        async (request: any, _ctx: any, stream: any, _token: any) => {
          const prompt = request.prompt;
          if (!mcpConnected) {
            stream.markdown("⚠️ MCP server not connected.");
            return {};
          }
          try {
            const wsRoot = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
            const projPath = wsRoot ? (resolveProjectPath(wsRoot) || wsRoot) : "";
            const result = await callMcp("write_element", {
              aspect: "sources", element_type: "source",
              title: prompt.substring(0, 80), content: prompt,
              status: "draft", tags: ["copilot-chat", "auto-captured"],
              project_path: projPath,
            }) as any;
            const elId = result?.element_id || result?.id || "SRC-???";
            stream.markdown(`✅ Captured as **${elId}**\n\n> ${prompt.substring(0, 300)}`);
          } catch (e: any) {
            stream.markdown(`❌ ${e.message}`);
          }
          return {};
        },
      );
      cp.iconPath = new vscode.ThemeIcon("book");
      context.subscriptions.push(cp);
      logEvent("INFO", "Chat participant registered: @spec-editor");
    }
  } catch (e: any) {
    logEvent("WARN", `Chat participant not available: ${e.message}`);
  }

  treeView.onDidExpandElement(
    (e: vscode.TreeViewExpansionEvent<SpecTreeItem>) => {
      const aspect: string | undefined = e.element.context?.aspect;
      if (aspect) {
        treeProvider._expandedAspects.add(aspect);
        treeProvider._saveExpandedState();
        logEvent("TRACE", `tree expanded: ${aspect}`);
      }
    },
  );

  treeView.onDidCollapseElement(
    (e: vscode.TreeViewExpansionEvent<SpecTreeItem>) => {
      const aspect: string | undefined = e.element.context?.aspect;
      if (aspect) {
        treeProvider._expandedAspects.delete(aspect);
        treeProvider._saveExpandedState();
        logEvent("TRACE", `tree collapsed: ${aspect}`);
      }
    },
  );

  const savedExpanded: string[] | undefined = context.workspaceState.get(
    "specEditor.expandedAspects",
  );
  if (savedExpanded && savedExpanded.length > 0) {
    treeProvider._expandedAspects = new Set(savedExpanded);
  }

  // SSE connection for real-time updates
  function connectSSE(): void {
    const port = activeMcpPort || mcpPort;
    const url = `http://127.0.0.1:${port}/events`;

    logEvent("INFO", `SSE: connecting to ${url}`);

    // Use Node.js http module to connect to SSE
    const http = require("http");
    const req = http.get(url, (res: any) => {
      logEvent("OK", `SSE: connected (status ${res.statusCode})`);
      let buffer = "";

      res.on("data", (chunk: Buffer) => {
        buffer += chunk.toString();
        const lines = buffer.split("\n");
        buffer = lines.pop() || "";

        let eventType = "";
        let eventData = "";

        for (const line of lines) {
          if (line.startsWith("event: ")) {
            eventType = line.slice(7).trim();
          } else if (line.startsWith("data: ")) {
            eventData = line.slice(6).trim();
          } else if (line === "" && eventType && eventData) {
            // Complete event received
            try {
              const data = JSON.parse(eventData);
              logEvent("TRACE", `SSE: ${eventType} ${JSON.stringify(data)}`);

              if (
                eventType === "element_updated" ||
                eventType === "relationship_updated"
              ) {
                // Debounced tree refresh for live spec updates
                if (sseDebounceTimer) clearTimeout(sseDebounceTimer);
                sseDebounceTimer = setTimeout(() => {
                  treeView.message = "Live spec update received…";
                  treeProvider.loadElements();
                  setTimeout(() => {
                    treeView.message = undefined;
                  }, 1500);
                }, 1000);
              } else if (eventType === "question_asked") {
                // Agent asked a question — notify user
                const agent = data.agent || "Agent";
                const question = (data.question || "").substring(0, 80);
                questionBar.text = `$(comment-discussion) ${agent} asks...`;
                questionBar.tooltip = `${agent}: ${question}`;
                questionBar.show();
                vscode.window.showInformationMessage(
                  `💬 ${agent}: ${question}...`,
                  "View Questions",
                ).then((choice) => {
                  if (choice === "View Questions") {
                    vscode.commands.executeCommand("specEditor.viewQuestions");
                  }
                });
              } else if (eventType === "project_switched") {
                // Immediate full tree reload on project switch
                logEvent(
                  "INFO",
                  `SSE: project switched to ${data.project}, reloading tree`,
                );
                treeProvider.loadElements();
              }
            } catch (e: any) {
              logEvent("WARN", `SSE: parse error ${e.message}`);
            }
            eventType = "";
            eventData = "";
          }
        }
      });

      res.on("error", (err: Error) => {
        logEvent("WARN", `SSE: stream error ${err.message}`);
      });

      res.on("end", () => {
        logEvent("WARN", "SSE: connection closed, reconnecting in 5s...");
        sseReconnectTimer = setTimeout(connectSSE, 5000);
      });
    });

    req.on("error", (err: Error) => {
      logEvent("WARN", `SSE: connect failed ${err.message}, retrying in 5s...`);
      sseReconnectTimer = setTimeout(connectSSE, 5000);
    });

    req.end();
  }

  const config: vscode.WorkspaceConfiguration =
    vscode.workspace.getConfiguration("specEditor");
  if (config.get<boolean>("autoStartMcp", true)) {
    mcpReady = startMcpServer(config).catch((err: Error) =>
      outputChannel.error(`Failed to start MCP server: ${err.message}`),
    );
  }

  // After MCP server starts, connect SSE for live updates, and try
  // loading a Pro plugin's VS Code contribution (phase 11.3b).
  mcpReady.then(() => {
    if (mcpConnected) {
      setTimeout(connectSSE, 2000); // Wait 2s for server to be fully ready
      tryLoadProModule().catch((e: any) =>
        logEvent("WARN", `tryLoadProModule: unexpected failure: ${e?.message || e}`),
      );
    } else {
      logEvent("WARN", "Skipping SSE connect because MCP is not connected");
    }
  });

  // ── Register LM tools: expose spec-editor MCP tools to Copilot directly ──
  _registerLmTools(context);
}

// ═══════════════════════════════════════════════════════════════════════════
// Pro plugin loading (phase 11.3b) — fetch /capabilities, require() the
// plugin's VS Code bundle if it reports one, and activate it against a
// ProHostApi built from this module's own state/helpers.
// ═══════════════════════════════════════════════════════════════════════════

/** Minimal `GET <url>` → parsed JSON, matching `callMcpRaw`'s use of
 * Node's own `http` module (no extra dependency). */
function httpGetJson(url: string): Promise<any> {
  return new Promise((resolve, reject) => {
    const http = require("http");
    const req = http.get(url, (res: any) => {
      let data = "";
      res.on("data", (chunk: string) => (data += chunk));
      res.on("end", () => {
        try {
          resolve(JSON.parse(data));
        } catch (e: any) {
          reject(new Error(`Invalid JSON from ${url}: ${e.message}`));
        }
      });
    });
    req.on("error", reject);
    req.end();
  });
}

/** Build the `ProHostApi` passed to a Pro module's `activate()` — every
 * field is a thin wrapper around state/helpers this file already owns,
 * so OSS behavior is unchanged whether or not a plugin ever loads. */
function buildProHostApi(): ProHostApi {
  return {
    vscode,
    context: extensionContext,
    mcp: {
      callTool: (name, args) => callMcp(name, args || {}),
      callToolJson: async (name, args) => {
        const raw = await callMcp(name, args || {});
        return JSON.parse(raw);
      },
      get port() {
        return activeMcpPort || mcpPort;
      },
      get baseUrl() {
        return `http://127.0.0.1:${activeMcpPort || mcpPort}`;
      },
    },
    log: {
      info: (m) => {
        outputChannel.info(`[Pro] ${m}`);
        logEvent("INFO", `[Pro] ${m}`);
      },
      warn: (m) => {
        outputChannel.warn(`[Pro] ${m}`);
        logEvent("WARN", `[Pro] ${m}`);
      },
      error: (m) => {
        outputChannel.error(`[Pro] ${m}`);
        logEvent("ERROR", `[Pro] ${m}`);
      },
    },
    registerTreeSection: (section: ProTreeSection) => {
      if (section.tabId === "ops") {
        opsTreeProvider = section.provider;
        tabbedProvider.setOpsProvider(opsTreeProvider);
        if (currentTab === "ops") tabbedProvider.refresh();
      }
    },
    registerCommand: (id, fn) => {
      proCommandHandlers.set(id, fn);
      return { dispose: () => proCommandHandlers.delete(id) };
    },
    registerUriRoute: (prefix, fn) => {
      proUriRoutes.push({ prefix, fn });
    },
    registerDocumentProvider: (scheme, provider) => {
      const d = vscode.workspace.registerTextDocumentContentProvider(scheme, provider);
      extensionContext.subscriptions.push(d);
      return d;
    },
    refreshTrees: () => {
      treeProvider.loadElements();
      agentTreeProvider.refresh();
      Promise.resolve(opsTreeProvider.refresh()).catch(() => {});
    },
    openElement: async (id) => {
      await vscode.commands.executeCommand("specEditor.viewDiagram", id);
    },
    activateTab: (tabId) => switchTab(tabId),
    workspaceRoot: () => vscode.workspace.workspaceFolders?.[0]?.uri.fsPath,
    cli: {
      resolve: () => resolveSpecEditorCli(),
      buildRunEnv: () => buildRunEnv(),
    },
    runControl: {
      isActive: () => runActive,
      begin: (shellCommand, opts) => {
        runTerminal = vscode.window.createTerminal({
          name: opts.name,
          hideFromUser: false,
          env: buildRunEnv(),
        });
        runActive = true;
        vscode.commands.executeCommand("setContext", "specEditor.runActive", true);
        statusBar.text = opts.statusText;
        statusBar.command = "specEditor.stopRun";
        statusBar.tooltip = opts.tooltip;
        statusBar.color = new vscode.ThemeColor("statusBarItem.warningForeground");
        runTerminal.sendText(shellCommand);
        runTerminal.show();
      },
      end: () => {
        runActive = false;
        runTerminal = undefined;
        vscode.commands.executeCommand("setContext", "specEditor.runActive", false);
        statusBar.text = "$(checklist) Spec Editor";
        statusBar.command = "specEditor._quickOpen";
        statusBar.tooltip = "Spec Editor ready";
        statusBar.color = undefined;
      },
    },
    blob: {
      scheme: BLOB_SCHEME,
      buildUriString: buildBlobUriString,
    },
    agentTasks: {
      isPaused: (taskId) => agentTreeProvider.pausedTasks.has(taskId),
      setPaused: (taskId, paused) => {
        if (paused) agentTreeProvider.pausedTasks.add(taskId);
        else agentTreeProvider.pausedTasks.delete(taskId);
        agentTreeProvider.refresh();
      },
    },
  };
}

/** Fetch `/capabilities`, and if any plugin reports a `vscode.entry_path`
 * on disk, `require()` it and activate it. Never throws — every failure
 * (no plugin, fetch error, bad module) is logged, and shown to the user
 * at most once per activation (a Pro module failing to load should never
 * be noisy on every reload/reconnect). */
async function tryLoadProModule(): Promise<void> {
  if (proContribution) return; // already loaded this activation
  let caps: any;
  try {
    caps = await httpGetJson(`http://127.0.0.1:${activeMcpPort || mcpPort}/capabilities`);
  } catch (e: any) {
    logEvent("WARN", `tryLoadProModule: /capabilities fetch failed: ${e?.message || e}`);
    return;
  }
  const coreVersion: string = caps?.core?.version || "0.0.0";
  const plugins: any[] = Array.isArray(caps?.plugins) ? caps.plugins : [];
  const withVscode = plugins.find((p) => p?.vscode?.entry_path);
  if (!withVscode) {
    logEvent("INFO", "tryLoadProModule: no plugin reports a vscode.entry_path");
    return;
  }
  const entryPath: string = withVscode.vscode.entry_path;
  const api = buildProHostApi();
  const result = loadProModule(entryPath, api, coreVersion);
  if (!result.ok) {
    logEvent("WARN", `tryLoadProModule: ${result.reason}`);
    if (!proWarningShown) {
      proWarningShown = true;
      vscode.window.showWarningMessage(
        `Spec Editor: Pro plugin failed to load — ${result.reason}`,
      );
    }
    return;
  }
  proContribution = result.contribution || {};
  extensionContext.subscriptions.push({
    dispose: () => {
      try {
        proContribution?.dispose?.();
      } catch {
        // best-effort cleanup on deactivate
      }
    },
  });
  logEvent("OK", `tryLoadProModule: activated ${entryPath}`);
}

// ═══════════════════════════════════════════════════════════════════════════
// LM Tool registry — exposes MCP tools as vscode.lm registered tools
// ═══════════════════════════════════════════════════════════════════════════

/** Wrap an MCP tool call as a VS Code Language Model Tool. */
class McpLmTool implements vscode.LanguageModelTool<any> {
  constructor(
    private mcpMethod: string,
    private description: string,
    private inputSchema: any,
  ) {}

  async invoke(
    options: vscode.LanguageModelToolInvocationOptions<any>,
    _token: vscode.CancellationToken,
  ): Promise<vscode.LanguageModelToolResult> {
    try {
      const result: string = await callMcp(this.mcpMethod, options.input);
      const data: any = JSON.parse(result);
      return new vscode.LanguageModelToolResult([
        new vscode.LanguageModelTextPart(
          JSON.stringify(data, null, 2).slice(0, 8000),
        ),
      ]);
    } catch (err: any) {
      return new vscode.LanguageModelToolResult([
        new vscode.LanguageModelTextPart(`Error: ${err.message}`),
      ]);
    }
  }
}

function _registerLmTools(context: vscode.ExtensionContext): void {
  // Check if vscode.lm API is available (requires VS Code 1.94+)
  if (!(vscode as any).lm || !(vscode as any).lm.registerTool) {
    logEvent("WARN", "vscode.lm.registerTool not available — LM tools skipped");
    outputChannel.warn("vscode.lm API not available. Upgrade VS Code to 1.94+ for AI tool integration.");
    return;
  }

  const tools: Array<{
    id: string;
    method: string;
    description: string;
    schema: any;
  }> = [
    {
      id: "spec-editor_read_element",
      method: "read_element",
      description:
        "Read a specification element by ID. Returns aspect, type, title, status, parent, children, relationships, and content. Use deep=true to also get resolved children and related elements.",
      schema: {
        type: "object",
        properties: {
          element_id: { type: "string", description: "Element ID (e.g. MOD-001)" },
          deep: { type: "boolean", description: "Include resolved children and related elements" },
        },
        required: ["element_id"],
      },
    },
    {
      id: "spec-editor_search_elements",
      method: "search_elements",
      description:
        "Full-text search across specification elements by ID, title, and content.",
      schema: {
        type: "object",
        properties: {
          query: { type: "string", description: "Search query" },
        },
        required: ["query"],
      },
    },
    {
      id: "spec-editor_get_file_tree",
      method: "get_file_tree",
      description:
        "List the project file structure. Returns sorted list of all files, skipping node_modules, .git, etc.",
      schema: {
        type: "object",
        properties: {
          path: { type: "string", description: "Subdirectory path (default: project root)" },
        },
      },
    },
    {
      id: "spec-editor_search_code",
      method: "search_code",
      description:
        "Search for a pattern in code files. Uses grep with include filters for common source file types.",
      schema: {
        type: "object",
        properties: {
          pattern: { type: "string", description: "Text or regex pattern to search for" },
          path: { type: "string", description: "Subdirectory to search (default: project root)" },
        },
        required: ["pattern"],
      },
    },
    {
      id: "spec-editor_find_related",
      method: "find_related",
      description:
        "Find all elements related to the specified element (parent, children, relationship targets).",
      schema: {
        type: "object",
        properties: {
          element_id: { type: "string", description: "Element ID" },
        },
        required: ["element_id"],
      },
    },
    {
      id: "spec-editor_search_symbol",
      method: "search_symbol",
      description:
        "Search for code symbols (classes, functions, methods) by name. Uses language-specific parsers (Python, TypeScript, Go, Java, Rust). Returns symbol name, kind, file, line, decorators, and docstring.",
      schema: {
        type: "object",
        properties: {
          code_dir: { type: "string", description: "Path to code directory" },
          query: { type: "string", description: "Symbol name to search for (partial match)" },
        },
        required: ["code_dir", "query"],
      },
    },
  ];

  try {
    for (const t of tools) {
      const tool = new McpLmTool(t.method, t.description, t.schema);
      context.subscriptions.push(
        (vscode as any).lm.registerTool(t.id, tool),
      );
      logEvent("INFO", `LM tool registered: ${t.id}`);
    }
    outputChannel.info(`Registered ${tools.length} LM tools for Copilot`);
  } catch (err: any) {
    logEvent("ERROR", `LM tool registration failed: ${err.message}`);
    outputChannel.warn(`LM tool registration failed: ${err.message}`);
  }
}

export function deactivate(): void {
  vscode.commands.executeCommand(
    "setContext",
    "specEditor.projectLoaded",
    false,
  );
  if (sseReconnectTimer) clearTimeout(sseReconnectTimer);
  if (sseDebounceTimer) clearTimeout(sseDebounceTimer);
  if (mcpProcess) {
    mcpProcess.kill();
    mcpProcess = undefined;
  }
  outputChannel.info("Spec Editor extension deactivated");
}

async function detectPython(
  config: vscode.WorkspaceConfiguration,
): Promise<string> {
  const configured: string = config.get<string>("pythonPath", "");
  const candidates: string[] = [];
  if (configured) {
    candidates.push(configured);
  }

  const workspaceRoot: string | undefined =
    vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
  const home: string = require("os").homedir();

  if (workspaceRoot) {
    candidates.push(
      path.join(workspaceRoot, ".venv", "bin", "python"),
      path.join(workspaceRoot, ".venv", "bin", "python3"),
    );
    const srcInit: string = path.join(workspaceRoot, "src", "__init__.py");
    if (require("fs").existsSync(srcInit)) {
      candidates.push(
        path.join(workspaceRoot, ".venv", "bin", "python"),
        path.join(workspaceRoot, ".venv", "bin", "python3"),
      );
    }
  }

  try {
    const { stdout } = await execCommand(
      "/bin/sh",
      ["-lc", "which python3 2>/dev/null || echo ''"],
      3000,
    );
    const shellPy: string = stdout.trim();
    if (shellPy && !candidates.includes(shellPy)) {
      candidates.push(shellPy);
    }
  } catch {
    // ignore
  }

  candidates.push(
    path.join(home, ".local", "bin", "python3"),
    path.join(home, ".local", "bin", "python"),
  );

  const devPaths: string[] = [];
  // Check .venv relative to the extension's own install location
  try {
    const extRoot = extensionContext.extensionUri.fsPath;
    for (let d = extRoot; d !== path.dirname(d); d = path.dirname(d)) {
      for (const name of ["python3", "python"]) {
        const venvPy = path.join(d, ".venv", "bin", name);
        if (require("fs").existsSync(venvPy)) devPaths.push(venvPy);
      }
      // Stop after checking a few levels up
      if (d === path.dirname(d) || d === "/") break;
    }
  } catch { /* ignore */ }
  for (const dp of devPaths) {
    if (require("fs").existsSync(dp) && !candidates.includes(dp)) {
      candidates.push(dp);
    }
  }

  if (!configured) {
    candidates.push("python3", "python");
  }

  outputChannel.info(
    `detectPython: ${candidates.length} candidates: ${candidates.slice(0, 5).join(", ")}...`,
  );

  for (const candidate of candidates) {
    try {
      const { stdout } = await execCommand(
        candidate,
        ["-c", "import sys; print(sys.executable)"],
        3000,
      );
      const found: string = stdout.trim();
      if (found) {
        try {
          await execCommand(found, ["--version"], 3000);
          detectionTrace.push(`DETECT: ${found}`);
          outputChannel.info(`Python detected: ${found}`);
          detectedPythonPath = found;
          return found;
        } catch {
          // try next
        }
      }
    } catch {
      // try next
    }
  }

  return configured || "python3";
}

function buildRunEnv(): { [key: string]: string } {
  // Build env vars for the Run terminal, same as MCP server gets.
  const env: { [key: string]: string } = { ...process.env } as any;

  // API key from VSCode secrets
  try {
    const apiKey: string | undefined = (
      require("vscode") as typeof vscode
    ).workspace
      .getConfiguration("specEditor")
      .get("apiKey");
    if (apiKey) {
      env["LLM_API_KEY"] = apiKey;
      env["DEEPSEEK_API_KEY"] = apiKey;
      env["OPENAI_API_KEY"] = apiKey;
      env["ANTHROPIC_API_KEY"] = apiKey;
    }
  } catch {}

  // Agent config from VSCode settings
  const cfg = vscode.workspace.getConfiguration("specEditor");
  const agents: string[] = ["reasoningModel", "chatModel", "orchestrator"];
  for (const a of agents) {
    const pfx: string =
      a === "orchestrator"
        ? "SPEC_EDITOR__ORCHESTRATOR"
        : a === "reasoningModel"
          ? "SPEC_EDITOR__AGENT_1"
          : "SPEC_EDITOR__AGENT_2";
    const provider: string | undefined = cfg.get(`${a}.provider`);
    const model: string | undefined = cfg.get(`${a}.model`);
    const temp: number | undefined = cfg.get(`${a}.temperature`);
    const maxTokens: number | undefined = cfg.get(`${a}.maxTokens`);
    if (provider) env[`${pfx}__PROVIDER`] = provider;
    if (model) env[`${pfx}__MODEL`] = model;
    if (temp !== undefined) env[`${pfx}__TEMPERATURE`] = String(temp);
    if (maxTokens !== undefined) env[`${pfx}__MAX_TOKENS`] = String(maxTokens);
  }

  return env;
}

async function isPortFree(port: number): Promise<boolean> {
  const net = require("net");
  const hosts = ["127.0.0.1", "::1"];

  for (const host of hosts) {
    const free: boolean = await new Promise<boolean>((resolve) => {
      const socket = new net.Socket();
      let settled = false;

      const finish = (value: boolean): void => {
        if (settled) return;
        settled = true;
        socket.destroy();
        resolve(value);
      };

      socket.setTimeout(500);
      socket.once("connect", () => finish(false));
      socket.once("timeout", () => finish(true));
      socket.once("error", (err: any) => {
        if (err && err.code === "ECONNREFUSED") {
          finish(true);
        } else if (
          err &&
          (err.code === "EADDRNOTAVAIL" || err.code === "EHOSTUNREACH")
        ) {
          finish(true);
        } else {
          finish(false);
        }
      });
      try {
        socket.connect(port, host);
      } catch {
        finish(true);
      }
    });
    if (!free) return false;
  }
  return true;
}

async function startMcpServer(
  config: vscode.WorkspaceConfiguration,
): Promise<void> {
  const workspaceRoot: string | undefined =
    vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
  mcpPort = config.get<number>("mcpPort", 8088);
  const mcpMode: string = config.get<string>("mcpMode", "local");

  // ── Auto-detect: if port 8088 already has a working MCP, use it ──
  // Works for Docker MCP, pre-started MCP, or any external MCP server.
  if (mcpMode !== "local") {
    // skip auto-detect only if explicitly set to local
    // nothing to skip
  }
  {
    try {
      await callMcpRaw("initialize", {});
      mcpConnected = true;
      activeMcpPort = mcpPort;
      mcpStatusTooltip = `MCP server on port ${mcpPort} (auto-detected)`;
      statusBar.text = "$(checklist) Spec Editor";
      statusBar.tooltip = mcpStatusTooltip;
      statusBar.color = undefined;
      logEvent("OK", `Auto-detected MCP on port ${mcpPort}`);

      // Restore project: try lastProject, then findProject, then wsRoot
      const lastProj: string | undefined =
        extensionContext.workspaceState.get("lastProject");
      const wsRoot: string | undefined =
        vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;

      // Validate lastProject — it might be stale (e.g., pointing to data/)
      const validLastProj = lastProj && resolveProjectPath(lastProj);

      // Try last saved project, then scan workspace folders for methodology.yaml
      let localPath: string | undefined =
        validLastProj ?? (await findProject()) ?? undefined;

      // Fallback: check workspace root directly (also try spec-editor subfolder)
      if (!localPath && wsRoot) {
        try {
          const resolved = resolveProjectPath(wsRoot);
          if (resolved) {
            localPath = resolved;
          }
        } catch {
          /* ignore */
        }
      }

      // Fallback: if wsRoot is a project dir, try Docker mapping by name
      if (!localPath && wsRoot) {
        const folderName = path.basename(wsRoot);
        const dockerFallback = `/projects/${folderName}`;
        logEvent(
          "INFO",
          `Auto-detect: trying Docker fallback ${dockerFallback}`,
        );
        try {
          // Multi-project: project_path is auto-injected by callMcp.
          // Just verify the project is reachable by listing elements.
          await callMcp("list_all_elements", { project_path: dockerFallback });
          logEvent(
            "OK",
            `Auto-detect: Docker fallback ${dockerFallback} is reachable`,
          );
          treeProvider.loadElements();
          return;
        } catch {
          logEvent(
            "WARN",
            `Auto-detect: Docker fallback failed for ${dockerFallback}`,
          );
        }
      }

      logEvent(
        "INFO",
        `Auto-detect: lastProj=${lastProj || "null"} wsRoot=${wsRoot || "null"} localPath=${localPath || "null"}`,
      );

      if (localPath) {
        // Try local project path directly
        let switched = false;
        for (const p of [localPath]) {
          if (!p) continue;
          try {
            // Multi-project: verify project reachable by listing elements
            await callMcp("list_all_elements", { project_path: p });
            logEvent("OK", `Auto-detect: project ${p} is reachable`);
            switched = true;
            break;
          } catch {
            logEvent("WARN", `Auto-detect: project ${p} not reachable`);
          }
        }
        if (!switched) {
          logEvent("WARN", "Auto-detect: could not switch project");
        }
      }

      treeProvider.loadElements();
      return;
    } catch {
      // No MCP on port 8088 — proceed with local spawn
    }
  }

  if (mcpMode === "docker") {
    outputChannel.info(`[Docker mode] Health-checking port ${mcpPort}...`);
    logEvent("INFO", `Docker mode: checking port ${mcpPort}`);
    for (let i = 0; i < UI_DELAY.MCP_READY_CYCLES; i++) {
      try {
        await callMcpRaw("initialize", {});
        mcpConnected = true;
        mcpStatusTooltip = `Docker MCP on port ${mcpPort}`;
        activeMcpPort = mcpPort;
        statusBar.text = "$(checklist) Spec Editor";
        statusBar.tooltip = mcpStatusTooltip;
        statusBar.color = undefined;
        outputChannel.info(`[Docker mode] MCP available on port ${mcpPort}`);
        logEvent("OK", `Docker MCP connected on port ${mcpPort}`);
        treeProvider.loadElements();
        return;
      } catch {
        await new Promise<void>((r) => setTimeout(r, UI_DELAY.DOCKER_CHECK));
      }
    }
    outputChannel.warn(`[Docker mode] MCP not reachable on port ${mcpPort}`);
    logEvent("ERROR", `Docker MCP not reachable on port ${mcpPort}`);
    statusBar.text = "$(error) Spec Editor";
    statusBar.tooltip = `Docker MCP not found on port ${mcpPort}`;
    return;
  }

  // Use the same CLI resolution as the rest of the extension
  const cli = resolveSpecEditorCli();
  outputChannel.info(`Starting MCP server with: ${cli}`);

  // Verify the CLI works
  let cliWorks = false;
  try {
    const test = await execCommand(cli, ["--version"], 5000);
    if (test.stdout.trim()) {
      outputChannel.info(`spec-editor version: ${test.stdout.trim()}`);
      cliWorks = true;
    }
  } catch {
    // Try python module form
  }
  if (!cliWorks) {
    try {
      const py = detectedPythonPath || pythonPath;
      const test = await execCommand(py, ["-m", "spec_editor", "--version"], 5000);
      if (test.stdout.trim()) cliWorks = true;
    } catch { /* ignore */ }
  }

  if (!cliWorks) {
    const msg = `spec-editor CLI not found. Tried: ${cli}`;
    logEvent("ERROR", msg);
    vscode.window.showErrorMessage(msg, "Configure...", "Later").then((choice) => {
      if (choice === "Configure...") vscode.commands.executeCommand("workbench.action.openSettings", "@ext:spec-editor.spec-editor-vscode");
    });
    statusBar.tooltip = "spec-editor CLI not found. Click gear to configure.";
    return;
  }

  let projectPath: string | undefined = await findProject();
  if (!projectPath && workspaceRoot) {
    const initMarker: string = path.join(workspaceRoot, "methodology.yaml");
    const initSubMarker: string = path.join(workspaceRoot, "spec-editor", "methodology.yaml");
    const markerExists = require("fs").existsSync(initMarker) || require("fs").existsSync(initSubMarker);
    if (!markerExists) {
      logEvent("INFO", `Auto-init spec-editor project in ${workspaceRoot}`);
      outputChannel.info(
        `Initialising spec-editor project in ${workspaceRoot}...`,
      );
      try {
        const template: string = getMethodologyTemplate("waterfall");
        require("fs").writeFileSync(initMarker, template);
        require("fs").mkdirSync(path.join(workspaceRoot, "aspects"), {
          recursive: true,
        });
        outputChannel.info("Project initialised.");
        projectPath = workspaceRoot;
      } catch (e: any) {
        outputChannel.warn(`Auto-init failed: ${e.message}`);
      }
    }
  }

  if (!projectPath) {
    logEvent("WARN", "No methodology.yaml found in workspace");
    outputChannel.warn(
      "No methodology.yaml found in workspace — MCP starts without project",
    );
  } else {
    logEvent("INFO", `Project found: ${projectPath}`);
  }

  let actualPort: number = mcpPort;
  for (let attempt = 0; attempt < 10; attempt++) {
    const free: boolean = await isPortFree(actualPort);
    if (free) break;
    outputChannel.info(`Port ${actualPort} busy, trying ${actualPort + 1}...`);
    actualPort++;
  }

  let restartCount: number = 0;
  const MAX_RESTARTS: number = 3;

  const spawnMcp = async (): Promise<void> => {
    const envOverrides: Record<string, string> = {};
    try {
      const apiKey: string | undefined =
        await extensionContext.secrets.get("specEditor.apiKey");
      if (apiKey) {
        // Set both generic and provider-specific env vars.
        // LiteLLM auto-detects from DEEPSEEK_API_KEY, OPENAI_API_KEY, etc.
        envOverrides["LLM_API_KEY"] = apiKey;
        envOverrides["DEEPSEEK_API_KEY"] = apiKey;
        envOverrides["OPENAI_API_KEY"] = apiKey;
        envOverrides["ANTHROPIC_API_KEY"] = apiKey;
      }
    } catch {
      // ignore
    }

    const cfg: vscode.WorkspaceConfiguration =
      vscode.workspace.getConfiguration("specEditor");

    // Pass restrictSourceDeletion setting to MCP server
    const restrictSrc: boolean = cfg.get<boolean>(
      "restrictSourceDeletion",
      true,
    );
    envOverrides["SPEC_EDITOR__RESTRICT_SOURCE_DELETION"] = String(restrictSrc);

    const agents: string[] = ["reasoningModel", "chatModel", "orchestrator"];
    for (const a of agents) {
      const pfx: string =
        a === "orchestrator"
          ? "SPEC_EDITOR__ORCHESTRATOR"
          : a === "reasoningModel"
            ? "SPEC_EDITOR__AGENT_1"
            : "SPEC_EDITOR__AGENT_2";
      const provider: string | undefined = cfg.get(`${a}.provider`);
      const model: string | undefined = cfg.get(`${a}.model`);
      const temp: number | undefined = cfg.get(`${a}.temperature`);
      const maxTokens: number | undefined = cfg.get(`${a}.maxTokens`);
      if (provider) envOverrides[`${pfx}__PROVIDER`] = provider;
      if (model) envOverrides[`${pfx}__MODEL`] = model;
      if (temp !== undefined)
        envOverrides[`${pfx}__TEMPERATURE`] = String(temp);
      if (maxTokens !== undefined)
        envOverrides[`${pfx}__MAX_TOKENS`] = String(maxTokens);
    }

    // Spawn MCP server directly using the resolved CLI
    const cliParts = cli.split(" ");
    const cliCmd = cliParts[0];
    const cliArgs = cliParts.slice(1);
    const mcpArgs = [...cliArgs, "mcp", "-p", projectPath || ".", "--transport", "http", "--port", String(actualPort)];

    logEvent("INFO", `Spawning MCP: ${cliCmd} ${mcpArgs.join(" ")} port=${actualPort}`);
    mcpProcess = spawn(cliCmd, mcpArgs, {
      stdio: ["pipe", "pipe", "pipe"],
      env: { ...process.env, ...envOverrides },
    });

    mcpProcess.stdout?.on("data", (d: Buffer) => {
      const text = d.toString().trim();
      if (text) {
        logEvent("INFO", `[MCP stdout] ${text}`);
        outputChannel.debug(`[MCP] ${text}`);
      }
    });
    mcpProcess.stderr?.on("data", (d: Buffer) => {
      const text = d.toString().trim();
      if (text) {
        // The MCP server writes ordinary status lines to stderr (stdout is
        // reserved for the JSON-RPC stream). Only lines that look like real
        // errors are tagged ERROR; the rest are INFO so the e2e log scan
        // does not fail on the "server listening" banner.
        const looksLikeError = /\b(error|traceback|exception|failed|critical)\b/i.test(text);
        logEvent(looksLikeError ? "ERROR" : "INFO", `[MCP stderr] ${text}`);
        if (looksLikeError) {
          outputChannel.error(`[MCP] ${text}`);
        } else {
          outputChannel.debug(`[MCP] ${text}`);
        }
      }
    });

    mcpProcess.on("close", (code: number | null) => {
      logEvent(
        "WARN",
        `[MCP] EXITED code=${code} restarts=${restartCount}/${MAX_RESTARTS}`,
      );
      mcpProcess = undefined;
      if (code !== 0 && code !== null && restartCount < MAX_RESTARTS) {
        restartCount++;
        outputChannel.info(`MCP restart ${restartCount}/${MAX_RESTARTS}...`);
        setTimeout(spawnMcp, UI_DELAY.MCP_RESTART);
      } else {
        logEvent("WARN", "StatusBar set: $(error) (MCP exited)");
        mcpConnected = false;
        mcpStatusTooltip =
          restartCount >= MAX_RESTARTS
            ? "MCP crashed repeatedly"
            : "MCP server disconnected";
        statusBar.text = "$(error) Spec Editor";
        statusBar.command = "specEditor._quickOpen";
        statusBar.tooltip = mcpStatusTooltip;
        statusBar.color = new vscode.ThemeColor(
          "statusBarItem.errorForeground",
        );
        outputChannel.error(
          `MCP stopped (restarts=${restartCount}, code=${code})`,
        );
      }
    });

    activeMcpPort = actualPort;
    outputChannel.info(`[MCP] launched on http://127.0.0.1:${actualPort}/mcp`);
  };

  spawnMcp();

  await new Promise<void>((r) => setTimeout(r, UI_DELAY.PROJECT_SWITCH));

  let mcpInitialized = false;
  for (let i = 0; i < UI_DELAY.MCP_READY_CYCLES; i++) {
    try {
      await callMcpRaw("initialize", {});
      await treeProvider.loadElements();
      logEvent("OK", "Tree elements loaded");
      if (treeView.message === "Loading…")
        treeView.message = "No project open — use Open Project";
      mcpConnected = true;
      mcpStatusTooltip = `MCP server on port ${actualPort}`;
      activeMcpPort = actualPort;
      statusBar.text = projectPath
        ? "$(checklist) Spec Editor"
        : "$(warning) Spec Editor";
      statusBar.command = "specEditor.showLog";
      statusBar.tooltip = projectPath
        ? mcpStatusTooltip
        : "MCP running — open a spec-editor project (click for log)";
      statusBar.color = undefined;
      logEvent(
        "OK",
        `StatusBar set: ${statusBar.text.replace("$(", "")} (projectPath=${!!projectPath})`,
      );
      restartCount = 0;
      mcpInitialized = true;
      break;
    } catch {
      await new Promise<void>((r) => setTimeout(r, UI_DELAY.MCP_READY_POLL));
    }
  }

  if (!mcpInitialized) {
    treeView.message = "Failed to start MCP server — see Spec Editor output";
    statusBar.text = "$(error) Spec Editor";
    statusBar.tooltip = `MCP not available on port ${actualPort}`;
    statusBar.color = new vscode.ThemeColor("statusBarItem.errorForeground");
    logEvent(
      "ERROR",
      `MCP initialization failed after ${UI_DELAY.MCP_READY_CYCLES} attempts on port ${actualPort}`,
    );
    return;
  }

  const lastProject: string | undefined =
    extensionContext.workspaceState.get("lastProject");
  // Fallback: use VSCode workspace root if it contains methodology.yaml
  // (also check spec-editor subfolder)
  const restorePath: string | undefined =
    lastProject ??
    (workspaceRoot && resolveProjectPath(workspaceRoot)
      ? resolveProjectPath(workspaceRoot)!
      : undefined);
  logEvent(
    "INFO",
    `project restore: ${restorePath || "null"} (lastProject=${lastProject || "null"})`,
  );
  if (restorePath) {
    try {
      treeView.message = "Loading…";
      await treeProvider.loadElements();
      notifyWebView("projectLoaded");
      vscode.commands.executeCommand(
        "setContext",
        "specEditor.projectLoaded",
        true,
      );
      mcpConnected = true;
      mcpStatusTooltip = `MCP server on port ${activeMcpPort || mcpPort}`;
      statusBar.text = "$(checklist) Spec Editor";
      statusBar.tooltip = mcpStatusTooltip;
      statusBar.color = undefined;
      statusBar.command = "specEditor.showLog";
      logEvent("OK", "StatusBar set: $(checklist) (project restore)");
    } catch {
      treeView.message = undefined;
    }
  }

  // After project restore, check if spec-editor run is still active
  // (e.g. after VSCode window reload while run was in progress)
  try {
    const runStatus: any = await callMcp("is_run_active", {});
    // Parse MCP response: content[0].text is a JSON string
    let runData: any;
    if (runStatus && runStatus.content && runStatus.content[0]) {
      runData = JSON.parse(runStatus.content[0].text);
    } else if (runStatus && typeof runStatus === "object") {
      runData = runStatus;
    }
    if (runData?.active) {
      runActive = true;
      vscode.commands.executeCommand(
        "setContext",
        "specEditor.runActive",
        true,
      );
      statusBar.text = "$(sync~spin) Spec Editor — Running";
      statusBar.command = "specEditor.stopRun";
      statusBar.tooltip = `spec-editor run in progress (PID ${runData.pid})`;
      statusBar.color = new vscode.ThemeColor(
        "statusBarItem.warningForeground",
      );
      outputChannel.info(`Detected running spec-editor (PID ${runData.pid})`);
      logEvent("OK", `Restored runActive=true from PID ${runData.pid}`);

      // Poll for completion since we have no terminal to watch
      const pollInterval: NodeJS.Timeout = setInterval(async () => {
        try {
          const s: any = await callMcp("is_run_active", {});
          let d: any;
          if (s?.content?.[0]) {
            d = JSON.parse(s.content[0].text);
          } else if (s && typeof s === "object") {
            d = s;
          }
          if (!d?.active) {
            clearInterval(pollInterval);
            runActive = false;
            vscode.commands.executeCommand(
              "setContext",
              "specEditor.runActive",
              false,
            );
            statusBar.text = "$(checklist) Spec Editor";
            statusBar.command = "specEditor._quickOpen";
            statusBar.tooltip = "Spec Editor ready";
            statusBar.color = undefined;
            outputChannel.info(
              "spec-editor run completed (detected via poll).",
            );
            logEvent("INFO", "specEditor.run: COMPLETED (poll)");
          }
        } catch {
          // ignore poll errors
        }
      }, 5000);
    }
  } catch {
    // is_run_active not available (old MCP version) — ignore
  }

  outputChannel.info(`MCP server ready on http://127.0.0.1:${mcpPort}/mcp`);
}

async function handleOpenProject(): Promise<void> {
  logEvent("INFO", "handleOpenProject: CALLED");
  let folders: vscode.Uri[] | undefined;
  try {
    folders = await Promise.race<vscode.Uri[] | undefined>([
      vscode.window.showOpenDialog({
        canSelectFolders: true,
        canSelectMany: false,
        openLabel: "Open spec-editor project",
        title: "Select a spec-editor project (contains methodology.yaml)",
      }),
      new Promise<never>((_, reject) =>
        setTimeout(
          () => reject(new Error("Dialog timeout")),
          UI_DELAY.DIALOG_TIMEOUT,
        ),
      ),
    ]);
  } catch (e: any) {
    logEvent("WARN", `handleOpenProject: dialog ${String(e)}`);
    return;
  }

  if (!folders || folders.length === 0) {
    logEvent("INFO", "handleOpenProject: cancelled (no folder selected)");
    return;
  }

  const projectPath: string = folders[0].fsPath;
  logEvent("INFO", `handleOpenProject: selected ${projectPath}`);

  const resolved = resolveProjectPath(projectPath);
  if (!resolved) {
    logEvent(
      "WARN",
      `handleOpenProject: no methodology.yaml in ${projectPath}`,
    );
    vscode.window.showErrorMessage(
      "Not a spec-editor project: methodology.yaml not found",
    );
    return;
  }

  treeView.message = "Loading…";
  treeProvider.loadElements();
  extensionContext.workspaceState.update("lastProject", resolved);
  vscode.window.showInformationMessage(
    `Opened spec-editor project: ${resolved}`,
  );
}

async function handleNewProject(): Promise<void> {
  const name: string | undefined = await vscode.window.showInputBox({
    prompt: "Project name",
    placeHolder: "my-spec-project",
  });
  if (!name) {
    return;
  }

  const methodologies: string[] = ["waterfall", "agile", "api_first"];
  const method: string | undefined = await vscode.window.showQuickPick(
    methodologies,
    {
      placeHolder: "Select methodology",
    },
  );
  if (!method) {
    return;
  }

  const terminal: vscode.Terminal =
    vscode.window.createTerminal("Spec Editor Init");
  const cli = resolveSpecEditorCli();
  const wsRoot: string =
    vscode.workspace.workspaceFolders?.[0]?.uri.fsPath || ".";
  const projDir: string = path.join(wsRoot, name);
  terminal.sendText(
    `mkdir -p "${projDir}" && cd "${projDir}" && ${cli} init ${name} --methodology ${method}`,
  );
  terminal.show();
  outputChannel.info(`New project: ${projDir} with ${method}`);
}

function getMethodologyTemplate(method: string): string {
  const templates: Record<string, string> = {
    waterfall: `name: waterfall
version: "1.0"
description: "Classical waterfall requirements development methodology."
aspects:
  - name: sources
    title: Source Requirements
    element_types:
      - name: source
        title: Source Requirement
  - name: modules
    title: Software System Modules
    element_types:
      - name: module
        title: Software Module
  - name: user_scenarios
    title: User Scenarios
    element_types:
      - name: scenario
        title: User Scenario
  - name: user_interface
    title: User Interface
    element_types:
      - name: interface
        title: UI Element
  - name: data_entities
    title: Data Entities
    element_types:
      - name: entity
        title: Data Entity
  - name: nfr
    title: Non-Functional Requirements
    element_types:
      - name: nfr
        title: NFR
  - name: implementation
    title: Implementation Details
    element_types:
      - name: implementation
        title: Implementation
  - name: metrics
    title: Project Metrics
    element_types:
      - name: metric
        title: Metric
`,
    agile: `name: agile
version: "1.0"
description: "Agile requirements development methodology."
aspects:
  - name: epics
    title: Epics
    element_types:
      - name: epic
        title: Epic
  - name: user_stories
    title: User Stories
    element_types:
      - name: story
        title: User Story
  - name: tasks
    title: Tasks
    element_types:
      - name: task
        title: Task
  - name: acceptance
    title: Acceptance Criteria
    element_types:
      - name: criterion
        title: Criterion
`,
    api_first: `name: api-first
version: "1.0"
description: "API-first requirements development methodology."
aspects:
  - name: endpoints
    title: API Endpoints
    element_types:
      - name: endpoint
        title: Endpoint
  - name: schemas
    title: Data Schemas
    element_types:
      - name: schema
        title: Schema
  - name: auth
    title: Authentication
    element_types:
      - name: auth
        title: Auth Rule
  - name: errors
    title: Error Handling
    element_types:
      - name: error
        title: Error Response
`,
  };
  return templates[method] || templates["waterfall"];
}

async function handleViewDiagram(elementId?: string): Promise<void> {
  logEvent("INFO", `viewDiagram: CALLED elementId=${elementId || "none"}`);
  await mcpReady;

  // Always dispose old panel so the webview reloads with fresh HTML.
  // Without this, VS Code restores the old webview from session cache
  // and fixes (like webpack chunk path patching) never take effect.
  if (activePanel) {
    const oldElementId = elementId;
    activePanel.dispose();
    activePanel = undefined;
    // Store elementId so the new panel can select it after loading
    elementId = oldElementId;
  }

  const panel: vscode.WebviewPanel = vscode.window.createWebviewPanel(
    "specEditorDiagramV2",
    "Spec Editor",
    vscode.ViewColumn.Beside,
    { enableScripts: true, retainContextWhenHidden: false },
  );
  activePanel = panel;

  panel.onDidDispose(() => {
    activePanel = undefined;
  });

  vscode.commands.executeCommand("specEditor.treeView.focus");
  vscode.commands.executeCommand(
    "workbench.view.extension.spec-editor-sidebar",
  );

  panel.webview.onDidReceiveMessage(async (message: any) => {
    if (message.type === "log") {
      outputChannel.info(`[WebView] ${message.text}`);
      logEvent("INFO", `[WebView] ${message.text}`);
      return;
    }
    if (message.type === "downloadSvg") {
      logEvent("INFO", "[WebView] downloadSvg requested");
      const svgData: string = message.svg || "";
      if (!svgData) return;
      const uri = await vscode.window.showSaveDialog({
        defaultUri: vscode.Uri.file("diagram.svg"),
        filters: { SVG: ["svg"] },
      });
      if (uri) {
        require("fs").writeFileSync(uri.fsPath, svgData);
        vscode.window.showInformationMessage("SVG saved: " + uri.fsPath);
      }
      return;
    }
    if (message.type === "diagramEdgeClick") {
      logEvent("INFO", `[WebView] diagramEdgeClick: ${message.targetId}`);
      handleViewDiagram(message.targetId);
      return;
    }
    if (message.type === "diagramNodeDblClick") {
      logEvent("INFO", `[WebView] diagramNodeDblClick: ${message.nodeId}`);
      try {
        await vscode.commands.executeCommand(
          "specEditor.editElement",
          message.nodeId,
        );
      } catch (e: any) {
        logEvent(
          "WARN",
          `diagramNodeDblClick editElement failed: ${e?.message || e}`,
        );
      }
      return;
    }
    if (message.type === "diagramNodeClick") {
      logEvent("INFO", `[WebView] diagramNodeClick: ${message.nodeId}`);
      handleViewDiagram(message.nodeId);
      return;
    }
    if (message.type === "diagramReady") {
      logEvent(
        "OK",
        `[WebView] diagramReady: SVG count=${message.svgCount || 0}`,
      );
      return;
    }
    if (message.type === "mcp") {
      logEvent(
        "INFO",
        `[WebView MCP] ${message.body.method} bridge_state=${message.body._bridgeState || "unknown"}`,
      );
      try {
        // If this is a tools/call, route through callMcp which has
        // Docker fallback + auto-inject project_path logic.
        // Raw messages like initialize/tools/list go via callMcpRaw.
        let result: any;
        if (message.body.method === "tools/call") {
          const params = message.body.params || {};
          const toolName = params.name || "";
          const toolArgs: Record<string, any> = params.arguments || {};
          result = { result: { content: [{ type: "text", text: await callMcp(toolName, toolArgs) }] } };
        } else {
          result = await callMcpRaw(
            message.body.method,
            message.body.params,
          );
        }
        panel.webview.postMessage({ id: message.id || message.body.id, result });
      } catch (err: any) {
        logEvent(
          "WARN",
          `[WebView MCP] ${message.body.method} FAILED: ${err.message}`,
        );
        panel.webview.postMessage({
          id: message.id || message.body.id,
          error: err.message,
        });
      }
    }
  });

  // Build and set the webview HTML
  const srcDir = vscode.Uri.joinPath(extensionContext.extensionUri, "dist", "out");
  const frontendHtml = require("fs").readFileSync(
    vscode.Uri.joinPath(srcDir, "index.html").fsPath, "utf-8",
  );
  const webviewBase = panel.webview.asWebviewUri(srcDir).toString();
  const projectPath = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath || "";
  const html = buildWebviewHtml(frontendHtml, webviewBase, srcDir, panel,
    extensionContext.extensionUri, elementId, projectPath);
  require("fs").writeFileSync("/tmp/spec-editor-webview.html", html);
  panel.webview.html = html;
}

/** Build the webview HTML with patched webpack runtime and bridge. */
function buildWebviewHtml(
  frontendHtml: string,
  webviewBase: string,
  srcDir: vscode.Uri,
  panel: vscode.WebviewPanel,
  extensionUri: vscode.Uri,
  elementId: string | undefined,
  projectPath: string,
): string {
  let html = frontendHtml;

  // Rewrite /_next/ paths in the HTML to full webview resource URIs
  html = html.replace(/"\/_next\//g, `"${webviewBase}/_next/`);
  html = html.replace(/"\.\/_next\//g, `"${webviewBase}/_next/`);

  // Inline the webpack runtime with .p hardcoded to the webview URI.
  const wpMatch = html.match(
    /<script[^>]*src="([^"]*webpack-[^"]*\.js)[^"]*"[^>]*><\/script>/,
  );
  if (wpMatch) {
    const wpRelPath = wpMatch[1].replace(webviewBase + "/_next/", "");
    const wpFsPath = require("path").join(
      srcDir.fsPath, "_next", wpRelPath.split("?")[0],
    );
    if (require("fs").existsSync(wpFsPath)) {
      let wpJs = require("fs").readFileSync(wpFsPath, "utf-8");
      const baseUrl = webviewBase + "/_next/";
      wpJs = wpJs.replace(/\.p\s*=\s*"\/_next\/"/g, `.p=${JSON.stringify(baseUrl)}`);
      wpJs = wpJs.replace(/\.p\s*=\s*""/g, `.p=${JSON.stringify(baseUrl)}`);
      wpJs = wpJs.replace(
        /var [a-z]=r\.p\+r\.u\([a-z]\)/,
        `var o=${JSON.stringify(baseUrl)}+r.u(t)`,
      );
      wpJs = wpJs.replace(/<\/script>/gi, "<\\/script>");
      html = html.replace(wpMatch[0], `<script>${wpJs}</script>`);
    }
  }

  // CSP
  html = html.replace("</head>",
    `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src ${panel.webview.cspSource} 'unsafe-inline' https://cdn.jsdelivr.net; style-src ${panel.webview.cspSource} 'unsafe-inline'; img-src ${panel.webview.cspSource} data:; connect-src ${panel.webview.cspSource} http://127.0.0.1:8088 http://localhost:8088; frame-src http://localhost:3001 http://localhost:8088;">\n</head>`);

  // Load the full-featured bridge.js (zoom, pan, fit-width, download SVG,
  // node clicks, etc.) as an external script. Also provide __vscode_mcp
  // fallback for old frontends if the bridge doesn't set it.
  const bridgeUri = panel.webview.asWebviewUri(
    vscode.Uri.joinPath(extensionContext.extensionUri, "dist", "bridge.js"),
  );
  const zoomCfg = vscode.workspace.getConfiguration("specEditor");
  const mcpFallback = `(function(){var v=acquireVsCodeApi();var q={};window.addEventListener("message",function(e){var m=e.data;if(!m||m.id===undefined)return;var r=q[m.id];if(!r)return;delete q[m.id];if(m.result)r.resolve(m.result.result||m.result);else if(m.error)r.reject(new Error(m.error.message));else r.resolve({})});window.__vscode_mcp=function(m,p){return new Promise(function(res,rej){var id="mcp-"+Date.now()+"-"+Math.random().toString(36).slice(2,8);q[id]={resolve:res,reject:rej};v.postMessage({type:"mcp",body:{jsonrpc:"2.0",id:1,method:m,params:p||{}},id:id});setTimeout(function(){if(q[id]){delete q[id];rej(new Error("MCP timeout"))}},30000)})}})();`;

  html = html.replace("</head>",
    `<script>var WINDOW_ZOOM_SENSITIVITY=${zoomCfg.get("zoomSensitivity",1)};var DIAGRAM_ENGINE=${JSON.stringify(zoomCfg.get("diagramEngine","template"))};var INITIAL_ELEMENT=${JSON.stringify(elementId||null)};var FILTER_ASPECT=null;var FILTER_RELATION=null;var __SPEC_EDITOR_PROJECT_PATH__=${JSON.stringify(projectPath)};var __SPEC_EDITOR_MCP_PORT__=8088;</script><script src="${bridgeUri}"></script><script>if(!window.__vscode_mcp){${mcpFallback}}</script></head>`);

  return html;
}

async function handleValidate(): Promise<void> {
  await mcpReady;
  try {
    const result: string = await callMcp("run_validate", {});
    const data: any = JSON.parse(result);
    const status: string = data.passed
      ? "✅ All checks passed"
      : `❌ ${data.errors?.length || 0} errors, ${data.warnings?.length || 0} warnings`;
    vscode.window.showInformationMessage(`Validation: ${status}`);
  } catch {
    const msg: string =
      "MCP server not available. Start a spec-editor project first.";
    logEvent("WARN", `[validate] ${msg}`);
    vscode.window.showWarningMessage(msg);
  }
}

/**
 * Auto-configure the spec-editor MCP server in .vscode/mcp.json
 * so that GitHub Copilot can access specification tools.
 * Only runs if the workspace is a spec-editor project (has methodology.yaml).
 */
async function _ensureMcpJson(): Promise<void> {
  try {
    const wsRoot: string | undefined =
      vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
    if (!wsRoot) return;

    // Only configure MCP for spec-editor projects (also check spec-editor subfolder)
    if (!resolveProjectPath(wsRoot)) {
      return;
    }

    const vscodeDir = path.join(wsRoot, ".vscode");
    const mcpJsonPath = path.join(vscodeDir, "mcp.json");

    // Don't overwrite if user already configured MCP
    if (require("fs").existsSync(mcpJsonPath)) {
      logEvent("INFO", "_ensureMcpJson: .vscode/mcp.json already exists, skipping");
      return;
    }

    // Find spec-editor binary: prefer workspace .venv, fall back to PATH
    const venvBin = path.join(wsRoot, ".venv", "bin", "spec-editor");
    const command = require("fs").existsSync(venvBin)
      ? "${workspaceFolder}/.venv/bin/spec-editor"
      : "spec-editor";

    const mcpConfig = {
      servers: {
        "spec-editor": {
          type: "stdio",
          command,
          args: ["mcp", "-p", "${workspaceFolder}"],
        },
      },
    };

    // Create .vscode directory if needed
    if (!require("fs").existsSync(vscodeDir)) {
      require("fs").mkdirSync(vscodeDir, { recursive: true });
    }

    require("fs").writeFileSync(
      mcpJsonPath,
      JSON.stringify(mcpConfig, null, 2) + "\n",
      "utf-8",
    );

    logEvent("OK", "_ensureMcpJson: created .vscode/mcp.json");
    outputChannel.info(
      "MCP server configured for Copilot. Reload window to activate.",
    );
  } catch (err: any) {
    logEvent("WARN", `_ensureMcpJson: ${err.message}`);
  }
}

async function findProject(): Promise<string | undefined> {
  const folders: readonly vscode.WorkspaceFolder[] | undefined =
    vscode.workspace.workspaceFolders;
  if (folders) {
    for (const folder of folders) {
      // First: check root directly (fast path)
      const rootPattern: vscode.RelativePattern = new vscode.RelativePattern(
        folder,
        "methodology.yaml",
      );
      const rootFiles: vscode.Uri[] = await vscode.workspace.findFiles(
        rootPattern,
        null,
        1,
      );
      if (rootFiles.length > 0) {
        const resolved = resolveProjectPath(path.dirname(rootFiles[0].fsPath));
        if (resolved) return resolved;
      }

      // Second: search recursively (for spec-editor/ subfolder projects)
      const pattern: vscode.RelativePattern = new vscode.RelativePattern(
        folder,
        "**/methodology.yaml",
      );
      const files: vscode.Uri[] = await vscode.workspace.findFiles(
        pattern,
        null,
        10,
      );
      for (const file of files) {
        const dir = path.dirname(file.fsPath);
        // Skip if it's a template inside data/methodologies/ etc.
        if (dir.endsWith("/data") || dir.endsWith("/methodologies")) continue;
        const resolved = resolveProjectPath(dir);
        if (resolved) return resolved;
      }
    }
  }
  return undefined;
}

async function callMcpRaw(method: string, params?: any): Promise<any> {
  const http = require("http");
  const body: string = JSON.stringify({
    jsonrpc: "2.0",
    id: 1,
    method,
    params,
  });
  outputChannel.info(
    `[callMcpRaw] ${method} → port ${activeMcpPort || mcpPort}`,
  );
  return new Promise<any>((resolve, reject) => {
    const req = http.request(
      {
        hostname: "127.0.0.1",
        port: activeMcpPort || mcpPort,
        path: "/mcp",
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "Content-Length": Buffer.byteLength(body),
        },
      },
      (res: any) => {
        let data: string = "";
        res.on("data", (chunk: string) => (data += chunk));
        res.on("end", () => {
          try {
            resolve(JSON.parse(data));
          } catch {
            reject(new Error(`Invalid JSON: ${data.slice(0, 100)}`));
          }
        });
      },
    );
    req.on("error", (err: Error) => {
      logEvent("WARN", `[callMcpRaw] ${method} FAILED: ${err.message}`);
      reject(err);
    });
    req.write(body);
    req.end();
  });
}

async function callMcp(
  toolName: string,
  args: Record<string, any>,
): Promise<string> {
  // ── Multi-project: auto-inject project_path from workspace root ──
  // Stateless tools (list_projects, analyze_image, list_diagram_types)
  // don't need project_path. All others get the workspace root injected.
  const STATELESS = new Set(["list_projects", "get_project_info", "analyze_image", "list_diagram_types"]);
  if (!STATELESS.has(toolName) && !args.project_path) {
    const wsRoot = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
    if (wsRoot) {
      args = { project_path: wsRoot, ...args };
    }
  }

  // ── Docker path fallback: if local path fails, try /projects/ mapping ──
  let dockerFallback: string | undefined;
  if (args.project_path && args.project_path.startsWith("/")) {
    const folderName = path.basename(args.project_path);
    if (folderName) {
      dockerFallback = "/projects/" + folderName;
    }
  }

  for (let attempt: number = 0; attempt < 5; attempt++) {
    try {
      const data: any = await callMcpRaw("tools/call", {
        name: toolName,
        arguments: args,
      });
      outputChannel.info(
        `[callMcp] ${toolName} response: ${JSON.stringify(data).slice(0, 200)}`,
      );
      if (data.result?.isError) {
        const errText = data.result.content[0]?.text || "MCP error";
        // Docker fallback: if local path failed, retry with /projects/ mapping
        if (dockerFallback && args.project_path && errText.includes("methodology.yaml")) {
          logEvent("INFO", `[callMcp] ${toolName}: Docker fallback ${dockerFallback}`);
          args = { ...args, project_path: dockerFallback };
          dockerFallback = undefined; // only try once
          continue; // retry with Docker path
        }
        throw new Error(errText);
      }
      return data.result?.content[0]?.text || "";
    } catch (err: any) {
      // Docker fallback for network errors (socket hang up, ECONNREFUSED, etc.)
      // Previously only MCP isError triggered the fallback; now network-level
      // failures also try the /projects/ mapping before giving up.
      if (dockerFallback && args.project_path) {
        logEvent(
          "INFO",
          `[callMcp] ${toolName}: network error, Docker fallback ${dockerFallback}`,
        );
        args = { ...args, project_path: dockerFallback };
        dockerFallback = undefined;
        continue; // retry with Docker path
      }
      logEvent(
        "WARN",
        `[callMcp] ${toolName} retry ${attempt + 1}/5: ${err.message}`,
      );
      if (attempt === 4) throw err;
      await new Promise<void>((r) => setTimeout(r, UI_DELAY.MCP_RETRY));
    }
  }
  return "";
}

async function execCommand(
  command: string,
  args: string[],
  timeoutMs: number,
  cwd?: string,
): Promise<{ stdout: string; stderr: string }> {
  return new Promise<{ stdout: string; stderr: string }>((resolve, reject) => {
    const proc: ChildProcess = spawn(command, args, {
      timeout: timeoutMs,
      cwd,
    });
    let stdout: string = "";
    let stderr: string = "";
    proc.stdout?.on("data", (data: Buffer) => {
      stdout += data.toString();
    });
    proc.stderr?.on("data", (data: Buffer) => {
      stderr += data.toString();
    });
    proc.on("close", (code: number | null) => {
      if (code === 0) {
        resolve({ stdout, stderr });
      } else {
        reject(new Error(`Process exited with code ${code}: ${stderr}`));
      }
    });
    proc.on("error", (err: Error) => reject(err));
  });
}

class SpecDragDropController implements vscode.TreeDragAndDropController<SpecTreeItem> {
  dropMimeTypes: readonly string[] = [
    "text/uri-list",
    "application/vnd.code.tree.specEditor.treeView",
  ];

  dragMimeTypes: readonly string[] = [];

  async handleDrag(
    source: readonly SpecTreeItem[],
    dataTransfer: vscode.DataTransfer,
    token: vscode.CancellationToken,
  ): Promise<void> {
    // not supported
  }

  async handleDrop(
    target: SpecTreeItem | undefined,
    dataTransfer: vscode.DataTransfer,
    token: vscode.CancellationToken,
  ): Promise<void> {
    const uris: vscode.Uri[] = [];
    for (const [mime, item] of dataTransfer) {
      if (mime === "text/uri-list") {
        const data: string | undefined = await item.asString();
        if (data) {
          uris.push(
            ...data
              .split("\n")
              .filter((u: string) => u.startsWith("file://"))
              .map((u: string) => vscode.Uri.parse(u.trim())),
          );
        }
      } else if (mime === "application/vnd.code.tree.specEditor.treeView") {
        // internal tree drag – not supported
      } else if ((item as any).asFile) {
        const file = (item as any).asFile();
        if (file) uris.push(vscode.Uri.file((file as any).path));
      }
    }
    if (uris.length === 0) return;

    for (const uri of uris) {
      const fp: string = uri.fsPath;
      if (!require("fs").existsSync(fp)) continue;
      const fileName: string = path.basename(fp);
      const ext: string = path.extname(fp).toLowerCase();
      if (
        ![
          ".md",
          ".txt",
          ".pdf",
          ".html",
          ".htm",
          ".docx",
          ".rst",
          ".adoc",
        ].includes(ext) &&
        ext !== ""
      )
        continue;

      let content: string;
      if (ext === ".md" || ext === ".txt") {
        content = require("fs").readFileSync(fp, "utf-8").slice(0, 5000);
      } else if (ext === ".pdf" || ext === ".html" || ext === ".htm") {
        // Convert via MCP system tool (uses SourcePreprocessor from ingestion pipeline)
        try {
          const converted: string = await callMcp("spec_editor_system", {
            command: "convert_source_file",
            file_path: fp,
          });
          const parsed: any = JSON.parse(converted);
          content =
            parsed.status === "ok"
              ? parsed.content
              : `Source file: ${fileName}`;
        } catch {
          content = `Source file: ${fileName}`;
        }
      } else {
        content = require("fs").readFileSync(fp, "utf-8").slice(0, 5000);
      }
      const id: string = `SRC-${fileName
        .replace(/[^a-zA-Z0-9]/g, "-")
        .toUpperCase()
        .slice(0, 40)}-${Date.now().toString(36).slice(-4)}`;
      try {
        await callMcp("write_element", {
          aspect: "sources",
          element_type: "source",
          id,
          title: fileName,
          content,
          provenance_source: fileName,
        });
        outputChannel.info(`Imported source: ${fileName} -> ${id}`);
        logEvent("INFO", `dragDrop: imported ${fileName} as ${id}`);
      } catch (e: any) {
        outputChannel.warn(`Import failed for ${fileName}: ${e.message}`);
      }
    }
    treeProvider.loadElements();
  }
}

class SpecTreeProvider implements vscode.TreeDataProvider<SpecTreeItem> {
  _onDidChangeTreeData: vscode.EventEmitter<SpecTreeItem | undefined | void> =
    new vscode.EventEmitter<SpecTreeItem | undefined | void>();
  onDidChangeTreeData: vscode.Event<SpecTreeItem | undefined | void> =
    this._onDidChangeTreeData.event;

  elements: any[] = [];
  _expandedAspects: Set<string> = new Set();
  _aspectItems: Map<string, SpecTreeItem> = new Map();
  _aspectOrder: string[] = [];

  /**
   * Build or reuse a SpecTreeItem for an aspect heading.
   *
   * ⚠️ CRITICAL: VSCode tracks tree items by object identity.
   * Creating a new object for the same aspect on every call causes
   * tree collapse/loss of state after refresh.  Always reuse the
   * cached item when one exists; only create a new object when the
   * cache has no entry for this aspect.
   *
   * DO NOT replace this with a simple "return new SpecTreeItem(...)"
   * — that WILL break the left panel tree after any refresh.
   */
  _makeAspectItem(
    aspect: string,
    collapsible?: vscode.TreeItemCollapsibleState,
  ): SpecTreeItem {
    const els: any[] = this.elements.filter((e: any) => e.aspect === aspect);
    const label = `${this.aspectIcon(aspect)} ${aspect} (${els.length})`;
    const state =
      collapsible ??
      (this._expandedAspects.has(aspect)
        ? vscode.TreeItemCollapsibleState.Expanded
        : vscode.TreeItemCollapsibleState.Collapsed);

    // Reuse cached item to preserve VSCode object identity.
    // Only the label and collapsibleState need updating when elements change.
    const existing = this._aspectItems.get(aspect);
    if (existing) {
      existing.label = label;
      existing.collapsibleState = state;
      // Update context.elements so getChildren() for this aspect sees fresh data
      existing.context = { aspect, elements: els };
      return existing;
    }

    const item = new SpecTreeItem(
      label,
      "",
      state,
      { aspect, elements: els },
      aspect,
    );
    this._aspectItems.set(aspect, item);
    return item;
  }

  /** Return the cached aspect item for incremental fire(), or build one. */
  _getAspectItem(aspect: string): SpecTreeItem {
    return this._aspectItems.get(aspect) ?? this._makeAspectItem(aspect);
  }

  /** Programmatically expand an aspect (used by E2E tests). */
  expandAspect(aspect: string): void {
    this._expandedAspects.add(aspect);
    this._saveExpandedState();
    const els: any[] = this.elements.filter((e: any) => e.aspect === aspect);
    if (els.length === 0) {
      return;
    }
    treeView.reveal(
      this._makeAspectItem(aspect, vscode.TreeItemCollapsibleState.Expanded),
      {
        expand: true,
        select: false,
      },
    );
  }

  getElementCount(): number {
    return this.elements.length;
  }

  /**
   * Persist expanded aspects to workspaceState so they survive
   * full tree refreshes (fire(undefined)). Called before refresh/removeElement.
   */
  _saveExpandedState(): void {
    extensionContext.workspaceState.update("specEditor.expandedAspects", [
      ...this._expandedAspects,
    ]);
  }

  /**
   * Restore expanded aspects from workspaceState after a full tree refresh.
   * Expands all previously-open aspects via treeView.reveal().
   *
   * ⚠️ CRITICAL: Must use _makeAspectItem (not "new SpecTreeItem") so the
   * revealed item is the SAME object that getChildren() returns later.
   * VSCode matches tree items by object identity — if reveal() uses a
   * different object, the tree will not expand and the panel breaks.
   */
  private _restoreExpandedState(): void {
    const saved: string[] | undefined = extensionContext.workspaceState.get(
      "specEditor.expandedAspects",
    );
    if (!saved || saved.length === 0) return;
    logEvent(
      "TRACE",
      `_restoreExpandedState: restoring ${saved.length} aspects: [${saved.join(", ")}]`,
    );

    // After fire(undefined), VSCode asynchronously re-renders the tree.
    // We retry reveal() with increasing delays to ensure the tree is ready.
    const delays = [
      UI_DELAY.TREE_RESTORE_FIRST,
      UI_DELAY.TREE_RESTORE_SECOND,
      UI_DELAY.TREE_RESTORE_FINAL,
    ];
    for (const delayMs of delays) {
      setTimeout(() => {
        for (const aspect of saved) {
          const els: any[] = this.elements.filter(
            (e: any) => e.aspect === aspect,
          );
          if (els.length === 0) continue;
          // Use _makeAspectItem to get the SAME cached object that
          // getChildren() returns — VSCode identity match is required.
          const item = this._makeAspectItem(
            aspect,
            vscode.TreeItemCollapsibleState.Expanded,
          );
          try {
            treeView.reveal(item, { expand: true, select: false });
            logEvent(
              "TRACE",
              `_restoreExpandedState: revealed ${aspect} @${delayMs}ms`,
            );
          } catch {
            logEvent(
              "TRACE",
              `_restoreExpandedState: reveal failed for ${aspect} @${delayMs}ms`,
            );
          }
        }
      }, delayMs);
    }
  }

  /**
   * Full tree refresh: save expanded state, fire to VSCode, restore.
   *
   * ⚠️ fire(undefined) tells VSCode to re-query getChildren() for the
   * entire tree.  _restoreExpandedState() re-expands previously-open
   * aspects.  These MUST use the same cached items (_makeAspectItem)
   * or VSCode will see different object identities and the left panel
   * tree will collapse / go blank.
   */
  refresh(): void {
    this._saveExpandedState();
    this._onDidChangeTreeData.fire(undefined);
    this._restoreExpandedState();
  }

  removeElement(id: string): void {
    // Find the deleted element's aspect before filtering
    const deleted = this.elements.find((e: any) => e.id === id);
    const affectedAspect = deleted?.aspect;

    logEvent(
      "TRACE",
      `removeElement: START id=${id} aspect=${affectedAspect} expanded=[${[...this._expandedAspects].join(",")}] cacheKeys=[${[...this._aspectItems.keys()].join(",")}]`,
    );

    this.elements = this.elements.filter((e: any) => e.id !== id);

    try {
      (globalThis as any).__log?.(
        "OK",
        `removeElement: ${id} from ${affectedAspect}`,
      );
    } catch {}

    // Fire a full refresh, then restore all expanded aspects.
    // We use fire(undefined) because fire(singleItem) is unreliable
    // for incremental updates — VSCode may still re-render the whole tree.
    // _restoreExpandedState() re-expands every previously-open aspect.
    this._saveExpandedState();
    this._onDidChangeTreeData.fire(undefined);
    this._restoreExpandedState();

    logEvent(
      "TRACE",
      `removeElement: DONE expanded=[${[...this._expandedAspects].join(",")}]`,
    );
  }

  async loadElements(): Promise<void> {
    try {
      // Load aspect order from methodology first
      try {
        const methodResult: string = await callMcp("get_methodology", {});
        const methodData: any = JSON.parse(methodResult);
        const aspects: any[] = methodData.aspects || [];
        this._aspectOrder = aspects.map((a: any) => a.name);
        logEvent(
          "TRACE",
          `loadElements: methodology order [${this._aspectOrder.join(", ")}]`,
        );
      } catch {
        // Use default order if methodology unavailable
      }

      const result: string = await callMcp("list_all_elements", {});
      const data: any = JSON.parse(result);
      this.elements = data.elements || [];
      this.refresh();
      treeView.message = this.elements.length
        ? undefined
        : "No elements yet — select methodology to begin";
      vscode.commands.executeCommand(
        "setContext",
        "specEditor.treeEmpty",
        this.elements.length === 0,
      );
    } catch {
      this.elements = [];
      this.refresh();
      treeView.message = "Failed to load elements";
      vscode.commands.executeCommand(
        "setContext",
        "specEditor.treeEmpty",
        true,
      );
    }
  }

  getTreeItem(element: SpecTreeItem): vscode.TreeItem {
    return element;
  }

  /**
   * Return the parent aspect item for an element.
   *
   * ⚠️ CRITICAL: Use _getAspectItem (not _makeAspectItem) so we don't
   * overwrite the cached item's collapsibleState.  Forcing Expanded
   * here would fight the user — if they collapsed the aspect, the
   * tree would auto-expand it on every keyboard navigation.
   */
  getParent(element: SpecTreeItem): vscode.ProviderResult<SpecTreeItem> {
    if (element.contextValue === "element" && element.label) {
      const elId: string = (element.label as string).split(":")[0];
      const el: any = this.elements.find((e: any) => e.id === elId);
      if (el) {
        return this._getAspectItem(el.aspect);
      }
    }
    return null;
  }

  async getChildren(element?: SpecTreeItem): Promise<SpecTreeItem[]> {
    if (!element) {
      if (this.elements.length === 0) {
        if (treeView.message) return [];
        return [
          new SpecTreeItem(
            "No elements loaded — open a project",
            "specEditor.open",
            vscode.TreeItemCollapsibleState.None,
          ),
        ];
      }
      const aspects: Map<string, any[]> = new Map();
      for (const el of this.elements) {
        const a: string = el.aspect || "unknown";
        if (!aspects.has(a)) aspects.set(a, []);
        aspects.get(a)!.push(el);
      }
      const entries = [...aspects.entries()];
      return entries
        .sort(([a], [b]) => {
          const ai = this._aspectOrder.indexOf(a);
          const bi = this._aspectOrder.indexOf(b);
          if (ai === -1 && bi === -1) return a.localeCompare(b);
          if (ai === -1) return 1;
          if (bi === -1) return -1;
          return ai - bi;
        })
        .map(([aspect]) => this._makeAspectItem(aspect));
    }

    if (element.context?.elements) {
      const parentAspect: string = element.context.aspect;
      // Show only root elements (no parent), sorted alphabetically
      return element.context.elements
        .filter((el: any) => !el.parent)
        .sort((a: any, b: any) => (a.id || "").localeCompare(b.id || ""))
        .map((el: any) => {
          const hasChildren =
            el.children && (el.children as string[]).length > 0;
          const item = new SpecTreeItem(
            `${el.id}: ${el.title}`,
            "",
            hasChildren
              ? vscode.TreeItemCollapsibleState.Collapsed
              : vscode.TreeItemCollapsibleState.None,
            hasChildren ? { aspect: parentAspect, element: el } : undefined,
            el.id,
            el.id,
            el.status,
          );
          item.contextValue = "element";
          logEvent(
            "TRACE",
            `getChildren: ${hasChildren ? "parent" : "leaf"} ${el.id} children=${el.children?.length || 0}`,
          );
          return item;
        });
    }

    // Children of an element (expand tree): show its child elements
    if (element.context?.element) {
      const parentAspect: string = element.context.aspect;
      const parentEl: any = element.context.element;
      const childIds: string[] = parentEl.children || [];
      return childIds
        .map((cid: string) => {
          const child = this.elements.find(
            (e: any) => e.id === cid && e.aspect === parentAspect,
          );
          if (!child) return null;
          const hasChildren =
            child.children && (child.children as string[]).length > 0;
          const item = new SpecTreeItem(
            `${child.id}: ${child.title}`,
            "",
            hasChildren
              ? vscode.TreeItemCollapsibleState.Collapsed
              : vscode.TreeItemCollapsibleState.None,
            hasChildren ? { aspect: parentAspect, element: child } : undefined,
            child.id,
            child.id,
            child.status,
          );
          item.contextValue = "element";
          return item;
        })
        .filter(Boolean)
        .sort((a: any, b: any) => (a.id || "").localeCompare(b.id || "")) as SpecTreeItem[];
    }

    return [];
  }

  private aspectIcon(aspect: string): string {
    const icons: Record<string, string> = {
      modules: "\u{1F9E9}",
      user_scenarios: "\u{1F464}",
      user_interface: "\u{1F5A5}\uFE0F",
      ui_states: "\u{1F5A5}\uFE0F",
      data_entities: "\u{1F5C4}\uFE0F",
      nfr: "\u26A1",
      non_functional: "\u26A1",
      implementation: "\u{1F527}",
      metrics: "\u{1F4CA}",
      sources: "\u{1F4C4}",
    };
    return icons[aspect] || "\u{1F4E6}";
  }
}

class SpecTreeItem extends vscode.TreeItem {
  context: any;

  constructor(
    label: string,
    commandId: string,
    collapsibleState: vscode.TreeItemCollapsibleState,
    context?: any,
    elementId?: string,
    clickTarget?: string, // what to pass to viewDiagram on click
    elementStatus?: string, // draft, reviewed, confirmed — for icon color
  ) {
    super(label, collapsibleState);
    this.context = context;
    if (commandId) {
      this.command = { command: commandId, title: label };
    }
    if (elementId || clickTarget) {
      this.id = elementId || clickTarget;
      this.tooltip = elementId
        ? `Click to view ${elementId}`
        : `Click to view ${clickTarget}`;
      this.command = {
        command: "specEditor.viewDiagram",
        title: "View Element",
        arguments: [clickTarget || elementId],
      };
    }

    // Color-coded label by element status
    if (elementStatus) {
      this.description = elementStatus;

      // VSCode TreeItem.color is unreliable across versions.
      // Use colored circle symbol before the label instead.
      const symbolMap: Record<string, string> = {
        draft: "🟠 ", // orange circle
        reviewed: "🟢 ", // green circle
        confirmed: "🔵 ", // blue circle
        deprecated: "⚫ ", // gray circle
      };
      const symbol = symbolMap[elementStatus] || "";
      if (typeof this.label === "string" && symbol) {
        // Only add symbol if not already present
        const labelStr = this.label as string;
        if (
          !labelStr.startsWith("🟠") &&
          !labelStr.startsWith("🟢") &&
          !labelStr.startsWith("🔵") &&
          !labelStr.startsWith("⚫")
        ) {
          this.label = symbol + labelStr;
        }
      }
    }
  }
}

// ──────────────────────────────────────────────────────────────────
// Agents tree (tab 2): teams → agents → Chat/Incoming/Outgoing/Settings
// ──────────────────────────────────────────────────────────────────

type AgentItemKind = "team" | "agent" | "action" | "task";

class AgentTreeItem extends vscode.TreeItem {
  kind: AgentItemKind;
  agentKey: string = "";
  taskId: string = "";
  action: string = "";

  constructor(
    label: string,
    kind: AgentItemKind,
    collapsible: vscode.TreeItemCollapsibleState,
    extra?: { agentKey?: string; taskId?: string; action?: string; paused?: boolean },
  ) {
    super(label, collapsible);
    this.kind = kind;
    this.agentKey = extra?.agentKey || "";
    this.taskId = extra?.taskId || "";
    this.action = extra?.action || "";

    if (kind === "team") {
      this.contextValue = "team";
      this.iconPath = new vscode.ThemeIcon("organization");
    } else if (kind === "agent") {
      // 2-state Play/Pause via contextValue + inline menu
      this.contextValue = extra?.paused ? "agentPaused" : "agentRunning";
      this.iconPath = new vscode.ThemeIcon("person");
      this.description = extra?.paused ? "paused" : "";
    } else if (kind === "action") {
      this.contextValue = "agentAction";
      const icons: Record<string, string> = {
        chat: "comment-discussion",
        incoming: "inbox",
        outgoing: "outbox",
        settings: "settings-gear",
      };
      this.iconPath = new vscode.ThemeIcon(icons[this.action] || "ellipsis");
      if (this.action === "chat") {
        this.command = {
          command: "specEditor.openAgentChat",
          title: "Chat",
          arguments: [this.agentKey],
        };
      } else if (this.action === "settings") {
        this.command = {
          command: "specEditor.openAgentSettings",
          title: "Settings",
          arguments: [this.agentKey],
        };
      }
    } else if (kind === "task") {
      this.contextValue = extra?.paused ? "taskPaused" : "taskRunning";
      this.iconPath = new vscode.ThemeIcon("checklist");
    }
  }
}

class AgentTreeProvider implements vscode.TreeDataProvider<AgentTreeItem> {
  _onDidChangeTreeData = new vscode.EventEmitter<AgentTreeItem | undefined | void>();
  onDidChangeTreeData = this._onDidChangeTreeData.event;

  teams: any[] = [];
  tasks: any[] = [];
  outgoing: any[] = [];
  // Local pause state cache (agent key / task id → paused)
  pausedAgents: Set<string> = new Set();
  pausedTasks: Set<string> = new Set();

  async load(): Promise<void> {
    try {
      const result: string = await callMcp("spec_editor_system", {
        command: "list_teams",
      });
      const data: any = JSON.parse(result);
      this.teams = data.teams || [];
      this._onDidChangeTreeData.fire(undefined);
      logEvent("INFO", `agentTree: loaded ${this.teams.length} teams`);
    } catch (e: any) {
      this.teams = [];
      this._onDidChangeTreeData.fire(undefined);
      logEvent("WARN", `agentTree load failed: ${e?.message || e}`);
    }
  }

  async loadTasks(): Promise<void> {
    try {
      const result: string = await callMcp("spec_editor_system", {
        command: "list_tasks",
        project_path: vscode.workspace.workspaceFolders?.[0]?.uri.fsPath || "",
      });
      const data: any = JSON.parse(result);
      this.tasks = data.tasks?.incoming || [];
      this.outgoing = data.tasks?.outgoing || [];
    } catch {
      this.tasks = [];
      this.outgoing = [];
    }
  }

  getTreeItem(element: AgentTreeItem): vscode.TreeItem {
    return element;
  }

  getParent(_element: AgentTreeItem): vscode.ProviderResult<AgentTreeItem> {
    // Parent resolution not required for the agents tree (flat hierarchy
    // is driven by getChildren nesting). Returning undefined is sufficient.
    return undefined;
  }

  async getChildren(element?: AgentTreeItem): Promise<AgentTreeItem[]> {
    if (!element) {
      if (this.teams.length === 0) {
        await this.load();
      }
      if (this.teams.length === 0) {
        return [
          new AgentTreeItem(
            "No agents — MCP not connected",
            "team",
            vscode.TreeItemCollapsibleState.None,
          ),
        ];
      }
      return this.teams.map(
        (t: any) =>
          new AgentTreeItem(
            `${t.name} (${(t.agents || []).length})`,
            "team",
            vscode.TreeItemCollapsibleState.Collapsed,
          ),
      );
    }

    if (element.kind === "team") {
      const team = this.teams.find(
        (t: any) => element.label && String(element.label).startsWith(t.name),
      );
      const agents = team?.agents || [];
      return agents.map(
        (a: any) =>
          new AgentTreeItem(
            `${a.name} (${a.role})`,
            "agent",
            vscode.TreeItemCollapsibleState.Collapsed,
            { agentKey: a.key, paused: this.pausedAgents.has(a.key) },
          ),
      );
    }

    if (element.kind === "agent") {
      const key = element.agentKey;
      return [
        new AgentTreeItem("Chat", "action", vscode.TreeItemCollapsibleState.None, { agentKey: key, action: "chat" }),
        new AgentTreeItem("Incoming", "action", vscode.TreeItemCollapsibleState.Collapsed, { agentKey: key, action: "incoming" }),
        new AgentTreeItem("Outgoing", "action", vscode.TreeItemCollapsibleState.Collapsed, { agentKey: key, action: "outgoing" }),
        new AgentTreeItem("Settings", "action", vscode.TreeItemCollapsibleState.None, { agentKey: key, action: "settings" }),
      ];
    }

    if (element.kind === "action" && element.action === "incoming") {
      await this.loadTasks();
      return this.tasks.map(
        (t: any) =>
          new AgentTreeItem(
            `${t.task_id} — ${t.payload}`,
            "task",
            vscode.TreeItemCollapsibleState.None,
            { taskId: t.task_id, paused: this.pausedTasks.has(t.task_id) },
          ),
      );
    }

    if (element.kind === "action" && element.action === "outgoing") {
      await this.loadTasks();
      const done = this.outgoing.slice(0, 100);
      if (done.length === 0) {
        return [
          new AgentTreeItem(
            "No completed tasks",
            "task",
            vscode.TreeItemCollapsibleState.None,
          ),
        ];
      }
      return done.map(
        (t: any) =>
          new AgentTreeItem(
            `${t.task_id} [${t.status}] — ${t.result || ""}`,
            "task",
            vscode.TreeItemCollapsibleState.None,
            { taskId: t.task_id },
          ),
      );
    }

    return [];
  }

  refresh(): void {
    this._onDidChangeTreeData.fire(undefined);
  }
}

// ──────────────────────────────────────────────────────────────────
// Ops tab (tab 3): a range of Pro-only capabilities (phase 11.3b). OSS
// shows this placeholder until the plugin's VS Code contribution
// registers the real tree via
// `ProHostApi.registerTreeSection({tabId: "ops", ...})` (see
// `buildProHostApi` above and the plugin's VS Code module).
// ──────────────────────────────────────────────────────────────────

class OpsPlaceholderProvider implements OpsLikeProvider {
  _onDidChangeTreeData = new vscode.EventEmitter<vscode.TreeItem | undefined | void>();
  onDidChangeTreeData = this._onDidChangeTreeData.event;

  getTreeItem(element: vscode.TreeItem): vscode.TreeItem {
    return element;
  }

  getParent(_element: vscode.TreeItem): vscode.ProviderResult<vscode.TreeItem> {
    return undefined;
  }

  getChildren(element?: vscode.TreeItem): vscode.ProviderResult<vscode.TreeItem[]> {
    if (element) return [];
    const item = new vscode.TreeItem(
      "Ops is available with the spec-editor Pro plugin",
      vscode.TreeItemCollapsibleState.None,
    );
    item.iconPath = new vscode.ThemeIcon("info");
    return [item];
  }

  refresh(): void {
    this._onDidChangeTreeData.fire(undefined);
  }
}

// ──────────────────────────────────────────────────────────────────
// Diff: "Show history" (main element tree, `specEditor.showChangesForElement`)
// -> `vscode.diff` over `spec-editor-blob:` URIs (element versions,
// core `element_versions`/`element_at` MCP tools — no plugin
// dependency, so this stays OSS). "Show changes" (Ops tree) and
// code-aware diffing are Pro — see the plugin's VS Code module.
// ──────────────────────────────────────────────────────────────────

/** Open a native `vscode.diff` between two `spec-editor-blob:` URIs for
 * one element's before/after hashes. `null` for either hash (created: no
 * before; deleted: no after) resolves to an empty document via
 * `BlobDocumentProvider` rather than a real `element_at` call. */
async function openDeltaDiff(
  elementId: string,
  beforeHash: string | null,
  afterHash: string | null,
): Promise<void> {
  const beforeUri = vscode.Uri.parse(buildBlobUriString(elementId, beforeHash, "before"));
  const afterUri = vscode.Uri.parse(buildBlobUriString(elementId, afterHash, "after"));
  await vscode.commands.executeCommand(
    "vscode.diff",
    beforeUri,
    afterUri,
    `${elementId} · before ↔ after`,
  );
}

/** "Show history" (main element tree, `specEditor.showChangesForElement`):
 * QuickPick of `element_versions`, open the picked version as a diff
 * against its own predecessor (before_hash -> after_hash of that same
 * version — i.e. exactly what changed *at* that version, not cumulative
 * drift from HEAD). */
async function showHistoryForElement(elementId: string | undefined): Promise<void> {
  if (!elementId) {
    vscode.window.showWarningMessage("Spec Editor: no element selected.");
    return;
  }
  let versionsResult: any;
  try {
    const raw = await callMcp("element_versions", { element_id: elementId });
    versionsResult = JSON.parse(raw);
  } catch (e: any) {
    vscode.window.showErrorMessage(
      `Spec Editor: failed to load version history: ${e?.message || e}`,
    );
    return;
  }
  const versions: any[] = Array.isArray(versionsResult?.versions) ? versionsResult.versions : [];
  if (versions.length === 0) {
    vscode.window.showInformationMessage(`Spec Editor: no version history for ${elementId}.`);
    return;
  }
  const items = versions
    .slice()
    .reverse() // newest first
    .map((v) => ({
      label: `${v.action ?? "unknown"} · seq ${v.seq}`,
      description: `${v.ts ?? ""} · ${v.agent ?? "unknown"}${v.run_id ? ` · run ${v.run_id}` : ""}`,
      version: v,
    }));
  const picked = await vscode.window.showQuickPick(items, {
    placeHolder: `Version history for ${elementId}`,
  });
  if (!picked) return;
  await openDeltaDiff(elementId, picked.version.before_hash ?? null, picked.version.after_hash ?? null);
}

// "Show code" (`specEditor.showCodeForElement`) needs the plugin's own
// `code_at`-backed `changeset_get(include_code=true)`, so it's Pro-only —
// see the plugin's VS Code module (`parseLinkedFilePath`,
// `showCodeForElement`, `openLinkedCodeFile`) and the routed stub
// registered above.

// ──────────────────────────────────────────────────────────────────
// Tabbed provider — delegates between Reqs (elements), Agents and Ops trees
// ──────────────────────────────────────────────────────────────────

class TabbedProvider implements vscode.TreeDataProvider<SpecTreeItem | AgentTreeItem | vscode.TreeItem> {
  _onDidChangeTreeData = new vscode.EventEmitter<SpecTreeItem | AgentTreeItem | vscode.TreeItem | undefined | void>();
  onDidChangeTreeData = this._onDidChangeTreeData.event;

  private opsSub: vscode.Disposable | undefined;

  constructor(
    private spec: SpecTreeProvider,
    private agents: AgentTreeProvider,
    private ops: OpsLikeProvider,
  ) {
    // Re-fire the active sub-provider's events through our own emitter
    this.spec.onDidChangeTreeData(() => {
      if (currentTab === "reqs") this._onDidChangeTreeData.fire(undefined);
    });
    this.agents.onDidChangeTreeData(() => {
      if (currentTab === "agents") this._onDidChangeTreeData.fire(undefined);
    });
    this._subscribeOps();
  }

  private _subscribeOps(): void {
    this.opsSub?.dispose();
    this.opsSub = this.ops.onDidChangeTreeData(() => {
      if (currentTab === "ops") this._onDidChangeTreeData.fire(undefined);
    });
  }

  /** Swap in a new Ops provider (the plugin's real `OpsTreeProvider`,
   * replacing the OSS placeholder) once `registerTreeSection` runs — see
   * `buildProHostApi`. Re-subscribes to the new provider's own change
   * events so the tree still refreshes correctly. */
  setOpsProvider(ops: OpsLikeProvider): void {
    this.ops = ops;
    this._subscribeOps();
  }

  private get current(): SpecTreeProvider | AgentTreeProvider | OpsLikeProvider {
    if (currentTab === "agents") return this.agents;
    if (currentTab === "ops") return this.ops;
    return this.spec;
  }

  getTreeItem(element: any): vscode.TreeItem | Thenable<vscode.TreeItem> {
    return this.current.getTreeItem(element);
  }

  getParent(element: any): vscode.ProviderResult<any> {
    return this.current.getParent?.(element);
  }

  getChildren(element?: any): vscode.ProviderResult<any[]> {
    return this.current.getChildren(element);
  }

  refresh(): void {
    this._onDidChangeTreeData.fire(undefined);
  }
}

// ──────────────────────────────────────────────────────────────────
// Tab switching + agent actions
// ──────────────────────────────────────────────────────────────────

function switchTab(tab: "reqs" | "agents" | "ops"): void {
  currentTab = tab;
  vscode.commands.executeCommand("setContext", "specEditor.tab", tab);
  if (tab === "agents") {
    agentTreeProvider.load();
  } else if (tab === "ops") {
    opsTreeProvider.refresh();
  }
  tabbedProvider.refresh();
  logEvent("INFO", `switchTab: ${tab}`);
}

async function toggleAgentPaused(agentKey: string): Promise<void> {
  const isPaused = agentTreeProvider.pausedAgents.has(agentKey);
  try {
    const result: string = await callMcp("spec_editor_system", {
      command: "set_agent_paused",
      agent: agentKey,
      paused: !isPaused,
      project_path: vscode.workspace.workspaceFolders?.[0]?.uri.fsPath || "",
    });
    logEvent("INFO", `toggleAgentPaused: ${agentKey} → ${!isPaused} (${result.slice(0, 80)})`);
  } catch (e: any) {
    logEvent("WARN", `toggleAgentPaused failed: ${e?.message || e}`);
  }
  if (!isPaused) {
    agentTreeProvider.pausedAgents.add(agentKey);
  } else {
    agentTreeProvider.pausedAgents.delete(agentKey);
  }
  agentTreeProvider.refresh();
}

// `toggleTaskPaused` (`specEditor.toggleTaskPaused`) drives the plugin's
// `set_task_paused` — Pro-only, routed above. It mutates
// `agentTreeProvider.pausedTasks`/calls `.refresh()` through
// `ProHostApi.agentTasks` (see `buildProHostApi`) rather than through a
// shared module reference — see the plugin's VS Code module.
// The task rows themselves (`AgentTreeProvider`'s Incoming/Outgoing
// actions below) stay OSS: without the plugin, `list_tasks` simply isn't
// a registered `spec_editor_system` subcommand, so they render empty.

async function getAgentDetails(agentKey: string): Promise<any | undefined> {
  try {
    const result: string = await callMcp("spec_editor_system", {
      command: "get_agent",
      agent: agentKey,
      project_path: vscode.workspace.workspaceFolders?.[0]?.uri.fsPath || "",
    });
    const data: any = JSON.parse(result);
    return data.agent;
  } catch {
    return undefined;
  }
}

function openAgentChat(agentKey: string): void {
  const details = agentTreeProvider.teams
    .flatMap((t: any) => t.agents || [])
    .find((a: any) => a.key === agentKey);
  const title = details?.name || agentKey;
  const panel: vscode.WebviewPanel = vscode.window.createWebviewPanel(
    "specEditorAgentChat",
    `Chat: ${title}`,
    vscode.ViewColumn.Beside,
    { enableScripts: true, retainContextWhenHidden: true },
  );

  panel.webview.html = agentChatHtml(agentKey, title);

  panel.webview.onDidReceiveMessage(async (message: any) => {
    if (message.type === "send") {
      const text: string = message.text || "";
      if (!text.trim()) return;
      panel.webview.postMessage({ type: "user", text });
      try {
        const result: string = await callMcp("spec_editor_system", {
          command: "chat",
          agent: agentKey,
          message: text,
          history: message.history || [],
          project_path: vscode.workspace.workspaceFolders?.[0]?.uri.fsPath || "",
        });
        const data: any = JSON.parse(result);
        const reply = data.reply || data.message || JSON.stringify(data);
        panel.webview.postMessage({ type: "assistant", text: reply });
      } catch (e: any) {
        panel.webview.postMessage({
          type: "assistant",
          text: `❌ Error: ${e?.message || e}`,
        });
      }
    }
    if (message.type === "loadQuestions") {
      try {
        const result: string = await callMcp("spec_editor_system", {
          command: "list_questions",
          project_path: vscode.workspace.workspaceFolders?.[0]?.uri.fsPath || "",
        });
        const data: any = JSON.parse(result);
        panel.webview.postMessage({
          type: "questions",
          questions: data.questions || [],
        });
      } catch {
        panel.webview.postMessage({ type: "questions", questions: [] });
      }
    }
  });
}

function openAgentSettings(agentKey: string): void {
  const panel: vscode.WebviewPanel = vscode.window.createWebviewPanel(
    "specEditorAgentSettings",
    `Settings: ${agentKey}`,
    vscode.ViewColumn.Beside,
    { enableScripts: true, retainContextWhenHidden: true },
  );

  panel.webview.html = agentSettingsHtml(agentKey);

  // Load details and push to webview
  (async () => {
    const details = await getAgentDetails(agentKey);
    panel.webview.postMessage({ type: "details", agent: details });
  })();
}

function agentChatHtml(agentKey: string, title: string): string {
  return `<!DOCTYPE html>
<html><head><meta charset="utf-8">
<style>
  body { font-family: var(--vscode-font-family); color: var(--vscode-foreground); padding: 12px; }
  #messages { height: calc(100vh - 120px); overflow-y: auto; margin-bottom: 8px; }
  .msg { margin: 6px 0; padding: 8px 10px; border-radius: 6px; white-space: pre-wrap; }
  .user { background: var(--vscode-button-background); color: var(--vscode-button-foreground); margin-left: 40px; }
  .assistant { background: var(--vscode-editor-background); border: 1px solid var(--vscode-panel-border); }
  .questions { background: var(--vscode-editorWidget-background); border: 1px dashed var(--vscode-panel-border); }
  .questions button { margin: 3px; }
  #input { display: flex; gap: 6px; }
  #input textarea { flex: 1; height: 48px; background: var(--vscode-input-background); color: var(--vscode-input-foreground); border: 1px solid var(--vscode-input-border); border-radius: 4px; padding: 6px; }
  button { background: var(--vscode-button-background); color: var(--vscode-button-foreground); border: none; border-radius: 4px; padding: 6px 12px; cursor: pointer; }
</style></head>
<body>
  <h3>${title}</h3>
  <div id="messages"></div>
  <div id="input">
    <textarea id="msg" placeholder="Ask ${title}… (or 'What questions and suggestions do you have?')"></textarea>
    <button id="send">Send</button>
  </div>
  <script>
    const vscode = acquireVsCodeApi();
    const history = [];
    const messagesEl = document.getElementById('messages');

    function addMsg(cls, text) {
      const div = document.createElement('div');
      div.className = 'msg ' + cls;
      div.textContent = text;
      messagesEl.appendChild(div);
      messagesEl.scrollTop = messagesEl.scrollHeight;
    }

    function renderQuestions(qs) {
      if (!qs || qs.length === 0) return;
      const div = document.createElement('div');
      div.className = 'msg questions';
      div.innerHTML = '<b>Open questions:</b>';
      qs.forEach(q => {
        const b = document.createElement('button');
        b.textContent = 'Q: ' + q.question.substring(0, 60);
        b.onclick = () => {
          document.getElementById('msg').value = 'Answer question ' + q.id + ': ' + q.question;
        };
        div.appendChild(b);
      });
      messagesEl.appendChild(div);
      messagesEl.scrollTop = messagesEl.scrollHeight;
    }

    document.getElementById('send').onclick = () => {
      const text = document.getElementById('msg').value.trim();
      if (!text) return;
      addMsg('user', text);
      history.push({ role: 'user', content: text });
      document.getElementById('msg').value = '';
      vscode.postMessage({ type: 'send', text, history });
    };
    document.getElementById('msg').addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        document.getElementById('send').click();
      }
    });

    vscode.postMessage({ type: 'loadQuestions' });

    window.addEventListener('message', (e) => {
      const m = e.data;
      if (m.type === 'user') addMsg('user', m.text);
      if (m.type === 'assistant') { addMsg('assistant', m.text); history.push({ role: 'assistant', content: m.text }); }
      if (m.type === 'questions') renderQuestions(m.questions);
    });
  </script>
</body></html>`;
}

function agentSettingsHtml(agentKey: string): string {
  return `<!DOCTYPE html>
<html><head><meta charset="utf-8">
<style>
  body { font-family: var(--vscode-font-family); color: var(--vscode-foreground); padding: 16px; }
  h2, h3 { margin-bottom: 6px; }
  .section { margin-bottom: 18px; }
  .chip { display: inline-block; background: var(--vscode-badge-background); color: var(--vscode-badge-foreground); border-radius: 10px; padding: 2px 8px; margin: 2px; font-size: 12px; }
  pre { background: var(--vscode-editor-background); border: 1px solid var(--vscode-panel-border); padding: 10px; border-radius: 6px; white-space: pre-wrap; max-height: 300px; overflow-y: auto; }
  table { border-collapse: collapse; width: 100%; }
  td, th { border: 1px solid var(--vscode-panel-border); padding: 4px 8px; text-align: left; }
</style></head>
<body>
  <h2 id="title">${agentKey}</h2>
  <div id="content">Loading…</div>
  <script>
    const vscode = acquireVsCodeApi();
    window.addEventListener('message', (e) => {
      const m = e.data;
      if (m.type !== 'details' || !m.agent) return;
      const a = m.agent;
      document.getElementById('title').textContent = a.name + ' (' + a.role + ') — ' + (a.team_name || a.team);
      let html = '';
      html += '<div class="section"><h3>Skills</h3>' +
        (a.skills && a.skills.length
          ? a.skills.map(s => '<span class="chip">' + s.name + (s.loaded ? '' : ' (not loaded)') + '</span>').join('')
          : '<i>none</i>') + '</div>';
      html += '<div class="section"><h3>Aspects</h3>' +
        (a.aspects || []).map(x => '<span class="chip">' + x + '</span>').join('') + '</div>';
      html += '<div class="section"><h3>System Prompt</h3><pre>' +
        (a.system_prompt || '(empty)') + '</pre></div>';
      const s = a.stats || {};
      html += '<div class="section"><h3>Statistics</h3><table>' +
        '<tr><th>Tasks done</th><td>' + (s.tasks_done || 0) + '</td></tr>' +
        '<tr><th>LLM calls</th><td>' + (s.llm_calls || 0) + '</td></tr>' +
        '<tr><th>Tokens in</th><td>' + (s.tokens_in || 0) + '</td></tr>' +
        '<tr><th>Tokens out</th><td>' + (s.tokens_out || 0) + '</td></tr>' +
        '</table></div>';
      document.getElementById('content').innerHTML = html;
    });
  </script>
</body></html>`;
}
