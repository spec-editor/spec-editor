#!/usr/bin/env python3
"""Static check: a provider client is reached only through the gateway.

    .venv/bin/python scripts/check_llm_gateway_chokepoint.py

COM-133 forbids direct use of a provider client (the ``claude`` CLI and its
SDK, anthropic, openai, litellm, ollama …) outside the module that owns the
one door every model call goes through — :mod:`src.llm.gateway` and the
provider layer it calls (:mod:`src.providers`, plus a plugin's own provider
module). The rule is only worth having if breaking it breaks the build, so
it is decided here, by walking the sources, and asserted by
``tests/test_llm_gateway_chokepoint.py``.

"The sources" is every shipped package, ``src/`` *and* each
``plugins/*/src`` (:data:`SOURCE_ROOT_GLOBS`) — the roles themselves live in
the plugin tree, so checking only the core would leave the code the rule
exists for free to reach a client and leave no run log behind.

Three things are checked, all by AST (never by grepping text, so a client
named in a docstring is not a violation):

1. **Constructing or importing a provider client** — including by name at
   runtime (``import_module("anthropic")``) and by spawning its CLI.
   Flagged anywhere outside the provider layer, with no exemptions: a role
   that reaches a client itself has left the recorder behind (COM-033),
   whatever else it then does.
2. **Reaching a provider factory** (``create_provider``,
   ``create_provider_for_role``, ``build_claude_code_provider`` …), which is
   the gateway's own job: it is handed a ``provider_factory`` and mints the
   ``run_id`` before the first attempt. Call sites that predate the gateway
   are listed in :data:`UNMIGRATED_CALL_SITES`; the list may only shrink, so
   a *new* role that builds its own provider fails the check.
3. **Calling a client that was handed to it** — ``await
   provider.complete(...)``. This is the bypass that leaves no import and
   no construction behind, so the first two rules cannot see it: the role
   takes a provider as an argument and calls the model with it, and the
   attempt is never recorded. It is the same violation as building the
   client, and it is what :meth:`GatewayRun.complete` replaces. Only a
   gateway run may be completed outside the provider layer
   (:data:`GATEWAY_RECEIVER_MARKERS`) — every other receiver counts, so
   renaming the client does not hide the call. The call
   sites that predate the gateway are listed in
   :data:`UNRECORDED_PROVIDER_CALLS` — shrink-only as well, so a *new*
   role cannot be handed a provider and call it.

Exit code 1 when anything is flagged, so it can gate a commit or a CI job.

@implements COM-133
@implements COM-033
@implements REQ-374
"""

from __future__ import annotations

import ast
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE_ROOT = ROOT / "src"

#: Every source tree walked: the core and each installed plugin's own
#: package. The roles live in the plugins (a plugin may own the analyst
#: manager, the gate reviewer, the delivery managers and the workers), so a check that only walked ``src/`` would leave the tree the
#: rule exists for unchecked — a plugin role could reach a client and its
#: attempts would never be recorded. Plugin *tests* are not walked: only
#: the shipped packages.
SOURCE_ROOT_GLOBS = ("plugins/*/src",)

#: Each installed plugin states its own entries of the lists below in this
#: file of its directory, one ``<list> <path>`` per line (``#`` starts a
#: comment), so the core names no plugin path. Lists: ``provider_layer``
#: and ``unmigrated_call_site``.
#: @implements COM-609
PLUGIN_ALLOWLIST_GLOB = "plugins/*/llm_gateway_allowlist.txt"


def plugin_allowlist(name: str, root: Path = ROOT) -> tuple[str, ...]:
    """Paths the installed plugins add to the list called ``name``."""
    entries: list[str] = []
    for path in sorted(root.glob(PLUGIN_ALLOWLIST_GLOB)):
        for line in path.read_text(encoding="utf-8").splitlines():
            parts = line.split("#", 1)[0].split()
            if len(parts) == 2 and parts[0] == name:
                entries.append(parts[1])
    return tuple(entries)


#: The provider layer: the gateway (``src/llm``), the clients it owns
#: (``src/providers``) and a plugin's own provider module, which a plugin
#: lists as ``provider_layer``. Everything below is allowed here and
#: nowhere else.
PROVIDER_LAYER = (
    "src/llm/",
    "src/providers/",
    *plugin_allowlist("provider_layer"),
)

#: Third-party provider SDKs/clients. Import roots, so ``openai.types`` and
#: ``google.generativeai`` are matched by ``openai``/``google.generativeai``.
CLIENT_PACKAGES = frozenset(
    {
        "anthropic",
        "claude_agent_sdk",
        "claude_code_sdk",
        "cohere",
        "google.generativeai",
        "google.genai",
        "litellm",
        "mistralai",
        "ollama",
        "openai",
    }
)

#: Our own modules that *are* a client: importing one is reaching past the
#: gateway just as importing the vendor SDK is.
CLIENT_MODULES = frozenset(
    {
        "src.providers.antigravity_adapter",
        "src.providers.antigravity_cli_provider",
        "src.providers.antigravity_coding_client",
        "src.providers.chatgpt_adapter",
        "src.providers.chatgpt_subscription_provider",
        "src.providers.claude_code_adapter",
        "src.providers.codex_subscription_client",
        "src.providers.claude_code_provider",
        "src.providers.fake_provider",
        "src.providers.litellm_provider",
        "src.providers.ollama_provider",
    }
)

# These imports provide bookkeeping only and cannot call a model. A mixed
# import including a client is still reported.
NON_CLIENT_IMPORTS = {
    "src.providers.claude_code_provider": {"ProviderNotStartedError"},
    "src.providers.codex_subscription_client": {
        "resolve_changed_paths",
        "cleanup_run_policy_files",
    },
}

#: Client classes, by the name a call would construct them under.
CLIENT_CLASSES = frozenset(
    {
        "AntigravityCliProvider",
        "AntigravityCodingClient",
        "ChatGPTSubscriptionProvider",
        "CodexSubscriptionClient",
        "ClaudeCodeProvider",
        "FakeEchoProvider",
        "LiteLLMProvider",
        "OllamaProvider",
    }
)

#: The functions that build a client. The gateway calls one of these (as its
#: ``provider_factory``); a role asks the gateway for a run instead.
PROVIDER_FACTORIES = frozenset(
    {
        "acquire_pool_account",
        "build_claude_code_provider",
        "build_coding_client",
        "build_fake_provider",
        "build_gemini_subscription_provider",
        "build_litellm_provider",
        "build_ollama_provider",
        "build_provider",
        "create_provider",
        "create_provider_for_agent",
        "create_provider_for_role",
    }
)

#: Every method of the provider layer that reaches the model: the protocol's
#: own :meth:`src.providers.base.LLMProvider.complete` and the one modality
#: that has a method of its own,
#: :meth:`src.providers.ollama_provider.OllamaProvider.complete_with_image`.
#: Calling any of them is calling the model, so each must be named here — a
#: call this set does not know about is a model call with no run-log line.
#: The gateway's :meth:`GatewayRun.complete` (``method=`` for the vision
#: call) is what wraps them.
CLIENT_CALL_METHODS = frozenset({"complete", "complete_with_image"})

#: Receiver names that say the object being called *is* a gateway run, the one
#: thing :data:`CLIENT_CALL_METHODS` may be called on outside the provider
#: layer: ``run.complete()`` and ``active.complete()`` record the attempt.
#: Everything else is read as a model client, so ``provider.complete()``,
#: ``self._llm.complete()`` *and* ``self._backend.complete()`` are all flagged
#: — a new role cannot slip past by naming its client something this file has
#: never heard of. A name, not a type: the check stays deterministic and needs
#: no imports.
GATEWAY_RECEIVER_MARKERS = ("run", "gateway", "active")

#: Functions that import by name at runtime. ``import_module("anthropic")``
#: reaches the same client as ``import anthropic`` while leaving no ``import``
#: node behind, so the module named in the literal is checked too.
DYNAMIC_IMPORT_FUNCTIONS = frozenset({"__import__", "import_module"})

#: Provider CLIs. Spawning one of these is the same violation as importing
#: its SDK — it is how ``ClaudeCodeProvider`` itself calls the model.
CLIENT_BINARIES = frozenset({"agy", "claude", "codex", "opencode"})

#: Functions that spawn a process, by attribute name (``subprocess.run``,
#: ``asyncio.create_subprocess_exec``, …).
SPAWN_FUNCTIONS = frozenset(
    {
        "Popen",
        "call",
        "check_call",
        "check_output",
        "create_subprocess_exec",
        "create_subprocess_shell",
        "run",
    }
)

#: Call sites that build their own provider and predate the gateway
#: (COM-133's migration list). This list may only shrink: a file that no
#: longer reaches a factory is reported as a stale entry, and a file that is
#: not on it fails the check. Nothing may be added — a new role opens a
#: gateway run.
UNMIGRATED_CALL_SITES = frozenset(
    {
        "src/agents/tools.py",
        "src/cli/commands_init.py",
        "src/config/settings.py",
        "src/export/image_analyzer.py",
        "src/export/local_diagram.py",
        # The plugin trees, from the walk that brought them under this check:
        # each plugin lists its own as ``unmigrated_call_site``. Same rule as
        # above: shrink-only, nothing may be added.
        *plugin_allowlist("unmigrated_call_site"),
    }
)

#: Call sites that call a provider they were handed instead of opening a
#: gateway run, and predate the gateway. Shrink-only, exactly like
#: :data:`UNMIGRATED_CALL_SITES`: a file that no longer calls a provider
#: directly is reported as a stale entry, and a file that is not on the list
#: fails the check. Nothing may be added — a new role opens a gateway run
#: and calls :meth:`GatewayRun.complete`, which records the attempt.
UNRECORDED_PROVIDER_CALLS = frozenset()

CLIENT = "provider-client"
FACTORY = "provider-factory"
CALL = "provider-call"

#: Each flagged kind and the list that freezes its pre-gateway call sites.
#: ``CLIENT`` has none: importing or building a client is never allowed.
MIGRATION_LISTS: dict[str, frozenset[str]] = {
    FACTORY: UNMIGRATED_CALL_SITES,
    CALL: UNRECORDED_PROVIDER_CALLS,
}


@dataclass(frozen=True)
class Violation:
    """One flagged place: what was reached, where, and under which rule."""

    path: str
    line: int
    kind: str
    detail: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.kind}: {self.detail}"


def _in_provider_layer(rel_path: str) -> bool:
    return rel_path.startswith(PROVIDER_LAYER)


def _matches_package(module: str, packages: frozenset[str]) -> str | None:
    """The client package ``module`` belongs to (``openai.types`` → ``openai``)."""
    for package in packages:
        if module == package or module.startswith(f"{package}."):
            return package
    return None


def _called_client(node: ast.Call) -> str | None:
    """The provider a call reaches the model through, ``self._provider``-style.

    ``None`` unless the method is the provider protocol's own call method, and
    then only when the receiver is *not* a gateway run: ``run.complete()`` is
    the replacement this check pushes call sites towards, while any other
    receiver — ``provider``, ``self._llm``, ``self._backend`` — is read as a
    model client, so a role cannot escape by renaming the client it holds.
    """
    if not isinstance(node.func, ast.Attribute):
        return None
    if node.func.attr not in CLIENT_CALL_METHODS:
        return None
    receiver = node.func.value
    if isinstance(receiver, ast.Name):
        name = receiver.id
    elif isinstance(receiver, ast.Attribute):
        name = receiver.attr
    else:
        return None
    lowered = name.lower()
    if any(marker in lowered for marker in GATEWAY_RECEIVER_MARKERS):
        return None
    return f"{name}.{node.func.attr}"


def _dynamic_import(node: ast.Call) -> str | None:
    """The client module a runtime import names, if it is a literal here."""
    name = (
        node.func.attr
        if isinstance(node.func, ast.Attribute)
        else getattr(node.func, "id", "")
    )
    if name not in DYNAMIC_IMPORT_FUNCTIONS:
        return None
    arguments = [
        *node.args,
        *(keyword.value for keyword in node.keywords if keyword.arg == "name"),
    ]
    for argument in arguments[:1]:
        if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
            module = argument.value
            if _matches_package(module, CLIENT_PACKAGES) or module in CLIENT_MODULES:
                return module
    return None


def _spawned_binary(node: ast.Call) -> str | None:
    """The literal binary a spawn call runs, if it is written down here."""
    name = (
        node.func.attr
        if isinstance(node.func, ast.Attribute)
        else getattr(node.func, "id", "")
    )
    if name not in SPAWN_FUNCTIONS:
        return None
    for argument in [*node.args, *(keyword.value for keyword in node.keywords)]:
        candidates: list[ast.expr] = []
        if isinstance(argument, ast.List | ast.Tuple):
            candidates = list(argument.elts[:1])
        else:
            candidates = [argument]
        for candidate in candidates:
            if isinstance(candidate, ast.Constant) and isinstance(candidate.value, str):
                # ``.split()`` on a blank or whitespace-only literal yields no
                # tokens, so the first one is asked for only once there is one:
                # a crash is a traceback, not the verdict this check owes CI.
                tokens = candidate.value.split()
                binary = Path(tokens[0]).name if tokens else ""
                if binary in CLIENT_BINARIES:
                    return binary
    return None


def _check_module(rel_path: str, tree: ast.AST) -> list[Violation]:
    """Every provider client and provider factory one module reaches."""
    found: list[Violation] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if (
                    _matches_package(alias.name, CLIENT_PACKAGES)
                    or alias.name in CLIENT_MODULES
                ):
                    found.append(
                        Violation(
                            rel_path, node.lineno, CLIENT, f"imports {alias.name!r}"
                        )
                    )
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if all(
                alias.name in NON_CLIENT_IMPORTS.get(module, ()) for alias in node.names
            ):
                continue
            if _matches_package(module, CLIENT_PACKAGES) or module in CLIENT_MODULES:
                imported = ", ".join(alias.name for alias in node.names)
                found.append(
                    Violation(
                        rel_path,
                        node.lineno,
                        CLIENT,
                        f"imports {imported} from {module!r}",
                    )
                )
                continue
            for alias in node.names:
                if alias.name in CLIENT_CLASSES:
                    found.append(
                        Violation(
                            rel_path,
                            node.lineno,
                            CLIENT,
                            f"imports client {alias.name!r} from {module!r}",
                        )
                    )
        elif isinstance(node, ast.Call):
            name = (
                node.func.attr
                if isinstance(node.func, ast.Attribute)
                else getattr(node.func, "id", "")
            )
            if name in CLIENT_CLASSES:
                found.append(
                    Violation(rel_path, node.lineno, CLIENT, f"constructs {name}()")
                )
            elif name in PROVIDER_FACTORIES:
                found.append(
                    Violation(rel_path, node.lineno, FACTORY, f"calls {name}()")
                )
            dynamic = _dynamic_import(node)
            if dynamic:
                found.append(
                    Violation(
                        rel_path,
                        node.lineno,
                        CLIENT,
                        f"imports {dynamic!r} at runtime",
                    )
                )
            binary = _spawned_binary(node)
            if binary:
                found.append(
                    Violation(
                        rel_path, node.lineno, CLIENT, f"spawns the {binary!r} CLI"
                    )
                )
            called = _called_client(node)
            if called:
                found.append(
                    Violation(rel_path, node.lineno, CALL, f"calls {called}()")
                )
    return found


def source_roots(root: Path = ROOT, source_root: Path | None = None) -> list[Path]:
    """Every tree to walk: the core package and each plugin's package.

    ``source_root`` pins the walk to one tree (what the tests of this check
    do against a synthetic role); otherwise ``src/`` and every
    :data:`SOURCE_ROOT_GLOBS` match that exists are walked.
    """
    if source_root is not None:
        return [source_root]
    roots = [root / "src"]
    for pattern in SOURCE_ROOT_GLOBS:
        roots.extend(sorted(path for path in root.glob(pattern) if path.is_dir()))
    return [path for path in roots if path.exists()]


def source_files(source_root: Path = SOURCE_ROOT) -> list[Path]:
    """Every source file of the checked tree, in a stable order."""
    return sorted(
        path for path in source_root.rglob("*.py") if "__pycache__" not in path.parts
    )


def scan(root: Path = ROOT, source_root: Path | None = None) -> list[Violation]:
    """Every provider client/factory reached outside the provider layer.

    The provider layer itself is skipped: it is what the rule protects, not
    what the rule forbids. Factory and direct-call sites are reported whether
    or not they are on their :data:`MIGRATION_LISTS` — filtering those is
    :func:`violations`' job, so the lists can be checked for stale entries.
    """
    found: list[Violation] = []
    walked = [
        path for tree in source_roots(root, source_root) for path in source_files(tree)
    ]
    for path in walked:
        rel_path = path.relative_to(root).as_posix()
        if _in_provider_layer(rel_path):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except SyntaxError as exc:  # a file that cannot be parsed cannot be cleared
            found.append(
                Violation(rel_path, exc.lineno or 0, CLIENT, f"cannot be parsed: {exc}")
            )
            continue
        found.extend(_check_module(rel_path, tree))
    return found


def violations(root: Path = ROOT, source_root: Path | None = None) -> list[Violation]:
    """The flagged places that are not on their kind's migration list."""
    return [
        violation
        for violation in scan(root, source_root)
        if violation.path not in MIGRATION_LISTS.get(violation.kind, frozenset())
    ]


def stale_call_sites(root: Path = ROOT, source_root: Path | None = None) -> list[str]:
    """Migration-list entries that no longer reach a provider — remove them.

    One line per (list, file), because a file may be frozen for one kind and
    clean for the other: what the entry claims is named, so the fix is to
    delete that entry and not the other.
    """
    found = scan(root, source_root)
    stale: list[str] = []
    for kind, listed in MIGRATION_LISTS.items():
        reached = {violation.path for violation in found if violation.kind == kind}
        stale.extend(f"{path} ({kind})" for path in sorted(listed - reached))
    return sorted(stale)


def main() -> int:
    found = violations()
    stale = stale_call_sites()
    for violation in found:
        print(violation)
    for entry in stale:
        print(f"{entry}: stale migration-list entry: no provider is reached here")
    if found or stale:
        print(
            f"\n{len(found) + len(stale)} problem(s): every model call goes through "
            "src/llm/gateway.py (COM-133) — ask the gateway for a run instead of "
            "building a provider client.",
            file=sys.stderr,
        )
        return 1
    print(f"ok: no provider client outside {' or '.join(PROVIDER_LAYER)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
