// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { loadPlugins } from "../pluginLoader";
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
