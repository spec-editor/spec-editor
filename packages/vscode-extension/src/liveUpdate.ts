/**
 * @implements COM-2077
 * @implements COM-2078
 * Pure logic of the extension's live tree updates (no VS Code dependency):
 * incremental merge of changed elements, the bounded full-reload gate, the
 * project-scoped aspects watcher test, the SSE parser and the opt-in bounded
 * asynchronous SSE trace.
 */
import * as fs from "fs";
import * as path from "path";
import * as http from "http";

export interface TreeElement {
  id: string;
  aspect?: string;
  [key: string]: unknown;
}

/**
 * @implements COM-2077
 * Operation apply_tree_update: merge only the changed elements into the loaded
 * list (replace by id, append when new). Returns the new list and the aspects
 * whose subtree changed, so the caller refreshes just those nodes.
 */
export function applyTreeUpdate(
  elements: TreeElement[],
  changed: TreeElement[],
): { elements: TreeElement[]; aspects: string[] } {
  const next = elements.slice();
  const aspects = new Set<string>();
  for (const el of changed) {
    const i = next.findIndex((e) => e.id === el.id);
    if (i >= 0) {
      if (next[i].aspect) aspects.add(next[i].aspect as string);
      next[i] = el;
    } else {
      next.push(el);
    }
    if (el.aspect) aspects.add(el.aspect);
  }
  return { elements: next, aspects: [...aspects] };
}

/** Timer pair the gate defers with; injectable together with the clock. */
export interface ReloadTimers {
  set(fn: () => void, delayMs: number): unknown;
  clear(handle: unknown): void;
}

/**
 * @implements COM-2077
 * Allows a full reload at most once per interval and never while a node expands.
 */
export class ReloadGate {
  private last = -Infinity;
  private expanding = 0;
  private running = false;
  private expansionWaiters: Array<() => void> = [];
  private disposed = false;
  private timer: unknown;
  private pending: { run: () => Promise<void>; promise: Promise<void>; resolve: () => void; reject: (error: unknown) => void } | undefined;
  constructor(
    private intervalMs: number,
    private readonly now: () => number = Date.now,
    private readonly timers: ReloadTimers = { set: setTimeout, clear: clearTimeout },
  ) {}

  beginExpand(): void {
    this.expanding++;
  }

  endExpand(): void {
    if (this.expanding > 0) this.expanding--;
    if (!this.expanding) this.expansionWaiters.splice(0).forEach((resolve) => resolve());
    this.schedule();
  }

  whenNotExpanding(): Promise<void> {
    return this.expanding ? new Promise((resolve) => this.expansionWaiters.push(resolve)) : Promise.resolve();
  }

  setInterval(intervalMs: number): void {
    this.intervalMs = intervalMs;
    this.schedule();
  }

  /** Coalesce requests and retain a denied request until it can run. */
  request(run: () => Promise<void>): Promise<void> {
    if (this.disposed) return Promise.resolve();
    if (!this.pending) {
      let resolve!: () => void;
      let reject!: (error: unknown) => void;
      const promise = new Promise<void>((ok, fail) => { resolve = ok; reject = fail; });
      this.pending = { run, promise, resolve, reject };
    }
    const promise = this.pending.promise;
    this.schedule();
    return promise;
  }

  dispose(): void {
    this.disposed = true;
    if (this.timer) this.timers.clear(this.timer);
    this.pending?.resolve();
    this.pending = undefined;
    this.expansionWaiters.splice(0).forEach((resolve) => resolve());
  }

  private schedule(): void {
    if (this.timer) this.timers.clear(this.timer);
    this.timer = undefined;
    if (this.disposed || !this.pending || this.running || this.expanding) return;
    const delay = this.intervalMs - (this.now() - this.last);
    if (delay > 0) {
      this.timer = this.timers.set(() => this.schedule(), delay);
      return;
    }
    const pending = this.pending;
    this.pending = undefined;
    this.tryReload();
    this.running = true;
    // Start immediately so no other request can enter before the gate closes.
    void (async () => {
      try { await pending.run(); pending.resolve(); }
      catch (error) { pending.reject(error); }
      // The interval also restarts when the reload ends, so the next one starts
      // at least a full interval after this one started, even when the clock
      // ticked between the gate opening and the reload's first statement.
      finally { this.last = this.now(); this.running = false; this.schedule(); }
    })();
  }

  /** True (and the interval restarts) when a full reload may run now. */
  tryReload(): boolean {
    const t = this.now();
    if (this.expanding > 0 || t - this.last < this.intervalMs) return false;
    this.last = t;
    return true;
  }
}

/**
 * @implements COM-2078
 * Operation watch_project_aspects: the watcher is rooted at the project's own
 * aspects folder (not the project), so writes elsewhere in the project, such
 * as the runtime databases, run folders and verify copies, never reach it and
 * cannot delay its events (see watchAspectsFolder). The glob is relative to
 * that folder.
 */
export const PROJECT_ASPECTS_GLOB = "**/*.md";

/** True when `file` is a markdown file inside `<projectPath>/aspects`. */
export function isProjectAspectsFile(projectPath: string, file: string): boolean {
  const rel = path.relative(path.join(projectPath, "aspects"), file);
  return rel !== "" && rel !== ".." && !rel.startsWith(".." + path.sep) && !path.isAbsolute(rel) && file.endsWith(".md");
}

interface AspectsWatcher {
  onDidCreate(listener: (uri: { fsPath: string }) => void): unknown;
  onDidChange(listener: (uri: { fsPath: string }) => void): unknown;
  onDidDelete(listener: (uri: { fsPath: string }) => void): unknown;
  dispose(): void;
}

/**
 * @implements COM-2078
 * A recursive OS watch of the aspects folder itself. VS Code serves an
 * extension's recursive watcher inside a workspace folder from the shared
 * workspace watcher rooted at the project, so runtime database and copy writes
 * share its pipeline and delayed own-file events by up to a minute.
 * Until the folder exists, its parent is watched for it to appear.
 */
export function watchAspectsFolder(aspectsDir: string): AspectsWatcher {
  type Listener = (uri: { fsPath: string }) => void;
  const listeners: Record<"create" | "change" | "delete", Listener[]> = { create: [], change: [], delete: [] };
  const emit = (kind: keyof typeof listeners, file: string) => listeners[kind].forEach((fn) => fn({ fsPath: file }));
  let watcher: fs.FSWatcher | undefined;
  let disposed = false;
  const start = (): void => {
    if (disposed) return;
    try {
      watcher = fs.watch(aspectsDir, { recursive: true }, (event, name) => {
        if (!name) return;
        const file = path.join(aspectsDir, name.toString());
        emit(event === "change" ? "change" : fs.existsSync(file) ? "create" : "delete", file);
      });
    } catch {
      try {
        watcher = fs.watch(path.dirname(aspectsDir), (_event, name) => {
          if (name?.toString() !== path.basename(aspectsDir) || !fs.existsSync(aspectsDir)) return;
          watcher?.close();
          start();
        });
      } catch { watcher = undefined; return; }
    }
    watcher.on("error", () => watcher?.close());
  };
  start();
  return {
    onDidCreate: (fn: Listener) => listeners.create.push(fn),
    onDidChange: (fn: Listener) => listeners.change.push(fn),
    onDidDelete: (fn: Listener) => listeners.delete.push(fn),
    dispose: () => { disposed = true; watcher?.close(); watcher = undefined; },
  };
}

/** @implements COM-2078 — reports the changed files; COM-2077 reads only those elements. */
export class ProjectAspectsWatcher {
  private watcher: AspectsWatcher | undefined;
  private timer: ReturnType<typeof setTimeout> | undefined;
  private project: string | undefined;
  private files = new Set<string>();

  get projectPath(): string | undefined { return this.project; }
  constructor(
    private readonly create: (aspectsDir: string, glob: string) => AspectsWatcher,
    private readonly refresh: (files: string[]) => void,
    private readonly debounceMs = 1000,
  ) {}

  setProject(project: string | undefined): void {
    this.dispose();
    if (!project) return;
    this.project = project;
    const watcher = this.watcher = this.create(path.join(project, "aspects"), PROJECT_ASPECTS_GLOB);
    const changed = (uri: { fsPath: string }) => {
      if (this.watcher !== watcher || !isProjectAspectsFile(project, uri.fsPath)) return;
      this.files.add(uri.fsPath);
      if (this.timer) clearTimeout(this.timer);
      this.timer = setTimeout(() => {
        this.timer = undefined;
        const files = [...this.files];
        this.files.clear();
        this.refresh(files);
      }, this.debounceMs);
    };
    watcher.onDidCreate(changed);
    watcher.onDidChange(changed);
    watcher.onDidDelete(changed);
  }

  dispose(): void {
    this.watcher?.dispose();
    this.watcher = undefined;
    this.project = undefined;
    if (this.timer) clearTimeout(this.timer);
    this.timer = undefined;
    this.files.clear();
  }
}

/** Direct notifications use the resolved model path, which may be a subfolder. */
export function isProjectEvent(project: string | undefined, data: unknown): boolean {
  if (!project || !data || typeof data !== "object") return true;
  const eventProject = (data as { project_path?: unknown }).project_path;
  return typeof eventProject !== "string" || !eventProject
    || path.resolve(eventProject) === path.resolve(project);
}

/** The current server event schema, shared by the direct and journal SSE paths. */
export function changedElementIds(data: unknown): string[] {
  if (!data || typeof data !== "object") return [];
  const payload = data as { elementId?: unknown; sourceId?: unknown; targetId?: unknown };
  return [...new Set([payload.elementId, payload.sourceId, payload.targetId]
    .filter((id): id is string => typeof id === "string" && id.length > 0))];
}

export interface SseEvent {
  type: string;
  data: string;
}

/** Incremental SSE parser: keeps a partial event across chunks, yields each once. */
export class SseParser {
  private buffer = "";
  private type = "message";
  private data: string[] = [];

  feed(chunk: string): SseEvent[] {
    this.buffer += chunk;
    const lines = this.buffer.split("\n");
    this.buffer = lines.pop() ?? "";
    const out: SseEvent[] = [];
    for (const raw of lines) {
      const line = raw.replace(/\r$/, "");
      if (line.startsWith("event:")) this.type = line.slice(6).replace(/^ /, "");
      else if (line.startsWith("data:")) this.data.push(line.slice(5).replace(/^ /, ""));
      else if (line === "") {
        if (this.data.length) out.push({ type: this.type || "message", data: this.data.join("\n") });
        this.type = "message";
        this.data = [];
      }
    }
    return out;
  }
}

/** @implements COM-2079 — one live stream, one parser, one dispatch per event. */
export class SseConnection {
  private request: http.ClientRequest | undefined;
  private url: string | undefined;
  private timer: ReturnType<typeof setTimeout> | undefined;
  private disposed = false;
  private connected = false;
  constructor(
    private readonly handle: (event: SseEvent) => void,
    private readonly log: (level: string, message: string) => void,
    private readonly get: typeof http.get = http.get,
    private readonly reconnectMs = 5000,
    private readonly reconnected: () => void = () => {},
  ) {}

  schedule(url: string, delay: number): void {
    if (this.disposed || (this.request && this.url === url)) return;
    if (this.timer) clearTimeout(this.timer);
    this.timer = setTimeout(() => this.connect(url), delay);
  }

  connect(url: string): void {
    if (this.disposed || (this.request && this.url === url)) return;
    if (this.timer) clearTimeout(this.timer);
    this.timer = undefined;
    const old = this.request;
    this.request = undefined;
    old?.destroy();
    this.url = url;
    this.log("INFO", `SSE: connecting to ${url}`);
    const req = this.get(url, (res) => {
      if (this.disposed || this.request !== req) { res.destroy(); return; }
      if (res.statusCode !== 200) { res.resume(); return; }
      this.log("OK", `SSE: connected (status ${res.statusCode})`);
      // @implements COM-2077 — only a connection after an earlier one is a reconnect.
      if (this.connected) this.reconnected();
      this.connected = true;
      const parser = new SseParser();
      // Node's decoder retains partial UTF-8 characters across Buffer chunks.
      res.setEncoding("utf8");
      res.on("data", (chunk: string) => {
        if (this.disposed || this.request !== req) return;
        for (const event of parser.feed(chunk)) {
          if (this.disposed || this.request !== req) break;
          try { this.handle(event); }
          catch (error) { this.log("WARN", `SSE: event error ${String(error)}`); }
        }
      });
      res.on("error", (error) => {
        this.log("WARN", `SSE: stream error ${error.message}`);
        req.destroy();
      });
    });
    this.request = req;
    req.on("error", (error) => this.log("WARN", `SSE: connect failed ${error.message}`));
    req.on("close", () => {
      if (this.request !== req) return;
      this.request = undefined;
      this.schedule(url, this.reconnectMs);
    });
  }

  dispose(): void {
    this.disposed = true;
    if (this.timer) clearTimeout(this.timer);
    const req = this.request;
    this.request = undefined;
    req?.destroy();
  }
}

/**
 * @implements COM-2079
 * Opt-in SSE trace: one capped file and a bounded asynchronous write queue.
 */
export class SseTrace {
  private chain: Promise<void> = Promise.resolve();
  private size: number | undefined;
  private queuedBytes = 0;
  constructor(
    private readonly file: string,
    private enabled = false,
    private readonly maxBytes = 1024 * 1024,
  ) {}

  setEnabled(enabled: boolean): void { this.enabled = enabled; }

  write(line: string): Promise<void> {
    if (!this.enabled) return this.chain;
    // Keep each event on one line and reserve its terminator even when capped.
    // Limit the input before escaping so an oversized event cannot grow the queue.
    const payload = Buffer.from(line.replace(/\r?\n$/, "").slice(0, this.maxBytes)
      .replace(/\r/g, "\\r").replace(/\n/g, "\\n"));
    let end = Math.min(payload.length, this.maxBytes - 1);
    // A cut through a multibyte character must exclude its leading byte too.
    while (end > 0 && (payload[end] & 0xc0) === 0x80) end--;
    const record = Buffer.concat([payload.subarray(0, end), Buffer.from("\n")]);
    if (this.queuedBytes + record.length > this.maxBytes) return this.chain;
    this.queuedBytes += record.length;
    this.chain = this.chain.then(() => this.append(record))
      .catch(() => { this.size = undefined; })
      .finally(() => { this.queuedBytes -= record.length; });
    return this.chain;
  }

  private async append(record: Buffer): Promise<void> {
    const bytes = record.length;
    if (this.size === undefined) {
      this.size = await fs.promises.stat(this.file).then((s) => s.size, () => 0);
    }
    if (this.size + bytes > this.maxBytes) {
      await fs.promises.writeFile(this.file, record);
      this.size = bytes;
    } else {
      await fs.promises.appendFile(this.file, record);
      this.size += bytes;
    }
  }
}
