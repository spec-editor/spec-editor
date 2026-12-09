/** @implements COM-2077, COM-2078, COM-2079 */
"use strict";
const assert = require("assert").strict;
const fs = require("fs");
const os = require("os");
const path = require("path");
const lu = require("../../dist/liveUpdate.test.js");
const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const Module = require("node:module");
const { buildSync } = require("esbuild");

// Exercise the production provider with VS Code's small tree API surface.
function treeHarness(elements) {
  class Emitter {
    listeners = [];
    event = (fn) => { this.listeners.push(fn); return { dispose() {} }; };
    fire = (item) => this.listeners.forEach((fn) => fn(item));
  }
  const vscode = {
    EventEmitter: Emitter,
    TreeItem: class { constructor(label, collapsibleState) { Object.assign(this, { label, collapsibleState }); } },
    TreeItemCollapsibleState: { None: 0, Collapsed: 1, Expanded: 2 },
    workspace: { getConfiguration: () => ({ get: (_key, value) => value }) },
    commands: { executeCommand: async () => {} },
  };
  const compiled = buildSync({ entryPoints: [path.join(__dirname, "../specTree.ts")], bundle: true,
    platform: "node", format: "cjs", external: ["vscode"], write: false }).outputFiles[0].text;
  const mod = new Module(__filename);
  mod.require = (name) => name === "vscode" ? vscode : require(name);
  mod._compile(compiled, __filename);
  const state = new Map();
  const reads = [];
  const changes = [];
  const view = { message: undefined, reveal: async () => {} };
  const host = {
    workspaceState: { get: (key) => state.get(key), update: async (key, value) => state.set(key, value) },
    treeView: () => view, log() {},
    callMcp: async (name, args) => {
      reads.push({ name, args, at: Date.now() });
      if (name === "get_methodology") return JSON.stringify({ aspects: [{ name: "modules" }] });
      if (name === "list_all_elements") return JSON.stringify({ elements });
      const el = elements.find((e) => e.id === args.element_id);
      return JSON.stringify(el || { error: "missing" });
    },
  };
  const provider = new mod.exports.SpecTreeProvider(host);
  provider.reloadGate = new lu.ReloadGate(35);
  provider.onDidChangeTreeData((item) => changes.push(item));
  return { provider, reads, changes, elements, host };
}

describe("apply_tree_update", () => {
  /** @implements COM-2077 — exercise the same file-change entry point as the watcher. */
  it("file change reads only COM-1711, skips element_updated changes and preserves expansion", async () => {
    const project = fs.mkdtempSync(path.join(os.tmpdir(), "se-tree-file-"));
    const file = path.join(project, "aspects/modules/MOD-004/COM-1711.md");
    fs.mkdirSync(path.dirname(file), { recursive: true });
    const h = treeHarness([
      { id: "MOD-004", aspect: "modules", title: "Parent", children: ["COM-1711"] },
      { id: "COM-1711", aspect: "modules", title: "Before", parent: "MOD-004", children: ["COM-2"] },
      { id: "COM-2", aspect: "modules", title: "Grandchild", parent: "COM-1711" },
    ]);
    const p = h.provider;
    try {
      await p.loadElements();
      const [aspect] = await p.getChildren();
      const [parent] = await p.getChildren(aspect);
      const [child] = await p.getChildren(parent);
      p.setExpanded(parent, true); p.setExpanded(child, true);
      h.reads.length = 0;
      fs.writeFileSync(file, "---\nid: COM-1711\ntitle: From disk\n---\n");
      h.elements[1] = { ...h.elements[1], title: "From disk" };
      await p.applyFileChange(file);
      assert.deepEqual(h.reads.map(({ name, args }) => [name, args]),
        [["read_element", { element_id: "COM-1711" }]]);
      assert.match(child.label, /From disk/);
      assert.equal((await p.getChildren(parent))[0], child);
      assert.equal(child.collapsibleState, 2);
      assert.equal(parent.collapsibleState, 2);

      fs.writeFileSync(file, "---\nid: COM-1711\ntitle: From SSE\n---\n");
      // Fix the timestamp to avoid depending on filesystem clock precision.
      fs.utimesSync(file, new Date(1000), new Date(1000));
      h.elements[1] = { ...h.elements[1], title: "From SSE" };
      await p.applyUpdate({ elementId: "COM-1711", source: "journal", action: "updated" });
      h.reads.length = 0;
      await p.applyFileChange(file);
      await p.applyFileChange(file);
      assert.deepEqual(h.reads, [], "element_updated already read this change");
      assert.match(child.label, /From SSE/);

      fs.writeFileSync(file, "---\nid: COM-1711\ntitle: Later disk edit\n---\n");
      const later = new Date(Date.now() + 1000);
      fs.utimesSync(file, later, later);
      h.elements[1] = { ...h.elements[1], title: "Later disk edit" };
      await p.applyFileChange(file);
      assert.deepEqual(h.reads.map(({ name, args }) => [name, args]),
        [["read_element", { element_id: "COM-1711" }]]);
      assert.match(child.label, /Later disk edit/);
    } finally {
      p.reloadGate.dispose();
      fs.rmSync(project, { recursive: true, force: true });
    }
  });
  it("never starts a full load for a failed read, an event without ids or a change during a load", async () => {
    const h = treeHarness([
      { id: "MOD-1", aspect: "modules", title: "Parent", children: ["COM-1"] },
      { id: "COM-1", aspect: "modules", title: "Child", parent: "MOD-1" },
    ]);
    const p = h.provider;
    try {
      await p.loadElements();
      p.reloadGate.setInterval(0);
      await p.applyUpdate({ elementId: "MISSING" });
      await p.applyUpdate({});
      await pause(10);
      assert.equal(h.reads.filter((r) => r.name === "list_all_elements").length, 1);
      assert.equal(p.elements.length, 2);
      const original = h.host.callMcp;
      let resolveSnapshot;
      h.host.callMcp = (name, args) => name === "list_all_elements"
        ? (h.reads.push({ name }), new Promise((resolve) => { resolveSnapshot = resolve; })) : original(name, args);
      const snapshot = JSON.stringify({ elements: h.elements });
      const loading = p.loadElements();
      p.removeElement("COM-1");
      h.elements.push({ id: "COM-2", aspect: "modules", title: "Added", parent: "MOD-1" });
      await p.applyUpdate({ elementId: "COM-2" });
      resolveSnapshot(snapshot);
      await loading;
      await pause(10);
      assert.deepEqual(p.elements.map((el) => el.id), ["MOD-1", "COM-2"]);
      assert.deepEqual(p.elements[0].children, ["COM-2"]);
      assert.equal(h.reads.filter((r) => r.name === "list_all_elements").length, 2);
    } finally { p.reloadGate.dispose(); }
  });
  it("reports a reconnect, not the first connection, so only it reloads the tree", async () => {
    const { EventEmitter } = require("node:events");
    const requests = [];
    let reconnects = 0;
    const client = new lu.SseConnection(() => {}, () => {}, (_url, connected) => {
      const req = new EventEmitter();
      req.destroy = () => {};
      req.open = () => {
        const response = Object.assign(new EventEmitter(), { statusCode: 200, setEncoding() {} });
        connected(response);
      };
      requests.push(req);
      return req;
    }, 5, () => reconnects++);
    try {
      client.connect("http://one/events");
      requests[0].open();
      assert.equal(reconnects, 0);
      requests[0].emit("close");
      await pause(20);
      requests[1].open();
      assert.equal(reconnects, 1);
    } finally { client.dispose(); }
  });
  it("replaces by id and reports only changed aspects", () => {
    const r = lu.applyTreeUpdate(
      [{ id: "A-1", aspect: "a", t: 1 }, { id: "B-1", aspect: "b" }],
      [{ id: "A-1", aspect: "a", t: 2 }, { id: "A-2", aspect: "a" }],
    );
    assert.deepEqual(r.aspects, ["a"]);
    assert.equal(r.elements.length, 3);
    assert.equal(r.elements[0].t, 2);
  });
  it("allows one full reload per interval, none while expanding", () => {
    let t = 1000;
    const g = new lu.ReloadGate(100, () => t);
    assert.equal(g.tryReload(), true);
    t += 50;
    assert.equal(g.tryReload(), false);
    t += 100;
    g.beginExpand();
    assert.equal(g.tryReload(), false);
    g.endExpand();
    assert.equal(g.tryReload(), true);
  });
  it("coalesces and defers denied reloads without polling or reloading on expansion", async () => {
    const g = new lu.ReloadGate(35);
    const starts = [];
    const run = async () => { starts.push(Date.now()); };
    g.beginExpand();
    g.beginExpand();
    const pending = Array.from({ length: 20 }, () => g.request(run));
    await pause(10);
    assert.equal(starts.length, 0);
    g.endExpand();
    assert.equal(starts.length, 0);
    g.endExpand();
    await Promise.all(pending);
    assert.equal(starts.length, 1);
    await Promise.all(Array.from({ length: 20 }, () => g.request(run)));
    assert.equal(starts.length, 2);
    assert.ok(starts[1] - starts[0] >= 35);
    g.beginExpand(); g.endExpand();
    await pause(40);
    assert.equal(starts.length, 2);
    g.dispose();
  });
  it("defers a denied reload on an injected clock and runs it once after the interval", async () => {
    let t = 1000;
    const tasks = [];
    const g = new lu.ReloadGate(100, () => t, {
      set: (fn, delay) => { const h = { fn, at: t + delay }; tasks.push(h); return h; },
      clear: (h) => { const i = tasks.indexOf(h); if (i >= 0) tasks.splice(i, 1); },
    });
    const advance = async (ms) => {
      t += ms;
      for (const h of tasks.filter((x) => x.at <= t)) { tasks.splice(tasks.indexOf(h), 1); h.fn(); }
      await Promise.resolve(); await Promise.resolve();
    };
    let runs = 0;
    const run = async () => { runs++; };
    await g.request(run);
    assert.equal(runs, 1);
    g.beginExpand();
    const denied = [g.request(run), g.request(run)];
    await advance(500);
    assert.equal(runs, 1, "none during expansion");
    g.endExpand();
    await Promise.all(denied);
    assert.equal(runs, 2, "coalesced and run once");
    const again = g.request(run);
    await advance(99);
    assert.equal(runs, 2, "still inside the interval");
    await advance(1);
    await again;
    assert.equal(runs, 3);
    await advance(10000);
    assert.equal(tasks.length, 0, "no polling");
    g.dispose();
  });
  it("updates a nested element and relationship endpoints using the server payloads, preserving item identities and expansion", async () => {
    const h = treeHarness([
      { id: "MOD-1", aspect: "modules", title: "Parent", children: ["COM-1"] },
      { id: "COM-1", aspect: "modules", title: "Before", parent: "MOD-1", children: ["COM-2"] },
      { id: "COM-2", aspect: "modules", title: "Grandchild", parent: "COM-1" },
    ]);
    const p = h.provider;
    try {
      await p.loadElements();
      const [aspect] = await p.getChildren();
      const [parent] = await p.getChildren(aspect);
      p.setExpanded(aspect, true); p.setExpanded(parent, true);
      const [child] = await p.getChildren(parent);
      p.setExpanded(child, true);
      h.elements[1] = { ...h.elements[1], title: "After" };
      h.changes.length = 0;
      await p.applyUpdate({ elementId: "COM-1", source: "journal", action: "updated" });
      assert.equal(h.changes.length, 1);
      assert.equal(h.changes[0], child);
      assert.match(child.label, /After/);
      assert.equal(child.collapsibleState, 2);
      assert.equal((await p.getChildren(parent))[0], child);
      assert.equal(p.getParent(child), parent);
      assert.equal(parent.collapsibleState, 2);
      await p.applyUpdate({ sourceId: "COM-1", targetId: "COM-2", action: "add_relationship" });
      assert.deepEqual(h.reads.filter((r) => r.name === "read_element").map((r) => r.args.element_id), ["COM-1", "COM-1", "COM-2"]);
      assert.equal(h.reads.filter((r) => r.name === "list_all_elements").length, 1);
      assert.ok(h.changes.every(Boolean), "no root invalidation for ordinary updates");
      await p.loadElements();
      assert.equal((await p.getChildren(aspect))[0], parent);
      assert.equal((await p.getChildren(parent))[0], child);
      assert.equal(child.collapsibleState, 2);
    } finally { p.reloadGate.dispose(); }
  });
  it("handles deletion and creation locally, including the last aspect and the empty tree message", async () => {
    const h = treeHarness([{ id: "MOD-1", aspect: "modules", title: "One" }]);
    const p = h.provider;
    try {
      await p.loadElements();
      await p.getChildren();
      await p.applyUpdate({ elementId: "MOD-1", action: "delete_element" });
      assert.equal(p.elements.length, 0);
      assert.deepEqual(await p.getChildren(), []);
      h.elements.push({ id: "COM-3", aspect: "modules", title: "New" });
      await p.applyUpdate({ elementId: "COM-3", action: "write_element" });
      assert.equal(p.elements.length, 1);
      assert.equal(h.changes.at(-1), undefined, "recreating the last aspect invalidates the root even when its heading was cached");
      assert.equal(h.reads.filter((r) => r.name === "list_all_elements").length, 1);
    } finally { p.reloadGate.dispose(); }
  });
  it("gates every provider load and retains a pending reload until expansion ends", async () => {
    const h = treeHarness([]);
    const p = h.provider;
    try {
      await p.loadElements();
      p.reloadGate.beginExpand();
      const loads = Array.from({ length: 25 }, () => p.loadElements());
      await pause(45);
      assert.equal(h.reads.filter((r) => r.name === "list_all_elements").length, 1);
      p.reloadGate.endExpand();
      await Promise.all(loads);
      const full = h.reads.filter((r) => r.name === "list_all_elements");
      assert.equal(full.length, 2);
      assert.ok(full[1].at - full[0].at >= 35);
      await p.getChildren();
      assert.equal(h.reads.filter((r) => r.name === "list_all_elements").length, 2);
    } finally { p.reloadGate.dispose(); }
  });
  it("defers a full-load result that returns during expansion and preserves a newer incremental update", async () => {
    const h = treeHarness([{ id: "MOD-1", aspect: "modules", title: "Before" }]);
    const p = h.provider;
    let resolveSnapshot;
    try {
      await p.loadElements();
      p.reloadGate.setInterval(0);
      const original = h.host.callMcp;
      h.host.callMcp = (name, args) => name === "list_all_elements"
        ? new Promise((resolve) => { resolveSnapshot = resolve; }) : original(name, args);
      const loading = p.loadElements();
      p.reloadGate.beginExpand();
      resolveSnapshot(JSON.stringify({ elements: [{ id: "MOD-1", aspect: "modules", title: "Snapshot" }] }));
      await pause(10);
      assert.equal(p.elements[0].title, "Before", "no full refresh while expanding");
      h.elements[0] = { ...h.elements[0], title: "Newest event" };
      await p.applyUpdate({ elementId: "MOD-1" });
      p.reloadGate.setInterval(1000);
      p.reloadGate.endExpand();
      await loading;
      assert.equal(p.elements[0].title, "Newest event", "an older snapshot cannot overwrite the event");
    } finally { p.reloadGate.dispose(); }
  });
});

describe("watch_project_aspects", () => {
  it("lets the native acceptance probe settle the production watcher debounce", async () => {
    const { waitForTreeReload } = require("./tree-incremental-test");
    const loads = [];
    let changed;
    const watcher = new lu.ProjectAspectsWatcher(() => ({
      onDidCreate() {}, onDidDelete() {},
      onDidChange(listener) { changed = listener; }, dispose() {},
    }), () => loads.push(Date.now()), 15);
    watcher.setProject("/p");
    try {
      await waitForTreeReload(async () => loads, 0,
        () => changed({ fsPath: "/p/aspects/A.md" }), "own aspects file refreshes",
        { timeout: 200, touchIntervalMs: 50, pollMs: 2 });
      assert.equal(loads.length, 1);
    } finally { watcher.dispose(); }
  });
  it("accepts only the project's own aspects markdown", () => {
    assert.equal(lu.isProjectAspectsFile("/p", "/p/aspects/x/A-1.md"), true);
    assert.equal(lu.isProjectAspectsFile("/p", "/p/e2e/run/aspects/x/A-1.md"), false);
    assert.equal(lu.isProjectAspectsFile("/p", "/q/aspects/A-1.md"), false);
    assert.equal(lu.isProjectAspectsFile("/p", "/p/aspects-copy/A-1.md"), false);
    assert.equal(lu.isProjectAspectsFile("/p", "/p/aspects/../A-1.md"), false);
    assert.equal(lu.isProjectAspectsFile("/p", "/p/aspects/..notes/A-1.md"), true);
  });
  it("wires all watcher events only to the current project and cancels pending refreshes on rebind or dispose", async () => {
    const watchers = [];
    let refreshes = 0;
    const w = new lu.ProjectAspectsWatcher((project, glob) => {
      const handlers = {};
      const watcher = { project, glob, handlers, disposed: false,
        onDidCreate: (fn) => { handlers.create = fn; },
        onDidChange: (fn) => { handlers.change = fn; },
        onDidDelete: (fn) => { handlers.delete = fn; },
        dispose() { this.disposed = true; } };
      watchers.push(watcher);
      return watcher;
    }, () => refreshes++, 10);
    try {
      w.setProject("/p");
      assert.equal(w.projectPath, "/p");
      assert.equal(watchers[0].project, path.join("/p", "aspects"));
      assert.equal(watchers[0].glob, "**/*.md");
      for (const file of ["/p/e2e/runs/one/aspects/A.md", "/p/.verify/aspects/A.md", "/q/aspects/A.md"]) {
        watchers[0].handlers.change({ fsPath: file });
      }
      await pause(20);
      assert.equal(refreshes, 0);
      for (const handler of Object.values(watchers[0].handlers)) handler({ fsPath: "/p/aspects/modules/A.md" });
      await pause(20);
      assert.equal(refreshes, 1);
      watchers[0].handlers.change({ fsPath: "/p/aspects/modules/A.md" });
      w.setProject("/q");
      assert.equal(w.projectPath, "/q");
      assert.equal(watchers[0].disposed, true);
      watchers[0].handlers.change({ fsPath: "/p/aspects/modules/A.md" });
      await pause(20);
      assert.equal(refreshes, 1);
      watchers[1].handlers.delete({ fsPath: "/q/aspects/A.md" });
      await pause(20);
      assert.equal(refreshes, 2);
      watchers[1].handlers.create({ fsPath: "/q/aspects/B.md" });
      w.dispose();
      assert.equal(w.projectPath, undefined);
      await pause(20);
      assert.equal(refreshes, 2);
    } finally { w.dispose(); }
  });
  it("watches the real aspects folder itself: copies are silent, own files and a late folder refresh", async function () {
    this.timeout(20_000);
    const project = fs.mkdtempSync(path.join(os.tmpdir(), "se-aspects-"));
    const write = (rel) => {
      fs.mkdirSync(path.dirname(path.join(project, rel)), { recursive: true });
      fs.writeFileSync(path.join(project, rel), `${Date.now()}\n`);
    };
    let refreshes = 0;
    const w = new lu.ProjectAspectsWatcher(lu.watchAspectsFolder, () => refreshes++, 20);
    const refreshed = async (count) => {
      for (const deadline = Date.now() + 5000; Date.now() < deadline && refreshes < count;) await pause(20);
      assert.ok(refreshes >= count, `${refreshes} refreshes, expected ${count}`);
      await pause(300);
      return refreshes;
    };
    try {
      // No aspects folder yet: its creation is picked up from the parent.
      w.setProject(project);
      await pause(200);
      write("aspects/modules/A.md");
      await pause(500);
      write("aspects/modules/A.md");
      const settled = await refreshed(1);
      for (const copy of ["packages/e2e/runs/copy", ".verify/copy"]) write(`${copy}/aspects/modules/B.md`);
      write("runtime/events.db");
      await pause(500);
      assert.equal(refreshes, settled, "writes outside the own aspects folder refresh nothing");
      fs.appendFileSync(path.join(project, "aspects/modules/A.md"), "own\n");
      assert.equal(await refreshed(settled + 1), settled + 1);
      w.dispose();
      write("aspects/modules/A.md");
      await pause(300);
      assert.equal(refreshes, settled + 1);
    } finally {
      w.dispose();
      fs.rmSync(project, { recursive: true, force: true });
    }
  });
});

describe("trace_sse_events", () => {
  it("accepts events for the opened model, including a project in a workspace subfolder", () => {
    const project = "/workspace/spec-editor";
    assert.equal(lu.isProjectEvent(project, { project_path: project }), true);
    assert.equal(lu.isProjectEvent(project, { project_path: project + "/." }), true);
    assert.equal(lu.isProjectEvent(project, { source: "journal", elementId: "A" }), true);
    assert.equal(lu.isProjectEvent(project, { project_path: "/workspace/.verify/spec-editor" }), false);
    assert.equal(lu.isProjectEvent(project, { project_path: "/workspace" }), false);
  });
  it("keeps one connection and one event dispatch through reconnects, rejecting retired streams", async () => {
    const { EventEmitter } = require("node:events");
    const requests = [];
    const handled = [];
    const client = new lu.SseConnection((event) => handled.push(event), () => {}, (url, connected) => {
      const req = new EventEmitter();
      req.url = url;
      req.destroy = () => req.emit("close");
      req.open = () => {
        const response = new EventEmitter();
        response.statusCode = 200;
        response.setEncoding = (encoding) => { assert.equal(encoding, "utf8"); };
        response.destroy = () => {};
        connected(response);
        return response;
      };
      requests.push(req);
      return req;
    }, 10);
    try {
      client.connect("http://one/events");
      client.connect("http://one/events");
      client.schedule("http://one/events", 0);
      assert.equal(requests.length, 1);
      const first = requests[0].open();
      first.emit("data", 'event: element_updated\ndata: {"elementId":"A"}\n');
      first.emit("data", '\n');
      assert.equal(handled.length, 1);
      requests[0].emit("close");
      await pause(20);
      assert.equal(requests.length, 2);
      const second = requests[1].open();
      first.emit("data", 'event: element_updated\ndata: {"elementId":"stale"}\n\n');
      second.emit("data", 'event: relationship_updated\ndata: {"sourceId":"A","targetId":"B"}\n\n');
      assert.equal(handled.length, 2);
      client.connect("http://two/events");
      assert.equal(requests.length, 3);
      second.emit("data", 'event: element_updated\ndata: {"elementId":"stale"}\n\n');
      client.dispose();
      await pause(20);
      assert.equal(requests.length, 3);
      assert.equal(handled.length, 2);
    } finally { client.dispose(); }
  });
  it("handles each event once across chunks", () => {
    const p = new lu.SseParser();
    assert.deepEqual(p.feed("event: element_updated\nda"), []);
    assert.deepEqual(p.feed('ta: {"id":"A"}\n\n'), [{ type: "element_updated", data: '{"id":"A"}' }]);
    assert.deepEqual(p.feed(""), []);
    const events = p.feed(': heartbeat\r\nevent: relationship_updated\r\ndata: {\r\ndata: "sourceId":"A"}\r\n\r\ndata: hello\n\n');
    assert.deepEqual(events, [{ type: "relationship_updated", data: '{\n"sourceId":"A"}' }, { type: "message", data: "hello" }]);
    assert.deepEqual(p.feed("\n"), []);
  });
  it("stops dispatching a buffered batch when the callback retires the stream", () => {
    const { EventEmitter } = require("node:events");
    const handled = [];
    let connected;
    const client = new lu.SseConnection((event) => {
      handled.push(event);
      client.dispose();
    }, () => {}, (_url, open) => {
      connected = open;
      const request = new EventEmitter();
      request.destroy = () => {};
      return request;
    });
    try {
      client.connect("http://one/events");
      const response = new EventEmitter();
      response.statusCode = 200;
      response.setEncoding = () => {};
      connected(response);
      response.emit("data", 'event: element_updated\ndata: {"elementId":"A"}\n\nevent: element_updated\ndata: {"elementId":"B"}\n\n');
      assert.deepEqual(handled, [{ type: "element_updated", data: '{"elementId":"A"}' }]);
    } finally { client.dispose(); }
  });
  it("is off by default and bounded when on", async () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "sse-"));
    const off = path.join(dir, "off.log");
    await new lu.SseTrace(off, false, 100).write("x\n");
    assert.equal(fs.existsSync(off), false);
    const on = path.join(dir, "on.log");
    const t = new lu.SseTrace(on, true, 20);
    for (let i = 0; i < 10; i++) t.write("0123456789\n");
    await t.write("end\n");
    assert.ok(fs.statSync(on).size <= 20);
  });
  it("caps oversized events and preexisting files, writes asynchronously, and records an event at most once", async () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "sse-bound-"));
    const file = path.join(dir, "trace.log");
    fs.writeFileSync(file, "x".repeat(1000));
    const t = new lu.SseTrace(file, true, 64);
    const pending = t.write("é".repeat(100));
    assert.equal(fs.statSync(file).size, 1000, "the call performs no synchronous write");
    await pending;
    assert.ok(fs.statSync(file).size <= 64);
    await t.write("one-event\n");
    assert.equal(fs.readFileSync(file, "utf8").split("one-event").length - 1, 1);
    assert.deepEqual(fs.readdirSync(dir), ["trace.log"], "no unbounded archive files");
    t.setEnabled(false);
    await t.write("disabled-event\n");
    assert.ok(!fs.readFileSync(file, "utf8").includes("disabled-event"));
    const off = path.join(dir, "off-default.log");
    await new lu.SseTrace(off).write("off\n");
    assert.equal(fs.existsSync(off), false);
  });
  it("writes exactly one UTF-8 line per event, including multiline and oversized data", async () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "sse-lines-"));
    const file = path.join(dir, "trace.log");
    const trace = new lu.SseTrace(file, true, 64);
    await trace.write('SSE element_updated {\r\n"elementId":"A"\n}\n');
    assert.deepEqual(fs.readFileSync(file, "utf8").trimEnd().split("\n"),
      ['SSE element_updated {\\r\\n"elementId":"A"\\n}']);
    await trace.write("a" + "€".repeat(100));
    await trace.write("next-event\n");
    const content = fs.readFileSync(file, "utf8");
    assert.ok(fs.statSync(file).size <= 64);
    assert.ok(!content.includes("\uFFFD"), "truncation must not split a UTF-8 character");
    assert.ok(content.endsWith("\n"));
    assert.equal(content.trimEnd().split("\n").at(-1), "next-event");
  });
});
