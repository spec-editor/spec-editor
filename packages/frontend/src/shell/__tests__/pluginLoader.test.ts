// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { loadPlugins, pluginsState, resetLoadedPluginsForTests, retryPluginLoad } from "../pluginLoader";
import type { ShellGlobal } from "../shellGlobal";

/** A minimal stand-in for `ShellGlobal` — `loadPlugins` only ever passes
 * it straight through to a plugin's `register(shell)`, never reads it
 * itself, so a plain marker object is enough to prove that hand-off. */
function fakeShell(): ShellGlobal {
  return {} as ShellGlobal;
}

function jsonResponse(body: unknown, ok = true, status = 200): Response {
  return {
    ok,
    status,
    json: async () => body,
  } as Response;
}

beforeEach(() => {
  resetLoadedPluginsForTests();
  delete (window as { __SPEC_EDITOR_PLUGIN_MANIFESTS__?: string[] }).__SPEC_EDITOR_PLUGIN_MANIFESTS__;
});

afterEach(() => {
  vi.unstubAllGlobals();
  delete (window as { __SPEC_EDITOR_PLUGIN_MANIFESTS__?: string[] }).__SPEC_EDITOR_PLUGIN_MANIFESTS__;
});

describe("loadPlugins — dev override (window.__SPEC_EDITOR_PLUGIN_MANIFESTS__)", () => {
  it("fetches the given manifest URL(s) directly, skipping /capabilities entirely", async () => {
    const entryUrl =
      "data:text/javascript," + encodeURIComponent("export default function register(shell){ shell.__registered = true; }");
    const fetchMock = vi.fn(async (url: string) => {
      if (url === "http://127.0.0.1:9999/manifest.json") {
        return jsonResponse({ name: "test-plugin", version: "0.0.1", entry: entryUrl, styles: [] });
      }
      throw new Error(`unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    window.__SPEC_EDITOR_PLUGIN_MANIFESTS__ = ["http://127.0.0.1:9999/manifest.json"];

    const shell = fakeShell();
    const results = await loadPlugins(shell);

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledWith("http://127.0.0.1:9999/manifest.json");
    expect(results).toHaveLength(1);
    expect(results[0].error).toBeUndefined();
    expect(results[0].manifest?.name).toBe("test-plugin");
    expect((shell as unknown as { __registered?: boolean }).__registered).toBe(true);
  });

  it("injects a <link rel=stylesheet> for each manifest style, resolved against the manifest's own origin", async () => {
    const entryUrl = "data:text/javascript," + encodeURIComponent("export default function register(){}");
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        jsonResponse({
          name: "styled-plugin",
          version: "0.0.1",
          entry: entryUrl,
          styles: ["/plugins/reviews/ui/spec-editor-reviews-ui.css"],
        }),
      ),
    );
    window.__SPEC_EDITOR_PLUGIN_MANIFESTS__ = ["http://127.0.0.1:8123/manifest.json"];

    await loadPlugins(fakeShell());

    const link = document.querySelector('link[data-spec-editor-plugin="true"]') as HTMLLinkElement | null;
    expect(link).not.toBeNull();
    expect(link?.href).toBe("http://127.0.0.1:8123/plugins/reviews/ui/spec-editor-reviews-ui.css");
  });

  it("records a per-plugin error (never throws) when the manifest fetch fails", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse({}, false, 404)));
    window.__SPEC_EDITOR_PLUGIN_MANIFESTS__ = ["http://127.0.0.1:9999/missing.json"];

    const results = await loadPlugins(fakeShell());

    expect(results).toHaveLength(1);
    expect(results[0].error).toMatch(/404/);
    expect(results[0].manifest).toBeUndefined();
  });

  it("records a per-plugin error when the entry module's default export isn't a function", async () => {
    const entryUrl = "data:text/javascript," + encodeURIComponent("export default { register(){} };");
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonResponse({ name: "bad-plugin", version: "0.0.1", entry: entryUrl })),
    );
    window.__SPEC_EDITOR_PLUGIN_MANIFESTS__ = ["http://127.0.0.1:9999/manifest.json"];

    const results = await loadPlugins(fakeShell());

    expect(results).toHaveLength(1);
    expect(results[0].error).toMatch(/no default export register\(shell\)/);
  });

  it("records a per-plugin error when register(shell) itself throws, without stopping other plugins", async () => {
    const throwingEntry =
      "data:text/javascript," + encodeURIComponent("export default function register(){ throw new Error('boom'); }");
    const okEntry = "data:text/javascript," + encodeURIComponent("export default function register(shell){ shell.__ok = true; }");
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url === "http://127.0.0.1:1/manifest.json") {
        return jsonResponse({ name: "throws", version: "0.0.1", entry: throwingEntry });
      }
      return jsonResponse({ name: "ok", version: "0.0.1", entry: okEntry });
    }));
    window.__SPEC_EDITOR_PLUGIN_MANIFESTS__ = [
      "http://127.0.0.1:1/manifest.json",
      "http://127.0.0.1:2/manifest.json",
    ];

    const shell = fakeShell();
    const results = await loadPlugins(shell);

    expect(results).toHaveLength(2);
    expect(results[0].error).toMatch(/boom/);
    expect(results[1].error).toBeUndefined();
    expect((shell as unknown as { __ok?: boolean }).__ok).toBe(true);
  });
});

describe("loadPlugins — /capabilities discovery", () => {
  it("discovers and registers a plugin through an embedded editor's injected HTTP port", async () => {
    vi.stubGlobal("window", {
      location: { protocol: "vscode-webview:", href: "vscode-webview://smoke/index.html" },
      acquireVsCodeApi: () => ({}),
      __SPEC_EDITOR_MCP_PORT__: 5999,
    });
    const entry = "data:text/javascript," + encodeURIComponent("export default function register(shell){ shell.__embedded = true; }");
    const fetchMock = vi.fn(async (url: string) => {
      if (url === "http://127.0.0.1:5999/capabilities") {
        return jsonResponse({ plugins: [{ ui: { manifest_url: "/plugins/embedded/manifest.json" } }] });
      }
      if (url === "http://127.0.0.1:5999/plugins/embedded/manifest.json") {
        return jsonResponse({ name: "embedded", version: "1", entry });
      }
      throw new Error(`unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    const shell = fakeShell();
    const results = await loadPlugins(shell);
    expect(fetchMock).toHaveBeenCalledWith("http://127.0.0.1:5999/capabilities");
    expect(results.map((result) => result.manifest?.name)).toEqual(["embedded"]);
    expect((shell as unknown as { __embedded: boolean }).__embedded).toBe(true);
  });

  it("resolves each plugin's `ui.manifest_url` against the MCP base and fetches it", async () => {
    // The entry is a `data:` URL (real, importable — see the dev-override
    // group above for why this test suite avoids ever pointing `import()`
    // at a real, unreachable `http://` URL). No dev override is set here,
    // so `getMcpBaseUrl()` runs its real fallback chain — under jsdom's
    // default location (`http://localhost:3000/`) that lands on the same
    // nginx-relative `"/api"` branch a real Docker deployment would use
    // (`mcp/McpClient.ts`'s `isBehindNginx()`, which treats port `3000`
    // as nginx-fronted), which is exactly as worth covering as the
    // standalone-browser default.
    const manifestUrl = "http://localhost:3000/api/plugins/reviews/manifest.json";
    const entryUrl = "data:text/javascript," + encodeURIComponent("export default function register(){}");
    const fetchMock = vi.fn(async (url: string) => {
      if (url === "/api/capabilities") {
        return jsonResponse({
          core: { version: "1.4.0" },
          plugins: [{ name: "reviews", version: "0.1.0", ui: { manifest_url: "/plugins/reviews/manifest.json" } }],
        });
      }
      if (url === manifestUrl) {
        return jsonResponse({ name: "reviews", version: "0.1.0", entry: entryUrl });
      }
      throw new Error(`unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    const results = await loadPlugins(fakeShell());

    expect(fetchMock).toHaveBeenCalledWith("/api/capabilities");
    expect(fetchMock).toHaveBeenCalledWith(manifestUrl);
    expect(results).toHaveLength(1);
    expect(results[0].error).toBeUndefined();
  });

  it("returns [] without fetching anything when there are no plugins", async () => {
    const fetchMock = vi.fn(async () => jsonResponse({ core: { version: "1.4.0" }, plugins: [] }));
    vi.stubGlobal("fetch", fetchMock);

    const results = await loadPlugins(fakeShell());
    expect(results).toEqual([]);
  });
});

describe("loadPlugins — retries (COM-880)", () => {
  it("retries a failing manifest fetch and keeps a loaded plugin loaded", async () => {
    const entryUrl = "data:text/javascript," + encodeURIComponent("export default function register(){}");
    let calls = 0;
    const fetchMock = vi.fn(async () => {
      if (++calls < 3) throw new Error("network");
      return jsonResponse({ name: "p", version: "1", entry: entryUrl });
    });
    vi.stubGlobal("fetch", fetchMock);
    window.__SPEC_EDITOR_PLUGIN_MANIFESTS__ = ["http://127.0.0.1:9999/m.json"];

    const first = await loadPlugins(fakeShell());
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(first[0].error).toBeUndefined();

    fetchMock.mockImplementation(async () => {
      throw new Error("slow");
    });
    const second = await loadPlugins(fakeShell());
    expect(second[0].error).toBeUndefined();
  });
});

describe("plugin load error state (COM-880)", () => {
  it("reports an error result after the last failed attempt", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => { throw new Error("network"); }));
    window.__SPEC_EDITOR_PLUGIN_MANIFESTS__ = ["http://127.0.0.1:9999/bad.json"];
    const results = await loadPlugins(fakeShell());
    expect(results[0].error).toContain("network");
  });

  it("retries /capabilities on transient HTTP errors and loads plugins once healthy", async () => {
    const entryUrl = "data:text/javascript," + encodeURIComponent("export default function register(shell){ shell.__atlas = true; }");
    let capCalls = 0;
    const fetchMock = vi.fn(async (url: string) => {
      if (url === "/api/capabilities") {
        capCalls += 1;
        if (capCalls === 1) return jsonResponse({}, false, 502);
        if (capCalls === 2) throw new Error("ECONNREFUSED");
        return jsonResponse({
          core: { version: "2.0" },
          plugins: [{ name: "atlas", version: "0.2.0", ui: { manifest_url: "/plugins/atlas/manifest.json" } }],
        });
      }
      if (url === "http://localhost:3000/api/plugins/atlas/manifest.json") {
        return jsonResponse({ name: "atlas", version: "0.2.0", entry: entryUrl });
      }
      throw new Error(`unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    const shell = fakeShell();
    const results = await loadPlugins(shell);

    expect(capCalls).toBe(3);
    expect(results).toHaveLength(1);
    expect(results[0].error).toBeUndefined();
    expect(results[0].manifest?.name).toBe("atlas");
    expect((shell as unknown as { __atlas?: boolean }).__atlas).toBe(true);
  });

  it("surfaces /capabilities discovery failure instead of silently returning [] and recovers via retryPluginLoad", async () => {
    const entryUrl = "data:text/javascript," + encodeURIComponent("export default function register(shell){ shell.__recovered = true; }");
    let available = false;
    const fetchMock = vi.fn(async (url: string) => {
      if (url === "/api/capabilities") {
        if (!available) return jsonResponse({}, false, 502);
        return jsonResponse({
          core: { version: "2.0" },
          plugins: [{ name: "atlas", version: "0.2.0", ui: { manifest_url: "/plugins/atlas/manifest.json" } }],
        });
      }
      if (url === "http://localhost:3000/api/plugins/atlas/manifest.json") {
        return jsonResponse({ name: "atlas", version: "0.2.0", entry: entryUrl });
      }
      throw new Error(`unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    const shell = fakeShell();
    const initial = await loadPlugins(shell);
    expect(initial).toHaveLength(1);
    expect(initial[0].manifestUrl).toBe("/api/capabilities");
    expect(initial[0].error).toMatch(/HTTP 502/);

    available = true;
    const recovered = await retryPluginLoad(shell);
    expect(recovered).toHaveLength(1);
    expect(recovered[0].error).toBeUndefined();
    expect(recovered[0].manifest?.name).toBe("atlas");
    expect(pluginsState.results).toEqual(recovered);
    expect((shell as unknown as { __recovered?: boolean }).__recovered).toBe(true);
  });
});
