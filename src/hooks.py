"""Plugin API — extension points for spec-editor-core.

Plugins register via setuptools entry_points:

    [project.entry-points."spec_editor.plugins"]
    my_plugin = "my_package.plugin:MyPlugin"

For development (without installing plugins as packages), plugins
are discovered from ``plugins/`` directory automatically.
"""

from __future__ import annotations

from abc import ABC
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from src.tracing import implements

if TYPE_CHECKING:
    from src.journal.projections.base import Projection


class ToolNameShadowedError(RuntimeError):
    """A plugin tried to register an MCP tool name core already holds."""


@implements("COM-2027", note="no first-wins/override registration.")
def merge_plugin_tools(
    handlers: dict[str, Callable[..., Any]],
    extra: Mapping[str, Callable[..., Any]] | None,
    plugin: object,
) -> None:
    """Add ``extra`` to ``handlers``; a name core already holds stays core's.


    Operator 31.10: a duplicate is logged and the plugin's version skipped, never
    raised at startup (build bbcb08c6 could not start the server); a test keeps
    the registry free of duplicates.
    """
    for name, fn in (extra or {}).items():
        if name in handlers:
            import logging

            logging.getLogger(__name__).error(
                "plugin %s registers tool %r, which is already registered by core; "
                "the plugin's version is skipped",
                type(plugin).__name__,
                name,
            )
            continue
        handlers[name] = fn


# ── HTTP route extension point (phase 11.1) ──


@dataclass
class ServerFacade:
    """Small, read-mostly facade onto the running MCP HTTP server.

    Handed to plugin route handlers via ``RouteContext.server`` so they
    never need to import ``src/mcp/server.py`` internals directly.

    Attributes:
        sse_hub: the server's :class:`~src.mcp.sse.SseHub` (for
            ``sse_hub.notify(event, payload)``).
        project_writable: whether the server is currently serving the
            request's project in writable (not ``--read-only``) mode.
        local_yaml: zero-arg loader returning the project's parsed
            ``local.yaml`` (``{}`` if missing/unreadable) — a callable so
            it can be read fresh on every call instead of eagerly on every
            request.
        version: the core package version (mirrors ``get /capabilities``'s
            ``core.version``).
    """

    sse_hub: Any
    project_writable: bool
    local_yaml: Callable[[], dict]
    version: str


@dataclass
class RouteContext:
    """Everything a plugin HTTP route handler needs, pre-parsed by the core
    server (``src/mcp/server.py``'s ``_MCPHTTPHandler``).

    Attributes:
        path: the request path, without the query string.
        query: the parsed query string (``urllib.parse.parse_qs`` shape:
            each value is a list of strings).
        headers: request headers (case as received).
        body: the raw request body — ``b""`` for GET.
        client_address: ``(host, port)`` of the client, or ``None`` when
            unavailable (e.g. a ``RouteContext`` built directly in a test).
        project_path: the server's currently-loaded project path (``None``
            if no project is loaded).
        storage: the project's storage adapter (``None`` if no project is
            loaded).
        server: a :class:`ServerFacade` onto the running server.
    """

    path: str
    query: dict[str, list[str]]
    headers: Mapping[str, str]
    body: bytes
    client_address: tuple[str, int] | None
    project_path: str | None
    storage: Any
    server: ServerFacade

    def json(self) -> Any:
        """Parse ``body`` as JSON.

        Raises ``json.JSONDecodeError``/``ValueError`` on malformed input —
        a handler that wants a graceful 400 should catch this itself; an
        uncaught error here becomes a 500 like any other handler exception.
        """
        import json as _json

        return _json.loads(self.body or b"{}")


@dataclass
class RouteResponse:
    """A plugin HTTP route handler's response.

    ``body`` may be raw ``bytes`` or a JSON-serializable ``dict`` (encoded
    as UTF-8 JSON by the dispatcher). ``headers`` are extra response
    headers beyond ``Content-Type``/CORS, which the dispatcher always sets.
    """

    status: int
    body: bytes | dict
    content_type: str = "application/json"
    headers: dict[str, str] = field(default_factory=dict)


@dataclass
class PluginRoute:
    """One HTTP route a plugin wants the core server to serve.

    ``path`` is matched exactly unless ``prefix`` is true, in which case
    any request path starting with ``path`` matches (longest-prefix wins
    among a plugin's own prefix routes; an exact match anywhere always
    wins over any prefix match).
    """

    method: str  # "GET" | "POST"
    path: str
    handler: Callable[[RouteContext], RouteResponse]
    prefix: bool = False


# ── Service extension point (phase 11.1) ──


@dataclass
class ServiceContext:
    """Passed to :meth:`SpecEditorPlugin.register_services`."""

    project_path: Path
    storage: Any
    transport: str
    writable: bool
    config: dict
    engine_process: bool = False


@runtime_checkable
class PluginService(Protocol):
    """A long-running background service a plugin wants the MCP HTTP
    server to own the lifecycle of (start at server startup, stop at
    shutdown, report status via ``GET /capabilities``)."""

    name: str

    def start(self) -> None: ...

    def stop(self) -> None: ...

    def status(self) -> dict: ...


class SpecEditorPlugin(ABC):
    """Base class for spec-editor plugins.

    Override any method to extend spec-editor-core functionality.
    All methods return empty results by default.
    """

    def register_mcp_tools(
        self, storage, project_path: str
    ) -> dict[str, Callable[..., Any]]:
        """Return additional MCP tool name → handler mappings.

        These are appended to the agent's tool_handlers dict and
        exposed via MCP server.
        """
        return {}

    def register_mcp_tool_schemas(self) -> list[dict]:
        """Return MCP tool schemas (name, description, inputSchema).

        These are appended to the MCP tools/list response.
        """
        return []

    def register_mcp_server_tools(
        self, storage, project_path: str
    ) -> dict[str, Callable[..., Any]]:
        """Return additional MCP tool name -> handler mappings, for the MCP
        HTTP/stdio server's own per-project handler set ONLY (phase 11.2).

        Merged into ``src/mcp/server.py``'s ``MCPHandler._inject_project_tools``
        — never into ``build_all_handlers()``/``build_read_only_handlers()``
        (``src/agents/tools.py``, see :meth:`register_mcp_tools` for that
        one), so no ``AgentWorker``/other agent-facing tool set ever gains
        a tool registered here. This is the extension point for
        server-mediated-only write tools that must never reach an LLM
        agent directly — see ``docs/PLUGINS.md`` for which tools a given
        plugin uses this for and why.

        A name core already holds is refused: the merge raises
        :class:`ToolNameShadowedError` naming the tool (see
        :func:`merge_plugin_tools`). A plugin extends a core tool through
        an extension point, never by redefining it.

        The server itself drops any returned name whose latency class
        (see :meth:`mcp_server_tool_classes`) is ``"write"`` — including
        the write-tool default for a name with no explicit class, and any
        name that also happens to be one of the core's own ``_WRITE_TOOLS``
        — when serving a ``--read-only`` project, exactly as it does for
        its own write tools. A plugin does not need to check ``writable``
        itself.
        """
        return {}

    def mcp_server_tool_classes(self) -> dict[str, str]:
        """Latency class ("read" or "write") for each tool this plugin
        returns from register_mcp_server_tools; tools without a class get
        the write threshold.

        Consulted by ``src/mcp/server.py``'s ``_log_perf`` (REQ-001/
        REQ-003) after its own core ``_READ_TOOLS``/``_WRITE_TOOLS``
        sets, and by ``_inject_project_tools`` to decide which of this
        plugin's own tools to withhold on a ``--read-only`` project — so
        a plugin-owned tool still gets the right latency threshold and
        the right read-only gating without the core needing to name it.
        A plugin may also classify a tool name it exposes some other way
        (e.g. via :meth:`register_mcp_tools`) if that tool is also
        reachable through the MCP server's own dispatch and should be
        latency-checked there.
        """
        return {}

    @implements("COM-534", note="extension point of a core tool name (COM-2028).")
    def analysis_doc_checker(
        self, storage, project_path: str
    ) -> Callable[..., dict] | None:
        """The plugin's own implementation of core's ``check_analysis_doc``
        tool, called with the tool's arguments; ``None`` keeps the open-core
        check (``src/agents/open_core_analysis.py``).


        """
        return None

    def analysis_doc_check_schema(self) -> dict | None:
        """The ``check_analysis_doc`` schema (description, inputSchema) that
        goes with :meth:`analysis_doc_checker`; ``None`` keeps core's."""
        return None

    @implements("COM-2028", note="extension point of a core tool name.")
    def changeset_builder(
        self, storage, project_path: str
    ) -> Callable[..., dict] | None:
        """The plugin's own implementation of core's ``changeset_get`` tool
        (further scope kinds, code deltas), called with the tool's arguments;
        ``None`` keeps the spec-only core one (``src/mcp/diff_tools.py``).


        """
        return None

    async def sync_all_channels(
        self, storage, project_path: str, direction: str = "both"
    ) -> dict | None:
        """Extension point of the ``sync_channel`` tool: sync every enabled
        channel (``direction`` is ``both``, ``in`` or ``out``).

        Return the result dict, or ``None`` when this plugin does not sync
        channels. ``sync_channel`` called without a ``channel_type`` uses the
        first plugin that answers.
        """
        return None

    def register_cli_commands(self, cli_group) -> None:
        """Register additional Click commands on the spec-editor CLI group.

        Called from cli/commands.py after core commands are loaded.
        """
        pass

    def register_cli_menu_entries(self) -> list[dict]:
        """Return interactive-menu entries (REQ-158) for this plugin's commands.

        Each dict: {label, argv, takes_terminal?, print_only?}; ``argv`` must
        name a command registered by :meth:`register_cli_commands`.
        """
        return []

    def register_agent_roles(self) -> list[dict]:
        """Return additional agent role definitions.

        Each dict: {name, writable, prompt, allowed_tools}
        """
        return []

    def on_run(
        self,
        mode: str,
        project_path: Path,
        storage,
        method,
        agents_config,
        settings,
        initial_task: str,
    ) -> Any:
        """Handle a run request.

        Called on every ``spec-editor run``.  The default ``mode`` is
        ``"spec"`` (analytics team).  plugins can return an
        ``asyncio.Task`` to run the coding team in parallel.

        Returns:
            - ``True``: plugin handled everything — core does NOT proceed.
            - ``asyncio.Task``: plugin spawned a background coding team.
              Core runs analytics in parallel.  Both complete together.
            - ``False`` / ``None``: plugin has nothing to do.  Core proceeds.
        """
        return False

    # ── Phase 11.1 extension points (loop scaffolding move, 11.2) ──

    def register_http_routes(self) -> list[PluginRoute]:
        """Return additional HTTP routes for the MCP HTTP server.

        Wired into ``src/mcp/server.py``'s ``_MCPHTTPHandler.do_GET``/
        ``do_POST``: checked after the core's own hardcoded routes and
        before its Planka-proxy/404 fallback. An exact ``path`` match
        wins over a ``prefix`` match; a plugin route handler that raises
        becomes a 500, never a crashed server.
        """
        return []

    def register_projections(self) -> dict[str, Projection]:
        """Return additional read-model projections, keyed like
        ``src/journal/projections/__init__.py``'s ``PROJECTIONS``.

        Merged in at lookup time (never mutates ``PROJECTIONS`` itself) —
        a plugin key that collides with a core key is logged and skipped;
        core always wins.
        """
        return {}

    def register_event_kinds(self) -> set[str]:
        """Return additional journal event kinds this plugin considers
        "known" (``<namespace>/<name>``), merged into what
        ``src/journal/models.py::is_known_kind`` accepts.
        """
        return set()

    def register_services(self, ctx: ServiceContext) -> list[PluginService]:
        """Return background services this plugin wants the MCP HTTP
        server to run.

        Started (in registration order) after core startup, only in
        writable HTTP mode, and stopped on server shutdown. Each
        service's ``status()`` is surfaced under its plugin's entry in
        ``GET /capabilities``.
        """
        return []

    def register_system_commands(self) -> dict[str, Callable[[dict], dict]]:
        """Return additional ``spec_editor_system`` subcommands, keyed by
        ``command`` name.

        Merged into ``src/mcp/system_tools.py::handle_system_command``
        before its "Unknown command" fallback — core commands always
        win; a plugin command name that collides with a core command (or
        another plugin's) is logged and skipped.
        """
        return {}

    @implements("COM-2111")
    def session_task_provider(self) -> Any:
        """Plan tasks and their done check for interactive agent sessions.

        Return an object with ``plan_tasks(project_path) -> list[dict]``,
        ``task_claimed(project_path, row) -> None`` (called before a session
        starts work on a task) and
        ``done_gate(project_path, row, report, files_changed) -> str``
        (``""`` when the task passes), or ``None`` when the plugin keeps no
        plans. Used by ``src/mcp/session_tasks.py``.


        """
        return None

    def on_init_project(self, project_path: str) -> None:
        """Called once from ``spec-editor init`` after the core project
        scaffold (methodology.yaml, aspects/, ...) is written, so a
        plugin can add its own scaffolding (e.g. its own directory
        templates) — see ``docs/PLUGINS.md``.

        Never raises to the caller — ``spec-editor init`` catches any
        exception per plugin (a broken plugin's scaffolding must not
        fail project creation) and simply moves on to the next plugin.
        """
        return None

    def build_reengineer_tools(
        self, project_path: str, code_dir: str
    ) -> dict[str, Callable[..., Any]] | None:
        """Return tool-name -> handler overrides for ``spec-editor agents
        reengineer`` (reverse-engineering an existing codebase into spec
        elements), or ``None`` if this plugin doesn't support it.

        The reengineer worker calls this (via
        :func:`get_plugins`, never a direct import — reengineering reads
        an arbitrary code tree, squarely a plugin-owned code-index/
        implementation territory) instead of building a plugin's own
        agent-worker machinery itself, so core never has to name that
        plugin module. Typical keys:
        ``get_file_tree``, ``search_code``, ``read_file``,
        ``search_symbol``, ``search_semantic`` — bound to ``code_dir``,
        not the project's own ``source/`` directory. A reengineer run
        raises a clear error when every installed plugin returns
        ``None`` (or none is installed) instead of silently degrading.
        """
        return None

    def capabilities(self) -> dict:
        """Return this plugin's capability descriptor.

        Shape: ``{"name": str, "version": str, "features": [str, ...]}``.
        Surfaced under ``GET /capabilities`` and the MCP ``capabilities``
        tool so the frontend can decide which sections/features exist.
        An empty dict (the default) means the plugin declares nothing and
        is omitted from that listing.
        """
        return {}

    def frontend_manifest(self) -> dict | None:
        """Return this plugin's frontend manifest dict, or ``None``.

        Shape (the frontend's contract — see ``docs/PLUGINS.md``):
        ``{"name", "version", "entry", "styles": [...],
        "sections": [{"id", "label", "order"}, ...], "requires_core"}``.
        Served (with ``entry``/``styles`` rewritten to
        ``/plugins/<name>/ui/<file>`` URLs) at
        ``GET /plugins/<name>/manifest.json``.
        """
        return None

    def frontend_static_dir(self) -> Path | None:
        """Return the directory of built frontend assets for this plugin,
        or ``None`` (e.g. before the frontend has been built).

        Served under ``GET /plugins/<name>/ui/<path>`` (safe path join,
        no ``..`` escapes).
        """
        return None

    def vscode_contribution(self) -> Path | None:
        """Return the path to a JS bundle the VS Code extension may
        ``require`` at activation, or ``None``.

        For now this is metadata only — included as ``vscode:
        {entry_path}`` in ``GET /capabilities``. No extension-side wiring
        yet.
        """
        return None


# ── Plugin profiles: composition as data ──
#
# A profile answers one question — which plugins does this process run —
# as data, instead of leaving the answer to whatever discovery happens to
# find on the filesystem. That is what turns the core/plugin boundary from a
# statement in ``docs/PLUGINS.md`` into something CI can execute: run the
# suite under ``SPEC_EDITOR_PROFILE=oss`` and no plugin is loaded — or
# even imported (see ``_discover``: the profile gate runs *before* every
# import, so a disabled plugin never reaches ``sys.modules``).
#
# Leaving ``SPEC_EDITOR_PROFILE`` unset keeps the historical behaviour
# exactly: everything discovery finds is enabled. Profiles are opt-in, so
# an existing checkout, an existing server on 8088, and an existing
# ``spec-editor`` invocation all behave as they did before.

PROFILE_ENV_VAR = "SPEC_EDITOR_PROFILE"

#: The discovery sources a profile can set a policy for, and the values
#: :attr:`PluginOrigin.source` takes. ``builtin`` means the plugin ships
#: inside ``src/`` as part of spec-editor-core; the other two mean it was
#: installed or dropped in alongside. That distinction is the core/plugin
#: boundary, which is why a profile can speak in these terms directly.
KNOWN_PLUGIN_SOURCES = frozenset({"builtin", "entry_point", "directory"})

# Where a profile named ``<name>`` is looked up, in order. The project
# directory comes first so a project can override a shipped profile
# without editing the installed package.
PROFILE_DIR_NAME = "profiles"
PACKAGED_PROFILE_DIR = ("data", "profiles")


class PluginProfileError(RuntimeError):
    """A profile was named but could not be loaded or parsed.

    Raised rather than falling back to "enable everything": a process that
    asked for the ``oss`` profile and silently got the plugin anyway is
    the precise failure this mechanism exists to prevent, and it is one
    nobody would notice until a release shipped.
    """


@dataclass(frozen=True)
class PluginProfile:
    """Which plugins a process runs, and with what configuration.

    Three levels decide, most specific first: a per-id entry under
    ``plugins:``, then a per-source entry under ``defaults:``, then the
    single ``default:``. The middle level is the one that matches how the
    core/plugin boundary is actually drawn — by *where a plugin comes from*,
    not by its name. A built-in ships inside ``src/`` and is therefore core;
    an entry point or a ``plugins/`` directory is something installed
    alongside. Saying that once, by source, keeps a profile correct when a
    plugin nobody has written yet arrives on either side of the line.

    Attributes:
        name: the profile's name (``""`` for the implicit default profile).
        source: the file it was read from (``None`` for the default).
        default_enabled: policy for anything no other level covers.
        source_defaults: per-discovery-source policy, keyed by
            :attr:`PluginOrigin.source` (``"builtin"``, ``"entry_point"``,
            ``"directory"``).
        overrides: per-plugin-id enablement; beats both defaults.
        config: per-plugin-id configuration blocks, for plugins that want
            profile-scoped settings (see :meth:`config_for`).
    """

    name: str = ""
    source: Path | None = None
    default_enabled: bool = True
    source_defaults: Mapping[str, bool] = field(default_factory=dict)
    overrides: Mapping[str, bool] = field(default_factory=dict)
    config: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)

    def allows(self, plugin_id: str, source: str | None = None) -> bool:
        """Whether the plugin known as ``plugin_id`` runs under this profile.

        ``source`` is the discovery source it would be loaded from, and is
        known before the plugin is imported — which is what lets the caller
        gate on it. Omitting it consults only the id-level and global
        levels, which is what a caller asking a general question ("would
        this profile run a plugin called X at all?") wants.
        """
        if plugin_id in self.overrides:
            return bool(self.overrides[plugin_id])
        if source is not None and source in self.source_defaults:
            return bool(self.source_defaults[source])
        return bool(self.default_enabled)

    def config_for(self, plugin_id: str) -> dict:
        """This profile's configuration block for ``plugin_id``.

        Returns ``{}`` when the profile declares none, and a fresh dict on
        every call — a plugin that mutates what it gets back cannot corrupt
        the profile for the next reader.
        """
        return dict(self.config.get(plugin_id) or {})


#: The profile in force when ``SPEC_EDITOR_PROFILE`` is unset: every plugin
#: discovery finds is enabled, which is what spec-editor did before profiles
#: existed.
DEFAULT_PROFILE = PluginProfile()


def _coerce_enabled(plugin_id: str, value: Any, source: Path) -> tuple[bool, dict]:
    """Read one ``plugins:`` entry into ``(enabled, config)``.

    Accepts the two spellings a profile author would reach for: a plain
    boolean (YAML's ``on``/``off``/``true``/``false``) or a mapping with
    ``enabled`` and/or ``config``. Anything else is an error rather than a
    guess — a typo that silently enabled the plugin would defeat the
    point of the file.
    """
    if isinstance(value, bool):
        return value, {}
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"on", "true", "yes", "1", "enabled"}:
            return True, {}
        if lowered in {"off", "false", "no", "0", "disabled"}:
            return False, {}
        raise PluginProfileError(
            f"{source}: plugin '{plugin_id}' has unrecognised value {value!r}; "
            "expected on/off or a mapping with 'enabled'"
        )
    if isinstance(value, Mapping):
        enabled = value.get("enabled", True)
        if not isinstance(enabled, bool):
            enabled, _ = _coerce_enabled(plugin_id, enabled, source)
        config = value.get("config") or {}
        if not isinstance(config, Mapping):
            raise PluginProfileError(
                f"{source}: plugin '{plugin_id}' has a non-mapping 'config'"
            )
        return bool(enabled), dict(config)
    raise PluginProfileError(
        f"{source}: plugin '{plugin_id}' has unsupported value of type "
        f"{type(value).__name__}"
    )


def _profile_search_paths(name: str) -> list[Path]:
    """Where profile ``name`` is looked for, in precedence order."""
    pkg_root = Path(__file__).resolve().parent.parent
    paths = [
        Path.cwd() / PROFILE_DIR_NAME / f"{name}.yaml",
        pkg_root / PROFILE_DIR_NAME / f"{name}.yaml",
        pkg_root.joinpath(*PACKAGED_PROFILE_DIR) / f"{name}.yaml",
    ]
    for base in (Path.cwd() / "plugins", pkg_root / "plugins"):
        if base.is_dir():
            for pdir in sorted(base.iterdir()):
                if pdir.is_dir():
                    candidate = pdir / "profiles" / f"{name}.yaml"
                    if candidate not in paths:
                        paths.append(candidate)
    return paths


def load_profile(name: str) -> PluginProfile:
    """Load the profile called ``name`` (or read it from an explicit path).

    ``name`` may be a bare profile name looked up under
    :func:`_profile_search_paths`, or a path to a YAML file — anything
    containing a path separator or ending in ``.yaml``/``.yml`` is treated
    as a path, so a CI job can point at a file outside the tree.

    Raises:
        PluginProfileError: if the profile cannot be found, read, or parsed.
    """
    import yaml

    candidate = Path(name)
    if name.endswith((".yaml", ".yml")) or len(candidate.parts) > 1:
        paths = [candidate]
    else:
        paths = _profile_search_paths(name)

    for path in paths:
        if not path.is_file():
            continue
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except Exception as exc:  # unreadable or malformed YAML
            raise PluginProfileError(f"{path}: cannot parse profile ({exc})") from exc
        if not isinstance(raw, Mapping):
            raise PluginProfileError(f"{path}: profile must be a YAML mapping")

        default_enabled, _ = _coerce_enabled(
            "<default>", raw.get("default", True), path
        )

        source_raw = raw.get("defaults") or {}
        if not isinstance(source_raw, Mapping):
            raise PluginProfileError(f"{path}: 'defaults' must be a YAML mapping")
        source_defaults: dict[str, bool] = {}
        for key, value in source_raw.items():
            if str(key) not in KNOWN_PLUGIN_SOURCES:
                known = ", ".join(sorted(KNOWN_PLUGIN_SOURCES))
                raise PluginProfileError(
                    f"{path}: unknown discovery source '{key}' under 'defaults'; "
                    f"known sources: {known}"
                )
            enabled, _ = _coerce_enabled(f"defaults.{key}", value, path)
            source_defaults[str(key)] = enabled

        entries = raw.get("plugins") or {}
        if not isinstance(entries, Mapping):
            raise PluginProfileError(f"{path}: 'plugins' must be a YAML mapping")

        overrides: dict[str, bool] = {}
        config: dict[str, dict] = {}
        for plugin_id, value in entries.items():
            enabled, plugin_config = _coerce_enabled(str(plugin_id), value, path)
            overrides[str(plugin_id)] = enabled
            if plugin_config:
                config[str(plugin_id)] = plugin_config

        return PluginProfile(
            name=raw.get("name") or name,
            source=path,
            default_enabled=default_enabled,
            source_defaults=source_defaults,
            overrides=overrides,
            config=config,
        )

    searched = ", ".join(str(p) for p in paths)
    raise PluginProfileError(f"profile '{name}' not found; looked in: {searched}")


def _profile_key() -> str:
    """The raw ``SPEC_EDITOR_PROFILE`` value, used to key the plugin cache.

    Reading the environment on every call (rather than resolving the
    profile once at import) is what lets a test — or a long-lived process
    that re-execs its own configuration — switch profiles and get a fresh
    discovery, without anyone having to remember to invalidate a cache.
    """
    import os

    return os.environ.get(PROFILE_ENV_VAR, "").strip()


def active_profile() -> PluginProfile:
    """The profile in force for this process.

    :data:`DEFAULT_PROFILE` (everything enabled) when
    ``SPEC_EDITOR_PROFILE`` is unset or empty.
    """
    name = _profile_key()
    if not name:
        return DEFAULT_PROFILE
    return load_profile(name)


# ── Plugin discovery ──


# Plugins that ship with spec-editor-core itself — not discovered via
# entry_points or plugins/ directories since they're part of the package
# (e.g. ChannelPlugin lives under src/channels/, not plugins/). Each entry
# is (module_path, class_name, plugin_id); resolved lazily inside
# discover_plugins so importing this module never has to eagerly import the
# whole channels subsystem, and a broken built-in can't prevent discovery of
# anything else. ``plugin_id`` is declared here rather than read off the
# loaded class because the profile gate has to know it *before* the import.
BUILTIN_PLUGINS: list[tuple[str, str, str]] = [
    ("src.channels.plugin", "ChannelPlugin", "channels"),
]


@dataclass(frozen=True)
class PluginOrigin:
    """Where one loaded plugin came from.

    Kept alongside the instances (see :func:`get_plugin_origins`) rather
    than attached to them, so :func:`get_plugins` keeps returning a plain
    list of plugin instances for its eleven callers across core.

    Attributes:
        plugin_id: the id the profile gate matches on — the entry in
            :data:`BUILTIN_PLUGINS`, the entry point's name, or the
            directory name under ``plugins/``.
        source: ``"builtin"``, ``"entry_point"`` or ``"directory"``.
        location: the module path, entry point value, or directory path
            the plugin was loaded from.
    """

    plugin_id: str
    source: str
    location: str


def discover_plugins() -> list[SpecEditorPlugin]:
    """Discover all installed plugins allowed by the active profile.

    Priority:
    1. Built-in plugins (BUILTIN_PLUGINS, part of spec-editor-core)
    2. setuptools entry_points (production)
    3. plugins/ directory with local imports (development)
    """
    return [instance for _origin, instance in _discover()]


@implements("COM-1694")
def _journal_load_failure(plugin: str, exc: BaseException) -> None:
    """

    Journal ``plugins/load-failed {plugin, error}`` at warning level so the
    Ops tick can open an incident. Best-effort: ``emit`` never raises.
    """
    from src.tracing import emit_op_event

    try:
        emit_op_event(
            "plugins/load-failed",
            "warn",
            "plugins/load-failed",
            {
                "plugin": plugin,
                "error": f"{type(exc).__name__}: {exc}",
                "level": "warning",
            },
            element_id="COM-1694",
            operation="journal_load_failure",
            delivery=True,
            outcome="refused",
            duration_ms=0.0,
        )
    except RuntimeError:
        # No project is bound (``spec-editor --help``): nowhere to journal to.
        pass


@implements("COM-1694")
def report_plugin_load_failure(project_path: str | Path) -> list[str]:
    """

    At server start compare the plugins now loaded with the ``plugins/loaded``
    of the previous start; journal ``plugins/load-failed {plugin, error}`` at
    warning level for each plugin that is missing. A plugin whose load raised
    is journaled where the exception is caught (:func:`_journal_load_failure`).
    Returns the ids reported missing.
    """
    from src.journal.reader import JournalReader

    previous: list[str] = []
    for event in JournalReader(project_path).iter_events(kinds=["plugins/loaded"]):
        previous = [p.get("id", "") for p in event.payload.get("plugins", [])]
    current = {origin.plugin_id for origin in get_plugin_origins()}
    missing = [pid for pid in previous if pid and pid not in current]
    for pid in missing:
        _journal_load_failure(
            pid, ImportError(f"plugin {pid} missing from plugins/loaded")
        )
    return missing


#: How often, and how many times, :func:`_import_package_first` tries again.
_IMPORT_RETRY_S = 0.05
_IMPORT_RETRIES = 100


@implements("COM-2878")
def _import_package_first(module_path: str) -> None:
    """Import the package of a plugin module before the module itself.

    A plugin package imports its plugin module eagerly. Importing the module
    directly holds the module's import lock while waiting for the package's,
    the reverse of a thread that imports the package: a deadlock. Waiting for
    the package first holds nothing that thread needs.

    When this thread starts the package first, another thread may already hold
    a submodule and wait for the package. The import fails here then, which
    lets the other thread finish; the next try finds the package imported.
    """
    import importlib
    import importlib._bootstrap as _importlib_bootstrap
    import time

    class _NoDeadlockError(Exception):
        pass

    deadlock_error: type[BaseException] = getattr(
        _importlib_bootstrap, "_DeadlockError", _NoDeadlockError
    )

    package = module_path.rpartition(".")[0]
    if not package:
        return
    for _ in range(_IMPORT_RETRIES):
        try:
            importlib.import_module(package)
            return
        except deadlock_error:
            time.sleep(_IMPORT_RETRY_S)
    importlib.import_module(package)


def _discover() -> list[tuple[PluginOrigin, SpecEditorPlugin]]:
    """The real discovery, paired with each plugin's :class:`PluginOrigin`.

    Every source consults :meth:`PluginProfile.allows` using an id it knows
    without importing anything, so a plugin the active profile disables is
    skipped before ``importlib.import_module``/``EntryPoint.load()`` — it
    costs no import time and never lands in ``sys.modules``. Under the
    default profile nothing is skipped and the three sources behave exactly
    as they did before profiles existed.
    """
    profile = active_profile()
    found: list[tuple[PluginOrigin, SpecEditorPlugin]] = []

    # 0. Built-in plugins
    for module_path, class_name, plugin_id in BUILTIN_PLUGINS:
        if not profile.allows(plugin_id, "builtin"):
            continue
        try:
            import importlib

            _import_package_first(module_path)
            mod = importlib.import_module(module_path)
            plugin_cls = getattr(mod, class_name)
            found.append(
                (PluginOrigin(plugin_id, "builtin", module_path), plugin_cls())
            )
        except Exception as exc:
            import logging

            _journal_load_failure(plugin_id, exc)
            logging.getLogger(__name__).warning(
                "Failed to load built-in plugin: %s.%s",
                module_path,
                class_name,
                exc_info=True,
            )

    # 1. setuptools entry_points
    try:
        from importlib.metadata import entry_points

        for ep in entry_points(group="spec_editor.plugins"):
            if not profile.allows(ep.name, "entry_point"):
                continue
            try:
                _import_package_first(ep.value.partition(":")[0])
                plugin = ep.load()()
                found.append((PluginOrigin(ep.name, "entry_point", ep.value), plugin))
            except Exception as exc:
                import logging

                _journal_load_failure(ep.name, exc)
                logging.getLogger(__name__).warning(
                    "Failed to load plugin: %s", ep.name, exc_info=True
                )
    except ImportError:
        pass

    # 2. Development: plugins/ directory (import plugins without installing)
    _discover_dev_plugins(found, profile)

    return found


@implements("COM-772")
def _discover_dev_plugins(
    found: list[tuple[PluginOrigin, SpecEditorPlugin]],
    profile: PluginProfile,
) -> None:
    """Discover directory plugins.



    Unset ``SPEC_EDITOR_PLUGINS_PATH``: the served project's ``plugins/``
    first, then the package root's. A non-empty value replaces those
    defaults; an empty value means no directory plugins at all.
    """
    import os

    seen_dirs: set[Path] = set()
    search_roots: list[Path] = []

    env_path = os.environ.get("SPEC_EDITOR_PLUGINS_PATH")
    if env_path is None:
        project = os.environ.get("SPEC_EDITOR_PROJECT") or str(Path.cwd())
        search_roots.append(Path(project) / "plugins")
        search_roots.append(Path(__file__).resolve().parent.parent / "plugins")
    elif env_path:
        search_roots.append(Path(env_path))

    for plugins_dir in search_roots:
        if not plugins_dir.is_dir():
            continue
        _scan_plugins_dir(plugins_dir, found, profile, seen_dirs)


def _scan_plugins_dir(
    plugins_dir: Path,
    found: list[tuple[PluginOrigin, SpecEditorPlugin]],
    profile: PluginProfile,
    seen_dirs: set[Path],
) -> None:
    """Scan a single plugins/ directory and load discovered plugins.

    A plugin directory's name is its profile id — that is the whole reason
    the gate below can run before the import: a directory such as
    ``plugins/<name>`` is the ``<name>`` plugin whether or not its module
    ever loads.
    """
    import importlib
    import sys

    for plugin_dir in sorted(plugins_dir.iterdir()):
        if not plugin_dir.is_dir():
            continue

        resolved = plugin_dir.resolve()
        if resolved in seen_dirs:
            continue

        plugin_id = plugin_dir.name
        if not profile.allows(plugin_id, "directory"):
            # Disabled by the active profile: not imported, and its ``src/``
            # is not put on sys.path either.
            seen_dirs.add(resolved)
            continue

        # A directory-discovered plugin ships as exactly one package
        # under its own ``src/`` (e.g. ``plugins/<name>/src/<pkg>/
        # plugin.py``) — find that package by its ``plugin.py``,
        # whatever the package is called, instead of hardcoding one
        # specific package name. Several matches (unexpected) just pick
        # the first, sorted for determinism.
        plugin_src = plugin_dir / "src"
        package_plugin_pys = (
            sorted(plugin_src.glob("*/plugin.py")) if plugin_src.is_dir() else []
        )
        if package_plugin_pys:
            plugin_py = package_plugin_pys[0]
            module_path = f"{plugin_py.parent.name}.plugin"
        else:
            # Also try plugin.py directly
            plugin_py = plugin_dir / "plugin.py"
            module_path = None
        if not plugin_py.is_file():
            continue

        seen_dirs.add(resolved)

        # Add plugin package to sys.path
        if plugin_src.is_dir() and str(plugin_src) not in sys.path:
            sys.path.insert(0, str(plugin_src))

        try:
            if module_path is None:
                # A root-level plugin.py is loaded by path under a per-plugin
                # module name, so two such plugins never share ``plugin``.
                import importlib.util

                spec = importlib.util.spec_from_file_location(
                    f"_spec_editor_plugin_{plugin_id}", plugin_py
                )
                if spec is None or spec.loader is None:
                    raise ImportError(f"cannot load plugin module from {plugin_py}")
                mod = importlib.util.module_from_spec(spec)
                sys.modules[spec.name] = mod
                spec.loader.exec_module(mod)
            else:
                _import_package_first(module_path)
                mod = importlib.import_module(module_path)
            # Find the first SpecEditorPlugin subclass
            for attr_name in dir(mod):
                attr = getattr(mod, attr_name)
                if (
                    isinstance(attr, type)
                    and issubclass(attr, SpecEditorPlugin)
                    and attr is not SpecEditorPlugin
                ):
                    found.append(
                        (
                            PluginOrigin(plugin_id, "directory", str(plugin_dir)),
                            attr(),
                        )
                    )
                    break
        except Exception as exc:
            import logging

            _journal_load_failure(plugin_dir.name, exc)
            logging.getLogger(__name__).warning(
                "Failed to load dev plugin from: %s", plugin_dir, exc_info=True
            )


# ── Cached access ──

_plugins_cache: list[tuple[PluginOrigin, SpecEditorPlugin]] | None = None
_plugins_cache_key: str | None = None


def _cached_discovery() -> list[tuple[PluginOrigin, SpecEditorPlugin]]:
    """Discovery result for the active profile, cached per profile.

    Keying the cache on ``SPEC_EDITOR_PROFILE`` rather than caching once
    per process means switching profiles re-discovers by itself — no
    caller, and no test, has to remember to invalidate anything. Within a
    profile this is the same single discovery pass it always was.
    """
    global _plugins_cache, _plugins_cache_key

    key = _profile_key()
    if _plugins_cache is None or _plugins_cache_key != key:
        discovered = _discover()
        seen_classes: set[type] = set()
        deduped: list[tuple[PluginOrigin, SpecEditorPlugin]] = []
        for origin, plugin in discovered:
            if type(plugin) in seen_classes:
                continue
            seen_classes.add(type(plugin))
            deduped.append((origin, plugin))

        first_time = _plugins_cache is None
        _plugins_cache = deduped
        _plugins_cache_key = key

        if first_time:
            # Register cleanup on exit
            import atexit

            def _clear():
                global _plugins_cache, _plugins_cache_key
                _plugins_cache = None
                _plugins_cache_key = None

            atexit.register(_clear)

    return _plugins_cache


def get_plugins() -> list[SpecEditorPlugin]:
    """Return cached list of installed plugins, deduplicated by class.

    Discovery can legitimately find the same plugin class more than once
    (e.g. a dev project nested under the package root matches more than
    one ``search_roots`` entry in ``_discover_dev_plugins``) — keep only
    the first instance of each class so callers (MCP tool registration,
    CLI command registration, ...) never process the same plugin twice.

    The list honours the active :func:`active_profile`; with none set
    (the default) it is everything discovery found, as before.
    """
    cached = _cached_discovery()

    if not _EXTRA_PLUGINS:
        return [plugin for _origin, plugin in cached]

    seen_classes = {type(p) for _o, p in cached}
    extra = [p for p in _EXTRA_PLUGINS if type(p) not in seen_classes]
    return [plugin for _origin, plugin in cached] + extra


def get_plugin_origins() -> list[PluginOrigin]:
    """Where each plugin in :func:`get_plugins` came from, same order.

    Test-injected plugins (:func:`register_test_plugin`) are reported with
    source ``"test"`` so a fingerprint recorded during a test is honest
    about what produced it.
    """
    cached = _cached_discovery()
    origins = [origin for origin, _plugin in cached]

    if not _EXTRA_PLUGINS:
        return origins

    seen_classes = {type(p) for _o, p in cached}
    for plugin in _EXTRA_PLUGINS:
        if type(plugin) in seen_classes:
            continue
        origins.append(
            PluginOrigin(type(plugin).__name__, "test", type(plugin).__module__)
        )
    return origins


# ── Test injection ──
#
# Discovery (above) scans the filesystem/entry_points and is cached for
# the life of the process — too heavy to redo per-test. Tests that need a
# fake plugin register it here instead; `get_plugins()` appends it to its
# (unmodified) cached discovery result on every call, so no test needs to
# invalidate that cache, and production code paths are unaffected when no
# test plugin is registered (`_EXTRA_PLUGINS` stays empty).

_EXTRA_PLUGINS: list[SpecEditorPlugin] = []


def register_test_plugin(plugin: SpecEditorPlugin) -> None:
    """Register an extra plugin instance, appended to every subsequent
    :func:`get_plugins` call until :func:`clear_test_plugins` runs.

    Test-only. A plugin whose class was already found by discovery is
    still appended (it is a distinct instance) but ``get_plugins()``'s
    own class-based dedup only applies within each of the two sources
    separately, so prefer a plugin class discovery will never find
    (e.g. defined inline in the test module) to avoid double-counting.
    """
    _EXTRA_PLUGINS.append(plugin)


def clear_test_plugins() -> None:
    """Remove every plugin registered via :func:`register_test_plugin`."""
    _EXTRA_PLUGINS.clear()
