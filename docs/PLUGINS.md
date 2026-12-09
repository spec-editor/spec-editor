# Plugins

Spec Editor's core works only with the requirements model: specification
elements, relationships, methodologies, and the agent dialogue that drafts
them. The core edits and analyses the requirements model; anything beyond
the model is plugin territory. The core never imports plugin code directly;
plugins extend the core through the extension points on
`SpecEditorPlugin` (`src/hooks.py`).

This document describes those extension points, and uses one small worked
example throughout: a fictional `reviews` plugin (package
`spec_editor_reviews`, class `ReviewsPlugin`) that lets reviewers attach
comments to specification elements.

## Discovery order

`src/hooks.py::get_plugins()` (cached for the process) discovers plugins in
this order, and de-duplicates by class (first instance of each class wins):

1. **Built-in plugins** (`BUILTIN_PLUGINS`) — part of spec-editor-core itself
   (e.g. `ChannelPlugin`), not discovered via `plugins/` or entry_points.
2. **setuptools entry_points** (production) — `[project.entry-points."spec_editor.plugins"]`.
3. **`plugins/` directories** (development), no environment variable needed:
   - `SPEC_EDITOR_PLUGINS_PATH` **unset** — the `plugins/` directory of the
     served project is scanned first, then the `plugins/` directory of the
     package root. The served project is the directory passed with `-p`
     (`spec-editor mcp -p <project>` exports it as `SPEC_EDITOR_PROJECT`),
     even when the process runs in another working directory; without `-p`
     it is `SPEC_EDITOR_PROJECT` if set, else the current working directory.
     When the two directories are the same, it is scanned once and each
     plugin is loaded once.
   - `SPEC_EDITOR_PLUGINS_PATH` **non-empty** — it replaces those default
     directories.
   - `SPEC_EDITOR_PLUGINS_PATH` **empty** — the explicit request for the core
     without plugins: no directory plugin is loaded (the same holds for a
     plugin profile that allows no directory plugins).

   A directory plugin is `plugins/<name>/src/<package>/plugin.py` defining a
   `SpecEditorPlugin` subclass — e.g.
   `plugins/reviews/src/spec_editor_reviews/plugin.py`. Entry-point plugins
   (step 2) are loaded in every case.

Tests inject a fake plugin via `src.hooks.register_test_plugin(plugin)` /
`clear_test_plugins()` instead of monkeypatching discovery — it's appended to
every `get_plugins()` call without needing to invalidate the (filesystem-
scanning) discovery cache.

## Extension points

Every method below is optional on `SpecEditorPlugin`; the base class
implements all of them returning an empty result, so a plugin overrides only
what it needs.

### `register_http_routes() -> list[PluginRoute]`

Additional HTTP routes on the MCP HTTP server. Checked (via
`src/mcp/server.py`'s `_MCPHTTPHandler.do_GET`/`do_POST`) after the server's
own hardcoded routes and before its Planka-proxy fallback. An exact `path`
match always wins over a `prefix` match; among prefix matches, the longest
`path` wins. A handler that raises becomes a `500 {"error": ...}` — it never
crashes the server.

```python
def handler(ctx: RouteContext) -> RouteResponse:
    if ctx.storage is None:
        return RouteResponse(404, {"error": "no project loaded"})
    element_id = ctx.path.rsplit("/", 1)[-1]
    return RouteResponse(200, {"element_id": element_id, "reviews": []})

def register_http_routes(self) -> list[PluginRoute]:
    return [PluginRoute(method="GET", path="/reviews/", handler=handler, prefix=True)]
```

`RouteContext` fields: `path`, `query` (`urllib.parse.parse_qs` shape),
`headers`, `body` (raw bytes, `b""` for GET — `ctx.json()` parses it),
`client_address`, `project_path`, `storage`, and `server` — a small
`ServerFacade` with `sse_hub`, `project_writable`, `local_yaml()` (zero-arg
loader for the project's parsed `local.yaml`), and `version`.

`RouteResponse` fields: `status`, `body` (`bytes` or a JSON-serializable
`dict`), `content_type` (default `application/json`), `headers` (extra
response headers — CORS and `Content-Type` are always added by the
dispatcher).

### `register_projections() -> dict[str, Projection]`

Merged into `src/journal/projections/__init__.py`'s `PROJECTIONS` at lookup
time via `get_merged_projections()` (never mutates `PROJECTIONS` itself) —
used by `get_projection()` and the `projection_get` MCP tool. A plugin key
that collides with a core key, or with another plugin's key, is logged and
skipped (core wins, then first-registered plugin).

```python
def register_projections(self) -> dict[str, Projection]:
    return {"reviews_by_element": ReviewsByElementProjection()}
```

### `register_event_kinds() -> set[str]`

Additional journal event kinds (`<namespace>/<name>`) considered "known" by
`src/journal/models.py::is_known_kind` (via `get_merged_known_kinds()`).
Unknown kinds are still accepted by the journal writer for extensibility —
this only affects callers that want to distinguish "known" from "custom".

```python
def register_event_kinds(self) -> set[str]:
    return {"review/added"}
```

### `register_services(ctx: ServiceContext) -> list[PluginService]`

Background services the MCP HTTP server should own the running of (started
at server startup, stopped at shutdown, with status reported via
`GET /capabilities`). `register_services()` itself is called for **every**
installed plugin on every `spec-editor mcp` startup (stdio, `--read-only`,
no project loaded, ...) — not just writable HTTP mode — so a plugin can use
the call as a hook even when it has nothing to start (e.g. to record this
project-server's writability for its own bookkeeping). Whatever services a
plugin *returns* are only actually started (in registration order) when the
server is writable HTTP with a loaded project + storage, and stopped (in
every mode a service started in) on server shutdown. `ServiceContext`
carries `project_path`, `storage`, `transport`, `writable`, and `config`
(the project's parsed `local.yaml`) so a plugin can apply this same
writable/transport/storage condition itself before deciding what to return.
`PluginService` is a `name` attribute plus `start()`/`stop()`/
`status() -> dict` — `status()` is surfaced under that plugin's entry in
`GET /capabilities`.

```python
class ReviewsDigest:
    name = "reviews-digest"
    def start(self) -> None: ...
    def stop(self) -> None: ...
    def status(self) -> dict: return {"name": self.name, "running": True}

def register_services(self, ctx: ServiceContext) -> list[PluginService]:
    return [ReviewsDigest(ctx.project_path, ctx.storage)]
```

### `register_system_commands() -> dict[str, Callable[[dict], dict]]`

Additional `spec_editor_system` subcommands, merged into
`src/mcp/system_tools.py::handle_system_command` before its "Unknown
command" fallback. Core commands always win; a plugin command name that
collides with a core command (or another plugin's) is logged and skipped.

```python
def register_system_commands(self) -> dict[str, Callable[[dict], dict]]:
    return {"review_summary": lambda args: {"total": 0}}
```

### `register_mcp_server_tools(storage, project_path: str) -> dict[str, Callable]`

MCP tools registered **only** for the MCP HTTP/stdio server's own
per-project handler set (`src/mcp/server.py`'s `MCPHandler.
_inject_project_tools`) — never merged into `build_all_handlers()`/
`build_read_only_handlers()` (`src/agents/tools.py` — that's what
`register_mcp_tools()`, below, is for), so no agent runtime, or other
agent-facing tool set, ever gains a tool registered here. This is the
extension point for server-mediated-only write tools that must never reach
an LLM agent directly.

A handler registered here under a name the core server already wired in
`_inject_project_tools` **wins** — it's applied after core's own wiring, so
a plugin can override a core-provided tool under the same name (an ordinary
addition for every other name). The server drops any returned name that is
a known WRITE tool (its own `_WRITE_TOOLS` frozenset) when serving a
`--read-only` project, exactly as it does for its own write tools — a
plugin does not need to check `writable` itself.

```python
def register_mcp_server_tools(self, storage, project_path: str) -> dict:
    return {"add_review": lambda **kw: my_add_review(project_path, storage, **kw)}
```

### `build_reengineer_tools(project_path: str, code_dir: str) -> dict[str, Callable] | None`

<!-- @implements COM-2018 -->
Reengineering of an existing code project is part of the free version. The
commercial plugin adds what comes after it, described under
[Reverse Engineering](../README.md#reverse-engineering) in the README.

This extension point returns optional tool-name → handler overrides for reading
the codebase, or `None` when a plugin has no overrides. Typical keys are
`get_file_tree`, `search_code`, `read_file`, `search_symbol` and
`search_semantic`. With the core alone a run already has `get_file_tree`,
`search_code`, `read_file` and `search_symbol` from
`src/code_index/reading_tools.py` (`supply_code_reading_tools`); symbol search
and its language parsers live only in `src/code_index/symbol_search.py` and
`src/code_index/parsers/`. A handler a plugin returns here replaces the core
one of the same name.

The CLI entry point is `spec-editor init` followed by
`spec-editor reengineer [CODE_DIR] [--deep] [--phases structure,devops,api,ui,behaviour] [-p PROJECT]`.
Where the web UI offers a **Reengineer from code…** header action, it starts
the same task.
Both queue a `run_agent` task with `code_dir`, `deep` and `phases`; the
execution loop starts a reengineer worker by default. The role receives
its full `SKILL.md` and a dedicated MCP allowlist for code reads and model
writes. Code reads stay inside the requested directory. HTTP access uses
the project's registry address and project, role, run and task headers;
an unavailable endpoint never sends the run to a default port.
A project without a registry record is refused before either HTTP or stdio
is probed. Registered projects can use stdio when HTTP is unavailable,
carrying the same project, role, run and task identity in the launch environment.
The full skill body supplies the prompt's language; repeated copies of its
rule sections in configured guidance are included once.

Scan and search steps produce `reengineer/*` journal events. The result
reports `elements_written`; zero writes fail with a reason carried by
`run/end` and `task/done`.

### `on_init_project(project_path: str) -> None`

Called once from `spec-editor init` after the core project scaffold
(`methodology.yaml`, `aspects/`, ...) is written, so a plugin can add its
own scaffolding — e.g. the `reviews` plugin seeding an empty `reviews/`
directory. Never raises to the caller: `spec-editor init` catches any
exception per plugin.

### `capabilities() -> dict`

`{"name": str, "version": str, "features": [str, ...]}`. Surfaced under
`GET /capabilities` and the MCP `capabilities` tool. An empty dict (the
default) omits the plugin from that listing — see **The `/capabilities`
shape** below.

### Declaring alternatives

<!-- @implements COM-1023 -->
<!-- @implements COM-1022 -->

A plugin that offers alternative implementations adds a `points` key to
`capabilities()`: `{"points": {"<point>": ["<impl id>", ...]}}` — the points
it fills and the implementation ids it offers. The core registry
(`src.modules.list_modules`) collects these from every discovered plugin and
answers per plugin (installed, enabled, points, version) and per point
(available alternatives, active one). The choice lives in `local.yaml`:
`modules.<point>: <impl id>` (`resolve_module_choice`). A chosen id that is
not offered stops the start, naming the point and the available ids. Old
per-point keys (e.g. `memory.backend`) are not read (REQ-010). The first
role-memory candidates for the `skills_memory` point are Mem0, Graphiti and
Hindsight.

### `frontend_manifest() -> dict | None` / `frontend_static_dir() -> Path | None`

A plugin's frontend bundle. `frontend_manifest()` returns the manifest dict
(see **The manifest contract** below) or `None` before the bundle is built.
`frontend_static_dir()` returns the directory of built assets, or `None`.
Served by the core server at:

- `GET /plugins/<name>/manifest.json` — the manifest, with `entry`/`styles`
  rewritten from bare filenames to `/plugins/<name>/ui/<file>` URLs.
- `GET /plugins/<name>/ui/<path>` — the static asset itself (safe path
  join, rejects `..`/absolute paths; content types for
  js/mjs/css/map/json/svg/png/woff2 and `.wasm` as `application/wasm`;
  `Cache-Control: no-cache`; `Access-Control-Allow-Origin: *` and
  `Cross-Origin-Resource-Policy: cross-origin`). Serve worker scripts from
  the same `/plugins/<name>/ui/` origin as the host page so
  `new Worker(url)` is same-origin. A directory plugin's bundle
  (`plugins/<name>/...`) is read from the pinned build the server runs,
  never from the working tree; a bundle missing there is a 404. The Cycle
  plugin's wasm and worker assets are served this way.

### `vscode_contribution() -> Path | None`

Path to a JS bundle the VS Code extension may `require` at activation.
Metadata only for now: included as `vscode: {entry_path}` in
`GET /capabilities`. No extension-side wiring yet.

## The manifest contract

This is the exact shape the frontend codes against:

```json
{
  "name": "reviews",
  "version": "1.0.0",
  "entry": "spec-editor-reviews-ui.js",
  "styles": ["spec-editor-reviews-ui.css"],
  "sections": [
    {"id": "reviews", "label": "Reviews", "order": 40}
  ],
  "requires_core": ">=1.4.0"
}
```

`entry`/`styles` are bare filenames in the dict `frontend_manifest()`
returns — the server rewrites them to full URLs when serving
`GET /plugins/<name>/manifest.json`. `sections` tells the frontend which UI
sections this plugin contributes and in what order to show them.

## UI: graph profiles and node renderers

<!-- @implements COM-1098 -->

A plugin bundle reaches the shell through `shell.api` and `shell.ui`. The
plugin API no longer has `registerGraphProfile` (retired with the Editor view, COM-1530); a plugin adds node components:

- `shell.api.registerNodeRenderer(key, component)` — registers a node
  component under `key`; the canvas draws a profile's nodes with it. A key
  that is already registered is rejected with a console error.

**Which profile wins** for one aspect: a profile from the plugin registry
beats the methodology `visual` hint, which beats the default derived from the
model (one `layered` profile per aspect: element types as nodes, relationship
types sourced in the aspect as edges). A plugin may register a profile for a
methodology it ships.

`shell.ui.graph` carries the shared helpers (`buildGraph`, `applyFilters`,
`layeredLayout`, `computeLayeredPositions`, `deriveProfiles`, ...) so a
plugin projects its own data onto the canvas with the same module instances
the shell uses.

```ts
shell.api.registerNodeRenderer("demo-node", DemoNode);
```

## The `/capabilities` shape

`GET /capabilities` (loopback not required; read-only) and the MCP
`capabilities` tool return:

```json
{
  "core": {"version": "1.4.0"},
  "plugins": [
    {
      "name": "reviews",
      "version": "1.0.0",
      "features": ["reviews"],
      "ui": {"manifest_url": "/plugins/reviews/manifest.json"},
      "services": [{"name": "reviews-digest", "running": true}],
      "vscode": null
    }
  ]
}
```

A plugin whose `capabilities()` returns `{}` (the default) is omitted from
`plugins`. `ui.manifest_url` is `null` when `frontend_manifest()` returns
`None`. `services` lists the live `status()` of every service the server
started for that plugin. `vscode` is `null` unless `vscode_contribution()`
returns a path.

The frontend uses this to decide which sections/features exist, without
hardcoding plugin names.

## Example: the `reviews` plugin

A plugin implementing every extension point above, end to end, might look
like this in outline:

- `capabilities()` returns
  `{"name": "reviews", "version": "1.0.0", "features": ["reviews"]}`.
- `frontend_manifest()`/`frontend_static_dir()` point at its own built UI
  bundle — both return `None` until that bundle exists.
- `register_projections()` adds `reviews_by_element`; `register_event_kinds()`
  adds `review/added`.
- `register_http_routes()` serves `/reviews/<element_id>`.
- `register_services()` returns a `reviews-digest` background service.
- `register_system_commands()` adds `review_summary`.
- `register_mcp_server_tools()` (and, for LLM-agent-facing use,
  `register_mcp_tools()`) add an `add_review` MCP tool.
- `vscode_contribution()` points at a small VS Code bundle contributing one
  command (e.g. "Add review comment").

None of this is special-cased by core: every one of these calls is an
ordinary implementation of the `SpecEditorPlugin` interface described
above, and a real plugin picks and chooses which methods to override.

## Where plugins live

A plugin can ship three ways: as one of core's own built-ins (`src/`,
`BUILTIN_PLUGINS`), as an installed distribution registering the
`spec_editor.plugins` entry point, or as a directory under `plugins/`
picked up in development. Which of these actually run in a given process is
controlled by [plugin profiles](PLUGIN-PROFILES.md). A plugin does not have
to be public: nothing about the extension points above requires its source
to be part of this repository, and the core never imports a plugin's code
directly. A plugin's own tests live alongside it, not in this repository's
test suite.

### Shell global: `ui.reactFlow` (COM-1506)

`window.__specEditor.ui.reactFlow` is the whole `@xyflow/react` module of the host (the same instance, not a copy); The same module is also `window.__specEditor.xyflow` (top level, read by the Atlas bundle); `ui.react` stays the host React. The type is declared in `packages/frontend/src/shell/shellGlobal.ts`; a plugin UI mirrors it in its own types module.

## Speech input

<!-- @implements COM-1512 -->
<!-- @implements COM-1515 -->

`local.yaml` key `speech.recognizer` selects `local`, `cloud` or `off`. With
`off` the atlas renders no microphone control and keeps the text input. The
page reaches speech only through the host route `POST /api/atlas/speech`
(served from `src/mcp/server.py`), which answers 503 with a `reason` when
local has no installed model or the `viz-speech` service is not running; the
UI then falls back to text input showing the reason.

- `local`: the `atlas` plugin's `register_services` starts `viz-speech`
  (`crates/viz-speech`) when a model is installed and stops it with the server
  (`src.speech.SpeechService`).
- `cloud`: `proxy_cloud_speech` forwards audio to `speech.cloud.provider` at
  `speech.cloud.endpoint`, using the key from the secrets store
  (`speech.cloud.key_secret`); the key never reaches the browser or logs.
