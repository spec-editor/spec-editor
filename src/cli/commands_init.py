"""CLI subcommand."""

import asyncio
import os
import re
import shutil
import subprocess
import sys
import uuid
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any

import click
import yaml
from rich.panel import Panel
from rich.table import Table

from src.agents.constants import (
    ALL_PROVIDERS,
    DEFAULT_CHAT_MODEL,
    DEFAULT_METHODOLOGY,
    DEFAULT_REASONING_MODEL,
    LOCAL_ENDPOINT,
    PROVIDER_ENV_VARS,
)
from src.cli.commands import (
    _BUILTIN_METHODOLOGIES,
    _EXAMPLE_TEMPLATE,
    cli,
    console,
)
from src.cli.options import json_output_option
from src.config.methodology import (
    Methodology,
    MethodologyManager,
    load_methodology,
)
from src.config.methodology_catalog import (
    describe_catalog,
    locale_language,
    select_methodology,
    version_stem,
)
from src.config.methodology_gen import (
    GeneratedMethodology,
    MethodologyGenerationError,
    MethodologyGenerator,
)
from src.config.settings import AgentConfig, AgentsConfig
from src.tracing import implements, implements_module

implements_module("COM-2265", "COM-2983")


_INIT_PROVIDER = "claude-code"
_INIT_REASONING_MODEL = "opus"
_INIT_CHAT_MODEL = "sonnet"

#: Default (reasoning_model, chat_model) for non-subscription providers in `init`.
_PROVIDER_DEFAULT_MODELS: dict[str, tuple[str, str]] = {
    "deepseek": (DEFAULT_REASONING_MODEL, DEFAULT_CHAT_MODEL),
    "openai": ("openai/gpt-5", "openai/gpt-4o-mini"),
    "anthropic": ("anthropic/claude-opus-4-1", "anthropic/claude-sonnet-4-5"),
    "google": ("gemini/gemini-2.5-pro", "gemini/gemini-2.5-flash"),
    "groq": ("groq/llama-3.3-70b-versatile", "groq/llama-3.1-8b-instant"),
    "ollama": ("ollama/qwen3:32b", "ollama/qwen3:8b"),
    "litellm": (DEFAULT_REASONING_MODEL, DEFAULT_CHAT_MODEL),
    LOCAL_ENDPOINT: ("qwen4-35b-a3b", "qwen4-35b-a3b"),
}

_NO_API_KEY_PROVIDERS = frozenset({"ollama"})
_DEFAULT_LOCAL_ENDPOINT_URL = "http://127.0.0.1:8081/v1"


def _default_models_for_provider(provider: str) -> tuple[str, str]:
    """Return (reasoning_model, chat_model) defaults for ``provider``."""
    from src.providers.subscriptions import get_subscription_adapter

    sub_adapter = get_subscription_adapter(provider)
    if sub_adapter is not None:
        return sub_adapter.default_reasoning_model, sub_adapter.default_chat_model
    return _PROVIDER_DEFAULT_MODELS.get(
        provider, (DEFAULT_REASONING_MODEL, DEFAULT_CHAT_MODEL)
    )


# ======================================================================
# init
# ======================================================================

_EXAMPLE_TEMPLATE = """\
# Online Bookstore — Requirements

A web application for selling books online. Customers browse a catalog,
add items to cart, and complete purchases with credit card payment.

## Purpose
Replace the existing spreadsheet-based order system with a self-service
web store for retail customers.

## Key Features
- Book catalog with search by title, author, and category
- Shopping cart with quantity management
- Checkout: shipping address, credit card payment, order confirmation
- User accounts: registration, login, order history
- Admin dashboard: inventory management, order processing, discount codes

## Constraints
- Page load time < 2 seconds under normal load
- Support 1000 concurrent users during peak hours
- PCI-DSS compliance for credit card payments
- GDPR compliance for user data (export, deletion)
- Inventory must not oversell (concurrent checkout safety)
"""


def _check_code_available() -> bool:
    """Check if VSCode CLI is available."""
    import shutil

    return shutil.which("code") is not None


def _check_project_initialized(project_path: Path) -> bool:
    """Check if a spec-editor project is already initialized."""
    return (project_path / "methodology.yaml").exists()


def _read_existing_config(project_path: Path) -> dict[str, Any]:
    """Read existing configuration for smart defaults on re-init."""
    defaults: dict[str, Any] = {}

    agents_yaml = project_path / "agents.yaml"
    if agents_yaml.exists():
        try:
            text = agents_yaml.read_text(encoding="utf-8")
            if not _has_v2_agents_header(text):
                return defaults
            config = yaml.safe_load(text)
            profiles = config.get("llm_profiles", {})
            reasoning = profiles.get("reasoning", {}).get("chain", [])
            chat = profiles.get("chat", {}).get("chain", [])
            if reasoning:
                defaults["agent_1_provider"] = reasoning[0]["provider"]
                defaults["agent_1_model"] = reasoning[0]["model"]
            if chat:
                defaults["agent_2_model"] = chat[0]["model"]
        except Exception:
            pass

    return defaults


@implements("COM-2253", "MOD-002.preserve_existing_content")
def _init_path_available(path: Path) -> bool:
    """Report a name clash without replacing existing content."""
    clash = path
    if path.parent.is_symlink() or (path.parent.exists() and not path.parent.is_dir()):
        clash = path.parent
    elif not (path.exists() or path.is_symlink()):
        return True
    console.print(
        f"  Name clash: {clash} — keeping existing content.",
        markup=False,
        soft_wrap=True,
    )
    return False


@implements("COM-2253")
def _has_existing_code(project_path: Path) -> bool:
    """Treat content outside spec-editor's own paths as an existing project."""
    from src.config.project_runtime_paths import PROJECT_OWN_PATHS

    return project_path.is_dir() and any(
        entry.name not in PROJECT_OWN_PATHS for entry in project_path.iterdir()
    )


_CODE_SUFFIXES = {".py", ".ts", ".tsx"}
_NON_CODE_DIRS = {"node_modules", ".venv", "venv", "__pycache__", "dist", "build"}


def _holds_code_tree(project_path: Path) -> bool:
    """True when the folder holds a Python or TypeScript source file."""
    for _root, dirs, files in os.walk(project_path):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in _NON_CODE_DIRS]
        if any(Path(f).suffix in _CODE_SUFFIXES for f in files):
            return True
    return False


@implements("COM-2652")
def print_init_next_step(project_path: Path) -> None:
    """Print the closing Available paths table for the folder.


    A code folder gets reengineer first, with or without a commercial
    plugin, and its row carries no plugin remark; an empty folder's table
    has no reengineer row.
    """
    table = Table(title="Available paths")
    table.add_column("Command", style="cyan")
    table.add_column("Description", style="dim")
    if _holds_code_tree(project_path):
        table.add_row("spec-editor reengineer", "Model the existing code")
    table.add_row("spec-editor ui", "Browser-based interface")
    table.add_row("spec-editor source add", "Connect a source of requirements")
    table.add_row("spec-editor status", "View project state")
    table.add_row("spec-editor mcp install", "Register the MCP server in agent clients")
    console.print(table)


@implements("COM-2744.guard_reengineer_methodology", "COM-2744")
def _offer_methodology_upgrade(
    project_path: Path, language: str | None, ask: bool
) -> None:
    """Offer `methodology upgrade` when the copy lacks types of its template."""
    from src.config.methodology import (
        missing_reengineer_types,
        upgrade_project_methodology,
    )

    try:
        missing = missing_reengineer_types(
            project_path, _BUILTIN_METHODOLOGIES, language
        )
    except (FileNotFoundError, ValueError):
        return
    if not missing:
        return
    names = ", ".join(f"{aspect}.{name}" for aspect, name in missing)
    console.print(
        f"[yellow]methodology.yaml does not declare the types "
        f"{names}; reengineer needs them.[/yellow]"
    )
    console.print(
        "  The upgrade only adds missing element types, relationship types and attributes. "
        "Unchanged: everything methodology.yaml already declares and the model "
        "elements under aspects/, including their types, ids and titles."
    )
    if not ask:
        console.print("  Run: spec-editor methodology upgrade")
        return
    if click.confirm("  Merge them from the product template now?", default=True):
        upgrade_project_methodology(project_path, _BUILTIN_METHODOLOGIES, language)
        console.print("  [green]methodology.yaml upgraded.[/green]")


def _check_methodology_name_or_exit(methodology: str) -> None:
    """Exit with an error if `methodology` isn't a valid catalog choice.

    Names starting with "_" (e.g. "_kernel") are internal building blocks
    (see ``data/methodologies/_kernel.yaml``, contract 6.5a), not
    selectable methodologies — never a valid init choice.
    """
    method_path = _BUILTIN_METHODOLOGIES / f"{methodology}.yaml"
    if methodology.startswith("_") or not method_path.exists():
        available = [
            p.stem
            for p in _BUILTIN_METHODOLOGIES.glob("*.yaml")
            if not p.stem.startswith("_")
        ]
        console.print(
            f"[red]Methodology '{methodology}' not found.[/red] "
            f"Available: {', '.join(available)}"
        )
        raise SystemExit(1)


def _provider_for_generation(
    provider: str, model: str, api_key: str, *, project_path: Path
):
    """Build the LLM provider for methodology generation during `init`
    (contract 6.5c), before ``agents.yaml``/``.env`` exist, from the
    provider/model/api_key answers already collected by the "LLM
    Configuration" questions — via the existing
    ``src.config.settings.create_provider`` factory (no agent registry
    exists yet at this point in `init`).

    ``project_path`` is the directory `init` is initializing. It is passed
    on because every provider factory owes it to ``create_provider``
    (COM-162) — a role provider built without it resolves its MCP access
    against the process's working directory instead of the project. Here
    the directory may not exist yet, which is fine: the transport probe
    treats it as a project with nothing to read.

    ``create_provider`` resolves the API key through
    ``src.secrets.create_secret_provider``, whose default ("env") backend
    is a snapshot of ``os.environ`` taken at construction time — it has no
    visibility into the key the user just typed at the prompt, since
    ``.env``/``agents.yaml`` haven't been written yet at this point in
    `init`. This temporarily sets the provider's own env var so that
    lookup finds it, then restores whatever was there before (even on
    error) — a plain provider factory call has no side effects otherwise.
    """
    from src.agents.constants import PROVIDER_ENV_VARS
    from src.config.settings import create_provider

    env_var = PROVIDER_ENV_VARS.get(provider, f"{provider.upper()}_API_KEY")
    previous = os.environ.get(env_var)
    if api_key:
        os.environ[env_var] = api_key
    try:
        config = AgentConfig(
            provider=provider,
            model=model,
            temperature=0.4,
            max_tokens=4096,
            role="methodology_generator",
        )
        return create_provider(config, project_path=project_path)
    finally:
        if previous is None:
            os.environ.pop(env_var, None)
        else:
            os.environ[env_var] = previous


def _run_generation(
    *,
    provider: str,
    model: str,
    api_key: str,
    domain_text: str,
    interactive: bool,
    auto_yes: bool,
    project_path: Path,
) -> "GeneratedMethodology | None":
    """Run the generator (6.5c) for `domain_text`; return the proposal
    ONLY if a human confirmed writing it (or `auto_yes`) — otherwise
    ``None``, so the caller falls back to the catalog default. Never
    writes anything to disk itself — "LLM proposes, host commits".
    """
    if not domain_text or not domain_text.strip():
        console.print(
            "[red]--generate-methodology requires a non-empty domain "
            "description (--domain).[/red]"
        )
        raise SystemExit(1)

    llm_provider = _provider_for_generation(
        provider, model, api_key, project_path=project_path
    )
    generator = MethodologyGenerator(llm_provider)
    console.print(f"\n[bold]Generating a methodology for:[/bold] {domain_text}")
    try:
        result = asyncio.run(generator.generate(domain_text))
    except MethodologyGenerationError as exc:
        console.print(f"[red]Methodology generation failed:[/red] {exc}")
        if not interactive:
            raise SystemExit(1)
        return None

    console.print(f"  [green]Summary:[/green] {result.summary}")
    if interactive:
        console.print(
            Panel(result.yaml_text, title="Proposed methodology.yaml", expand=False)
        )

    if auto_yes:
        return result
    if not interactive:
        return None  # unreachable in practice — non-interactive requires --yes
    if click.confirm("  Write this generated methodology.yaml?", default=False):
        return result
    return None


def _resolve_methodology(
    *,
    domain: str | None,
    generate_methodology: bool,
    auto_yes: bool,
    non_interactive: bool,
    provider: str,
    model: str,
    api_key: str,
    project_path: Path,
) -> tuple[str, "GeneratedMethodology | None", str]:
    """Resolve the methodology to use when ``--methodology`` was NOT given
    explicitly (contract 6.5b/6.5c — catalog selection, or generation on
    request). Returns ``(name, generated, domain_text)`: `generated` is set
    only when a proposal was generated AND confirmed, in which case `name` is
    `generated.methodology.name` (informational only — the caller writes
    `generated.yaml_text` directly, never a catalog file, when `generated`
    is not None). `domain_text` is what the project said it is about — the
    ``--domain`` value or the answer to the prompt — which the Product
    Manager reads as the project's tags when it forms the starting team
    (COM-080).
    """
    manager = MethodologyManager(_BUILTIN_METHODOLOGIES)
    catalog = describe_catalog(manager)

    if non_interactive:
        if generate_methodology:
            if not (auto_yes and domain):
                console.print(
                    "[red]--generate-methodology with --non-interactive "
                    "requires both --yes and --domain.[/red]"
                )
                raise SystemExit(1)
            generated = _run_generation(
                provider=provider,
                model=model,
                api_key=api_key,
                domain_text=domain,
                interactive=False,
                auto_yes=True,
                project_path=project_path,
            )
            if generated is None:
                raise SystemExit(1)  # _run_generation already exited on failure
            return generated.methodology.name, generated, domain

        if domain:
            matches = select_methodology(catalog, domain)
            top = matches[0] if matches else None
            name = top.name if top and top.score > 0 else DEFAULT_METHODOLOGY
            return name, None, domain

        return DEFAULT_METHODOLOGY, None, ""

    # ── Interactive ──
    console.print("\n[bold]Methodology[/bold]")
    if generate_methodology:
        domain_text = (
            domain
            if domain is not None
            else click.prompt("  Describe the domain", default="")
        )
        generated = _run_generation(
            provider=provider,
            model=model,
            api_key=api_key,
            domain_text=domain_text,
            interactive=True,
            auto_yes=auto_yes,
            project_path=project_path,
        )
        if generated is not None:
            return generated.methodology.name, generated, domain_text
        console.print(
            "  [yellow]Generation declined — using the default methodology.[/yellow]"
        )
        return DEFAULT_METHODOLOGY, None, domain_text

    domain_text = (
        domain
        if domain is not None
        else click.prompt(
            "  Describe the domain (leave blank for the default methodology)",
            default="",
        )
    )
    matches = select_methodology(catalog, domain_text)
    top = matches[0] if matches else None

    if not domain_text.strip():
        return (top.name if top else DEFAULT_METHODOLOGY), None, domain_text

    if top is not None and top.score > 0:
        console.print(f"  Best match: [cyan]{top.name}[/cyan] (score {top.score:.2f})")
        for reason in top.reasons:
            console.print(f"    - {reason}")
        if click.confirm(f"  Use methodology '{top.name}'?", default=True):
            return top.name, None, domain_text
    else:
        console.print("  [yellow]No good catalog match for that domain.[/yellow]")

    if click.confirm(
        "  Generate a methodology for this domain instead?", default=False
    ):
        generated = _run_generation(
            provider=provider,
            model=model,
            api_key=api_key,
            domain_text=domain_text,
            interactive=True,
            auto_yes=auto_yes,
            project_path=project_path,
        )
        if generated is not None:
            return generated.methodology.name, generated, domain_text

    console.print("  [yellow]Using the default methodology.[/yellow]")
    return DEFAULT_METHODOLOGY, None, domain_text


@implements("COM-2895", "COM-2895.require_tty_or_hint")
def require_tty_or_hint(non_interactive: bool) -> None:
    """Exit with a --non-interactive hint when stdin is not a terminal."""
    if non_interactive:
        return
    stdin = sys.stdin
    if stdin is not None and stdin.isatty():
        return
    if stdin is not None:
        try:
            if stdin.seekable():
                pos = stdin.tell()
                has_data = bool(stdin.read(1))
                stdin.seek(pos)
                if has_data:
                    return
        except (OSError, ValueError, AttributeError):
            pass
    raise click.ClickException(
        "Standard input is not a terminal; re-run with --non-interactive "
        "(e.g. `spec-editor init --non-interactive`)."
    )


@implements("COM-600")
def _build_init_dry_run_plan(
    project_path: Path,
    *,
    methodology: str | None,
    language: str | None,
    with_example: bool,
    is_reinit: bool,
    has_existing_code: bool,
    seed_model: bool,
    seed_host: bool,
    modules: dict[str, str],
) -> dict[str, Any]:
    """Return the structured plan of files and settings ``init`` would write."""
    existing = _read_existing_config(project_path)

    def _free(rel: str) -> bool:
        target = project_path / rel
        return not (target.exists() or target.is_symlink())

    files: list[str] = []
    if _free("methodology.yaml"):
        files.append("methodology.yaml")
    if _free("local.yaml"):
        files.append("local.yaml")
    files.append("agents.yaml")
    if _free("agents.composed.yaml"):
        files.append("agents.composed.yaml")
    if seed_model:
        files.append("project.yaml")
    if seed_host:
        host_type = "host"
        files.append(f"aspects/hosts/{host_type.upper()}-local.md")
    if with_example and not has_existing_code and _free("source/readme.md"):
        files.append("source/readme.md")
    if is_reinit or _free("skills"):
        files.append("skills/")
    files.append(".gitignore")

    settings: dict[str, Any] = {
        "methodology": methodology or DEFAULT_METHODOLOGY,
        "language": language,
        "provider": existing.get("agent_1_provider", _INIT_PROVIDER),
        "reasoning_model": existing.get("agent_1_model", _INIT_REASONING_MODEL),
        "chat_model": existing.get("agent_2_model", _INIT_CHAT_MODEL),
        "modules": modules,
        "with_example": with_example,
        "is_reinit": is_reinit,
    }
    return {
        "dry_run": True,
        "project_path": str(project_path),
        "files": files,
        "settings": settings,
    }


@implements("COM-600")
def _print_init_dry_run_plan(plan: dict[str, Any]) -> None:
    """Print the planned files and settings for ``init --dry-run``."""
    files = plan.get("files") or []
    settings = plan.get("settings") or {}
    if files:
        console.print("\n[bold]Planned files:[/bold]")
        for rel in files:
            console.print(f"  - {rel}", markup=False)
    printed_settings = {
        key: value
        for key, value in settings.items()
        if key != "modules" and value is not None
    }
    if printed_settings:
        console.print("\n[bold]Planned settings:[/bold]")
        for key, value in printed_settings.items():
            console.print(f"  {key}: {value}", markup=False)


@cli.command()
@click.argument("folder", required=False, type=click.Path())
@click.option(
    "--path",
    "-p",
    default=None,
    type=click.Path(),
    help="Project directory to initialize (default: current directory)",
)
@click.option(
    "--methodology",
    "-m",
    default=None,
    help="Methodology name (skips domain selection/generation entirely — contract 6.5b/6.5c)",
)
@click.option(
    "--domain",
    default=None,
    help="Domain description for methodology selection (6.5b) or generation (6.5c, needs --generate-methodology)",
)
@click.option(
    "--language",
    default=None,
    help="Language version of the catalog methodology (default: from the locale, else en)",
)
@click.option(
    "--generate-methodology",
    is_flag=True,
    help="Generate a new methodology for --domain instead of picking from the catalog (6.5c)",
)
@click.option(
    "--yes",
    is_flag=True,
    help="Auto-confirm the methodology selection/generation prompts (required with --non-interactive --generate-methodology)",
)
@click.option(
    "--provider",
    default=None,
    type=click.Choice(list(ALL_PROVIDERS)),
    help="LLM provider to configure (default: claude-code in --non-interactive mode)",
)
@click.option(
    "--endpoint-url",
    default=None,
    help="OpenAI-compatible base URL when --provider local-endpoint is selected",
)
@click.option(
    "--non-interactive", is_flag=True, help="Skip interactive prompts, use defaults"
)
@click.option(
    "--with-example",
    is_flag=True,
    help="Include a sample requirements document to try spec-editor status",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Show what would be created without writing anything",
)
@json_output_option
@implements(
    "DSC-005",
    "COM-2253",
    "MOD-002.preserve_existing_content",
    "STE-059",
    "COM-1313",
    "COM-274",
    "COM-2255",
    "COM-2656",
    "COM-1350",
    "COM-1321",
    "COM-600",
    "COM-1323",
    "COM-2783",
    "COM-2653",
    "COM-2786",
    "COM-2785",
    "COM-859",
    "COM-3076",
    note="defaults are written without asking when non-interactive.; offer the language versions; default from the locale.; a fresh project starts quiet: starting KPIs are; web interface line + Available paths (existing commands only).; offer `mcp install` for the detected agent environments.; the suggested command parses as written.; seed agents from the same roles as a fresh init.; a first init keeps an existing skills path as it is;; init over an earlier setup takes the shipped skills.; routes are reconciled only against a kept registry.; the summary must not allocate ports in a file",
)
def init(
    folder: str | None,
    path: str | None,
    methodology: str | None,
    domain: str | None,
    language: str | None = None,
    generate_methodology: bool = False,
    yes: bool = False,
    provider: str | None = None,
    endpoint_url: str | None = None,
    non_interactive: bool = False,
    with_example: bool = False,
    dry_run: bool = False,
) -> dict[str, Any] | None:
    """Initialize a new specification project in FOLDER (same as --path).

    Interactive mode asks about LLM provider, API key,
    web UI, and — unless ``--methodology`` was given — the project's domain,
    then either picks the best-matching catalog methodology or (on request)
    generates one for that domain (contract 6.5b/6.5c). On re-init, existing
    values are shown as defaults.

    \b
    Interactive:  spec-editor init
    In a folder:  spec-editor init my-project
    Non-interactive: spec-editor init --non-interactive
    Pick by domain:   spec-editor init --non-interactive --domain "mobile banking"
    Generate:         spec-editor init --non-interactive --domain "..." --generate-methodology --yes

    """
    if folder is not None and path is not None:
        raise click.UsageError("Give the project folder or -p/--path, not both.")
    project_path = Path(folder or path or ".").resolve()
    if project_path.exists() and not project_path.is_dir():
        _init_path_available(project_path)
        raise click.ClickException(f"Project path is not a directory: {project_path}")
    is_reinit = _check_project_initialized(project_path)
    has_existing_code = _has_existing_code(project_path)
    project_was_empty = not project_path.exists() or not any(project_path.iterdir())
    seed_model = not any(
        (project_path / name).exists() or (project_path / name).is_symlink()
        for name in ("aspects", "project.yaml")
    )  # runtime/ and journal/ are created by the CLI start-up itself
    # A bound project already has its project.yaml manifest; an existing model or
    # code blocks the host (COM-2253: no test host, lock or blobs in a code project).
    seed_host = (
        not has_existing_code
        and not (project_path / "aspects").exists()
        and not (project_path / "aspects").is_symlink()
    )

    if is_reinit:
        console.print(
            f"\n[bold cyan]Re-initializing existing project:[/bold cyan] {project_path}"
        )
    else:
        console.print(
            f"\n[bold green]Creating new project:[/bold green] {project_path}"
        )

    if dry_run:
        # STE-059: print the modules: section init would write.
        from src.modules import default_module_choices

        _defaults = default_module_choices(project_path)
        plan = _build_init_dry_run_plan(
            project_path,
            methodology=methodology,
            language=language,
            with_example=with_example,
            is_reinit=is_reinit,
            has_existing_code=has_existing_code,
            seed_model=seed_model,
            seed_host=seed_host,
            modules=_defaults,
        )
        _print_init_dry_run_plan(plan)
        if _defaults:
            console.print(yaml.dump({"modules": _defaults}, default_flow_style=False))
        console.print("[dim]Dry run — no files were written.[/dim]")
        return plan

    require_tty_or_hint(non_interactive)

    if is_reinit:
        _offer_methodology_upgrade(project_path, language, ask=not non_interactive)

    methodology_explicit = methodology is not None

    if methodology_explicit:
        assert methodology is not None
        _check_methodology_name_or_exit(methodology)

    # ── Interactive questions ──
    existing = _read_existing_config(project_path)
    selected_provider = provider
    endpoint_base_url = (endpoint_url or "").strip()

    if non_interactive:
        provider = selected_provider or existing.get("agent_1_provider", _INIT_PROVIDER)
        default_reasoning, default_chat = _default_models_for_provider(provider)
        same = existing.get("agent_1_provider") == provider
        model = (
            existing.get("agent_1_model", default_reasoning)
            if same
            else default_reasoning
        )
        chat_model = (
            existing.get("agent_2_model", default_chat) if same else default_chat
        )
        if provider == LOCAL_ENDPOINT and not endpoint_base_url:
            endpoint_base_url = _DEFAULT_LOCAL_ENDPOINT_URL
        api_key = ""
    else:
        console.print("\n[bold]LLM Configuration[/bold]")
        provider = selected_provider or click.prompt(
            "  Provider",
            type=click.Choice(list(ALL_PROVIDERS)),
            default=existing.get("agent_1_provider", _INIT_PROVIDER),
        )
        from src.providers.subscriptions import get_subscription_adapter

        sub_adapter = get_subscription_adapter(provider)
        default_reasoning, default_chat = _default_models_for_provider(provider)
        same = existing.get("agent_1_provider") == provider
        reasoning_default = (
            existing.get("agent_1_model", default_reasoning)
            if same
            else default_reasoning
        )
        chat_default = (
            existing.get("agent_2_model", default_chat) if same else default_chat
        )
        if provider == LOCAL_ENDPOINT:
            endpoint_base_url = endpoint_base_url or click.prompt(
                "  Endpoint base URL", default=_DEFAULT_LOCAL_ENDPOINT_URL
            )
            model = click.prompt("  Model", default=reasoning_default)
            chat_model = model
            api_key = (
                click.prompt(
                    "  API key (optional)",
                    default="",
                    hide_input=True,
                    show_default=False,
                )
                or ""
            )
        else:
            model = click.prompt("  Reasoning model", default=reasoning_default)
            chat_model = click.prompt(
                "  Chat model (for simpler tasks)", default=chat_default
            )
            if sub_adapter is not None:
                console.print(f"  [dim]{sub_adapter.init_hint}[/dim]")
                api_key = ""
            elif provider in _NO_API_KEY_PROVIDERS:
                api_key = ""
            else:
                api_key = (
                    click.prompt(
                        "  API key",
                        default="",
                        hide_input=True,
                        show_default=False,
                    )
                    or ""
                )

    # ── Modules step (COM-1022, STE-059): choose alternatives, written to modules: ──

    from src.modules import default_module_choices, list_modules

    module_choices: dict[str, str] = default_module_choices(project_path)
    if not non_interactive:
        _points = list_modules(project_path=project_path)["points"]
        _alt_points = {k: v for k, v in _points.items() if len(v["available"]) > 1}
        if _alt_points:
            console.print("\n[bold]Modules[/bold]")
        for _point, _entry in sorted(_alt_points.items()):
            module_choices[_point] = click.prompt(
                f"  {_point}",
                type=click.Choice(sorted(_entry["available"])),
                default=module_choices[_point],
            )

    # ── Methodology selection (6.5b) / generation (6.5c) ──
    # Owner decision 9 (Product/v1-design-and-plan.md line 768): the whole
    # methodology is chosen or generated only here, at init, with human
    # confirmation — never at runtime (per-task deltas are contract 6.5d,
    # via the Formulator instead).
    generated: GeneratedMethodology | None = None
    method_path = (
        _BUILTIN_METHODOLOGIES / f"{methodology}.yaml" if methodology_explicit else None
    )
    # What the project says it is about, for COM-080's domain analysis below.
    domain_text = domain or ""

    from src.methodology.content_language import detect_project_content_language

    detected_lang = detect_project_content_language(project_path)
    content_language = language or detected_lang or locale_language()

    if not methodology_explicit:
        methodology, generated, domain_text = _resolve_methodology(
            domain=domain,
            generate_methodology=generate_methodology,
            auto_yes=yes,
            non_interactive=non_interactive,
            provider=provider,
            model=model,
            api_key=api_key,
            project_path=project_path,
        )
        if generated is None:
            _catalog = describe_catalog(MethodologyManager(_BUILTIN_METHODOLOGIES))
            _lang = content_language
            if language is None and not non_interactive:
                _base = next((e for e in _catalog if e.name == methodology), None)
                _langs = sorted(
                    {
                        e.language
                        for e in _catalog
                        if _base and e.error is None and e.title == _base.title
                    }
                )
                if len(_langs) > 1:
                    _lang = click.prompt(
                        "  Language",
                        type=click.Choice(_langs),
                        default=_lang if _lang in _langs else "en",
                    )
            content_language = _lang
            methodology = version_stem(_catalog, methodology, _lang)
            method_path = _BUILTIN_METHODOLOGIES / f"{methodology}.yaml"
            _check_methodology_name_or_exit(methodology)

    # ── Create directory structure ──
    from src.config.project_runtime_paths import DOT_SPEC_EDITOR_DIR

    project_path.mkdir(parents=True, exist_ok=True)
    directories = ["aspects"]
    if not has_existing_code:
        directories.extend(["source", "sources_raw", "tests"])
    for name in directories:
        directory = project_path / name
        if _init_path_available(directory):
            directory.mkdir()

    # Create ephemeral runtime, logs, and cache strictly under .spec-editor/
    # (never top-level runtime/ or logs/). On re-init of an unmigrated legacy
    # project whose top-level runtime/ already exists, keep legacy layout so
    # fallback continues reading the existing store until migration runs.
    dot_root = project_path / DOT_SPEC_EDITOR_DIR
    legacy_reinit = (
        is_reinit
        and (project_path / "runtime").is_dir()
        and not (dot_root / "runtime").exists()
    )
    if not legacy_reinit:
        if dot_root.is_symlink() or (dot_root.exists() and not dot_root.is_dir()):
            _init_path_available(dot_root)
        else:
            for sub in ("runtime", "logs", "cache"):
                target = dot_root / sub
                if target.is_symlink() or (target.exists() and not target.is_dir()):
                    _init_path_available(target)
                elif not target.exists():
                    target.mkdir(parents=True, exist_ok=True)

    # ── Write methodology.yaml (generated, or copied from the catalog) ──
    methodology_path = project_path / "methodology.yaml"
    write_methodology = _init_path_available(methodology_path)
    if generated is not None:
        method = generated.methodology
        if write_methodology:
            methodology_path.write_text(generated.yaml_text, encoding="utf-8")
    else:
        assert method_path is not None
        try:
            method = load_methodology(method_path)
        except Exception as exc:
            console.print(f"[red]Error loading methodology:[/red] {exc}")
            raise SystemExit(1)
        if write_methodology:
            from src.config.methodology import _read_template_text

            methodology_path.write_text(
                _read_template_text(method_path), encoding="utf-8"
            )
    init_method = method
    if not write_methodology and methodology_path.is_file():
        # The runtime loader journals kernel additions; init only reads this file.
        existing_method = yaml.safe_load(methodology_path.read_text(encoding="utf-8"))
        if "version" in existing_method:
            existing_method["version"] = str(existing_method["version"])
        method = Methodology.model_validate(existing_method)
        init_method = init_method.model_copy(
            update={
                "roles": list(
                    {r.name: r for r in [*method.roles, *init_method.roles]}.values()
                )
            }
        )

    # ── Seed example source document ──
    if with_example and not has_existing_code:
        example = project_path / "source" / "readme.md"
        if _init_path_available(example):
            example.write_text(_EXAMPLE_TEMPLATE, encoding="utf-8")
            console.print(
                "  [green]✓[/green] Example requirements document added to source/"
            )

    # The project gets its own copy of the shipped SKILL.md catalog
    # (COM-051: one directory per skill, each holding a SKILL.md).
    if is_reinit or _init_path_available(project_path / "skills"):
        sync_shipped_skills(project_path)

    # ── Write agents.yaml ──
    agents_provider = "litellm" if provider == LOCAL_ENDPOINT else provider
    agents_config = _create_default_agents_config(agents_provider, model, chat_model)

    agents_yaml = _build_v2_agents_yaml(
        init_method, agents_provider, model, chat_model, agents_config
    )
    _write_agents_config(project_path / "agents.yaml", agents_yaml)

    # ── Write .env with API key ──
    if api_key and provider != LOCAL_ENDPOINT:
        env_var = PROVIDER_ENV_VARS.get(provider, f"{provider.upper()}_API_KEY")
        env_path = project_path / ".env"
        if _init_path_available(env_path):
            with env_path.open("x", encoding="utf-8") as f:
                f.write(f"{env_var}={api_key}\n")

    # ── Write local.yaml ──
    local_yaml_path = project_path / "local.yaml"
    # Policy only: machine facts live on the installation host, personal
    # settings in ~/.spec-editor/user.yaml (COM-1279).
    from src.config.layered_settings import scaffold_project_settings
    from src.providers.role_timeout import init_role_timeout_section

    keeps_registry = (project_path / "config" / "llm.models.yaml").is_file()
    fast_id, strong_id = _record_ids_for_init(project_path, provider, keeps_registry)
    init_roles = {
        **{r.name: {"llm": {"model": fast_id}} for r in init_method.roles},
        _REENGINEER_ROLE: {"llm": {"model": strong_id, "effort": "high"}},
    }
    local_extra = _init_local_llm_settings(
        provider,
        model=model,
        chat_model=chat_model,
        endpoint_url=endpoint_base_url,
        api_key=api_key,
        roles=[*PIPELINE_ROLES, *(r for r in init_roles if r not in PIPELINE_ROLES)],
    )
    if _init_path_available(local_yaml_path):
        scaffold_project_settings(
            project_path,
            role_timeout=init_role_timeout_section(),
            modules=module_choices,
            methodology_file=(
                f"{methodology}.yaml" if generated is None else "methodology.yaml"
            ),
            content_language=content_language,
            roles=init_roles,
            **local_extra,
        )
    else:
        _fill_empty_roles(project_path, init_roles)
    _scaffold_working_project(
        project_path,
        seed_model=seed_model,
        provider=provider,
        model=model,
        chat_model=chat_model,
    )
    if keeps_registry:
        reconcile_role_routes(project_path)
    if seed_host:
        scaffold_test_host(project_path)

    # ── Hosts step (REQ-123): optional, interactive only ──
    if not non_interactive and seed_model:
        from src.cli.commands_config import configure_hosts_interactive

        configure_hosts_interactive(project_path)

    # ── Plugin-owned project scaffolding ──
    # Core asks every installed plugin via the generic
    # SpecEditorPlugin.on_init_project hook instead of importing any
    # plugin module directly (core must never import a plugin). No
    # plugin installed -> no-op.
    try:
        from src.hooks import get_plugins

        for _plugin in get_plugins() if project_was_empty else ():
            try:
                _plugin.on_init_project(str(project_path))
            except Exception:
                pass
    except Exception:
        pass

    # not seeded as drafts here; `propose-starting-kpis` creates them on demand.

    # ── Starting team of roles (COM-080) ──
    if _init_path_available(project_path / "agents.composed.yaml"):
        _form_starting_team(project_path, method, domain_text)

    # ── Config validation ──
    if local_yaml_path.is_file():
        from src.config.layered_settings import read_project_settings

        _validate_project_config(
            project_path, read_project_settings(local_yaml_path.parent)
        )
    _write_ignore_rules(project_path)
    if not has_existing_code:
        _init_git_repo(project_path)
    _register_initialized_project(project_path)

    # ── Post-init summary ──
    console.print(f"\n[bold green]Project initialized:[/bold green] {project_path}")
    console.print(f"  Methodology: {method.name} v{method.version}")
    console.print(f"  Reasoning:   {provider} / {model}")
    console.print(f"  Chat:        {provider} / {chat_model}")

    from src.cli.commands_core import UI_HOST
    from src.config.project_registry import project_list, registry_home

    record = next(
        (
            r
            for r in project_list(registry_home()).values()
            if r.get("path") == str(project_path)
        ),
        {},
    )
    port = (record.get("ports") or {}).get("ui")
    if port:
        console.print(
            f"\nWeb interface: spec-editor ui → http://{UI_HOST}:{port}",
            markup=False,
            highlight=False,
        )
    else:
        console.print("\nWeb interface: spec-editor ui")
    print_init_next_step(project_path)

    if not non_interactive and sys.stdin.isatty():
        _offer_account_login(project_path, provider, model=model)

    if not non_interactive:
        offer_mcp_install(project_path)

    if not non_interactive and sys.stdin.isatty():
        _offer_vscode_install()

    if not is_reinit:
        quick_start_target = folder or path
        quick_start = (
            f"cd {quick_start_target} && spec-editor ui"
            if quick_start_target and Path(quick_start_target) != Path(".")
            else "spec-editor ui"
        )
        console.print("\n[bold]Quick start:[/bold]")
        console.print(f"  {quick_start}", markup=False, highlight=False)
        console.print(
            f"\n[bold]Prerequisites:[/bold] {_prerequisites_hint(provider, endpoint_base_url)}"
        )
        console.print("\n[bold]Add an element from the CLI:[/bold]")
        console.print(
            '  spec-editor element add --type module --title "Order Export"'
            ' --check "pytest tests -q"'
        )
    from src.journal.first_run import record_first_run_step

    record_first_run_step(project_path, "init_completed")
    return None


def _prerequisites_hint(provider: str, endpoint_url: str = "") -> str:
    """Provider-specific prerequisites line printed at the end of ``init``."""
    if provider == "claude-code":
        return (
            "a claude-code account with its own config_dir (log in once with `claude`)."
        )
    from src.providers.subscriptions import get_subscription_adapter

    sub_adapter = get_subscription_adapter(provider)
    if sub_adapter is not None:
        return sub_adapter.init_hint
    if provider == LOCAL_ENDPOINT:
        url = endpoint_url or _DEFAULT_LOCAL_ENDPOINT_URL
        return f"ensure your OpenAI-compatible endpoint ({url}) is reachable."
    if provider == "ollama":
        return "ensure Ollama is running locally (`ollama serve`)."
    env_var = PROVIDER_ENV_VARS.get(provider, f"{provider.upper()}_API_KEY")
    return f"set {env_var} in .env (or your environment)."


@implements("COM-2729")
def _offer_account_login(
    project_path: Path, provider: str, *, model: str | None = None
) -> None:
    """Offer the pool record step for subscription providers."""
    # The same step as `spec-editor account setup`.
    from src.cli.commands_agents import check_model_pool
    from src.providers.provider_setup import setup_account_login
    from src.providers.subscriptions import get_subscription_adapter

    sub_adapter = get_subscription_adapter(provider)
    if sub_adapter is None:
        return

    state = check_model_pool(str(project_path))
    # No record at all counts as no usable one: both are empty then.
    no_usable_record = state is not None and len(state[1]) == len(state[0])

    if getattr(sub_adapter, "uses_account_isolation", False):
        if not click.confirm(
            f"\nAdd a {sub_adapter.display_name} login with its own configuration "
            "directory to the model pool?",
            default=no_usable_record,
        ):
            return
        login = click.prompt(f"{sub_adapter.display_name} login (e-mail)")
        config_dir = click.prompt("Configuration directory", default="~/.claude")
        try:
            setup_account_login(
                project_path,
                login,
                config_dir,
                model=model or sub_adapter.default_reasoning_model,
            )
            console.print(f"  pool record written for {login}")
        except ValueError as exc:
            console.print(f"  [red]{exc}[/red]")
        return

    if not click.confirm(
        f"\nSet up a {sub_adapter.display_name} account in the model pool now?",
        default=no_usable_record,
    ):
        return
    default_alias = f"{provider.split('-')[0]}-main"
    alias = click.prompt("Account alias", default=default_alias)
    try:
        sub_adapter.setup_account(
            project_path,
            alias,
            model=model or sub_adapter.default_reasoning_model,
        )
        console.print(f"  pool record written for {alias} ({provider})")
    except Exception as exc:  # noqa: BLE001
        console.print(f"  [red]{exc}[/red]")
        if sub_adapter.login_hint:
            console.print(f"  [dim]{sub_adapter.login_hint}[/dim]")


@implements(
    "COM-1323", "COM-1323.offer_mcp_install", "COM-2983", "DSC-005", silent=True
)
def offer_mcp_install(project_path: Path) -> None:
    """Offer registration separately for each detected client, naming its file."""
    from src.cli.mcp_clients import CLIENTS
    from src.cli.mcp_install import http_url, install, sync_agent_instructions

    project = project_path.resolve()
    url = http_url(project)
    found = [n for n, client in CLIENTS.items() if client.detected()]
    registered: list[str] = []
    for name in found:
        client = CLIENTS[name]
        file = client.path(project)
        default = client.project_file(project) is not None
        if file.is_file():
            sname = client.server_name(project)
            entry = client.entry(project, url)
            console.print(
                f"\nExisting file: {file}\n  would add {sname} = {entry}",
                markup=False,
                highlight=False,
                soft_wrap=True,
            )
            prompt = f"Register the MCP server in {name} ({file})?"
        else:
            prompt = f"\nRegister the MCP server in {name} ({file})?"
        if click.confirm(prompt, default=default):
            registered.append(name)
            for client_name, target, status in install(project, [name]):
                console.print(
                    f"  {client_name}: {status} ({target})",
                    markup=False,
                    highlight=False,
                    soft_wrap=True,
                )
    seen_instructions: set[Path] = set()
    for name in registered:
        inst_path = CLIENTS[name].instruction_path(project)
        if inst_path is None or inst_path in seen_instructions:
            continue
        seen_instructions.add(inst_path)
        if click.confirm(
            f"\nAdd Spec Editor coding-agent instructions to {inst_path}?",
            default=False,
        ):
            for client_name, target, status in sync_agent_instructions(
                project, [name], consent=True
            ):
                console.print(
                    f"  {client_name} instructions: {status} ({target})",
                    markup=False,
                    highlight=False,
                    soft_wrap=True,
                )
    if not found:
        console.print(
            "\n[dim]Register the MCP server later: spec-editor mcp install --all[/dim]"
        )


@implements("COM-1342", silent=True)
def _offer_vscode_install() -> None:
    """Offer installing or upgrading the bundled VS Code extension during init."""
    if not _check_code_available():
        return
    from src.cli import commands_vscode

    vsix_path = commands_vscode._find_vsix()
    if vsix_path is None:
        return
    target = commands_vscode._vsix_version(vsix_path)
    try:
        current = commands_vscode.installed_version()
    except Exception:
        current = None
    if (
        current
        and target
        and commands_vscode._normalize_release(current)
        == commands_vscode._normalize_release(target)
    ):
        return
    if current:
        prompt = (
            f"\nUpgrade the Spec Editor VS Code extension "
            f"({current} -> {target or vsix_path.name})?"
        )
    else:
        prompt = "\nInstall the Spec Editor VS Code extension?"
    if not click.confirm(prompt, default=True):
        return
    try:
        _, detail = commands_vscode.install_vsix_file(vsix_path)
        console.print(f"  Installed Spec Editor VS Code extension {detail}")
    except click.ClickException as exc:
        console.print(
            f"  [yellow]VS Code extension install skipped: {exc.message}[/yellow]"
        )


_FAST_RECORD = "subscription-fast"

#: A reengineer run models a whole repository: the strong record at high
#: effort, never the fast low-effort arm (COM-2656).
_REENGINEER_ROLE = "reengineer"
_REENGINEER_ROUTE = {"llm": {"model": "subscription-strong", "effort": "high"}}


def _record_ids_for_provider(provider: str) -> tuple[str, str]:
    """Return (fast_record_id, strong_record_id) for ``provider``."""
    from src.providers.subscriptions import is_subscription_provider

    if is_subscription_provider(provider):
        return "subscription-fast", "subscription-strong"
    return "default-fast", "default-strong"


def _record_ids_for_init(
    project_path: Path, provider: str, keeps_registry: bool
) -> tuple[str, str]:
    """Resolve (fast_id, strong_id), respecting a kept ``config/llm.models.yaml``."""
    fast_id, strong_id = _record_ids_for_provider(provider)
    if not keeps_registry:
        return fast_id, strong_id
    try:
        from src.providers.model_registry import load_registry

        registry = load_registry(
            project_path / "config" / "llm.models.yaml", use_cache=False
        )
        ids = [m.id for m in registry.models]
    except Exception:
        return fast_id, strong_id
    if not ids:
        return fast_id, strong_id
    if fast_id not in ids:
        fast_id = _FAST_RECORD if _FAST_RECORD in ids else ids[0]
    if strong_id not in ids:
        strong_id = "subscription-strong" if "subscription-strong" in ids else ids[-1]
    return fast_id, strong_id


def _init_local_llm_settings(
    provider: str,
    *,
    model: str,
    chat_model: str,
    endpoint_url: str,
    api_key: str,
    roles: list[str],
) -> dict[str, Any]:
    """Build ``llm`` (and optional ``local_endpoints``) keys for ``local.yaml``."""
    from src.providers.subscriptions import is_subscription_provider

    if provider == LOCAL_ENDPOINT:
        url = endpoint_url or _DEFAULT_LOCAL_ENDPOINT_URL
        entry: dict[str, str] = {"base_url": url, "model": model}
        if api_key:
            entry["api_key"] = api_key
        return {
            "llm": {"default_provider": {"provider": "litellm"}},
            "local_endpoints": {r: dict(entry) for r in roles},
        }

    if is_subscription_provider(provider):
        return {
            "llm": {
                "default_provider": {"provider": provider},
            }
        }

    # Non-subscription API / local provider: record a pool entry referencing
    # ${ENV_VAR} (never a literal secret, REQ-024) so create_provider and
    # ModelPool recognise the provider right after init.
    creds: dict[str, str] = {}
    if provider == "ollama":
        creds["base_url"] = "http://localhost:11434"
    else:
        env_var = PROVIDER_ENV_VARS.get(provider, f"{provider.upper()}_API_KEY")
        creds["api_key"] = f"${{{env_var}}}"
    return {
        "llm": {
            "default_provider": {"provider": provider},
            "models": [
                {
                    "account_id": f"{provider}-main",
                    "provider": provider,
                    "model": model,
                    "credentials": creds,
                }
            ],
        }
    }


def _build_llm_registry_scaffold(
    provider: str,
    model: str,
    chat_model: str,
    allowed: list[str],
) -> dict[str, Any]:
    """Build ``config/llm.models.yaml`` for the chosen provider and models."""
    if (
        provider == _INIT_PROVIDER
        and model == _INIT_REASONING_MODEL
        and chat_model == _INIT_CHAT_MODEL
    ):
        records = yaml.safe_load(
            (_BUILTIN_METHODOLOGIES.parent / "llm.models.example.yaml").read_text(
                encoding="utf-8"
            )
        )
        for record in records["models"]:
            record["allowed_roles"] = allowed.copy()
        return records

    reg_provider = "litellm" if provider == LOCAL_ENDPOINT else provider
    fast_id, strong_id = _record_ids_for_provider(provider)
    return {
        "version": 1,
        "providers": {reg_provider: {}},
        "default_provider": {"provider": reg_provider},
        "models": [
            {
                "id": fast_id,
                "provider": reg_provider,
                "model": chat_model,
                "price": {"input_per_m": 0.30, "output_per_m": 1.50},
                "efforts": {"low": 1.0, "medium": 1.5},
                "allowed_roles": allowed.copy(),
                "vision": True,
                "max_cost_usd": 0.50,
            },
            {
                "id": strong_id,
                "provider": reg_provider,
                "model": model,
                "price": {"input_per_m": 1.50, "output_per_m": 7.50},
                "efforts": {"medium": 1.0, "high": 2.0},
                "allowed_roles": allowed.copy(),
                "vision": True,
                "max_cost_usd": 2.00,
            },
        ],
    }


PIPELINE_ROLES = [
    "coding",
    "tester-judge",
    "delivery-coordinator",
    "analysis-coordinator",
    "analysis-validator",
    "analyst",
    "developer",
    "devops",
    "tester",
    "sre",
    "reengineer",
    "scenario_designer",
]


@implements(
    "COM-1384.scaffold_working_project",
    "COM-2253",
    "COM-2256.write_model_roles",
    "COM-1282",
    "COM-1323",
    note="init writes only the project scaffold here;",
)
def _scaffold_working_project(
    project_path: Path,
    *,
    seed_model: bool = True,
    provider: str = _INIT_PROVIDER,
    model: str = _INIT_REASONING_MODEL,
    chat_model: str = _INIT_CHAT_MODEL,
) -> None:
    """Project identity, journal store and model registry for a working project."""
    identity = project_path / "project.yaml"
    create_identity = _init_path_available(identity)
    if create_identity:
        from src.config.project_identity import FORBIDDEN_KEYS

        key = (
            re.sub(r"[^a-z0-9]+", "-", project_path.name.lower()).strip("-")
            or "project"
        )
        if key in FORBIDDEN_KEYS:
            key = f"project-{key}"
        identity.write_text(
            yaml.safe_dump(
                {"key": key, "name": project_path.name, "id": uuid.uuid4().hex},
                sort_keys=False,
            ),
            encoding="utf-8",
        )
    registry = project_path / "config" / "llm.models.yaml"
    if _init_path_available(registry):
        registry.parent.mkdir(exist_ok=True)
        # Every role local.yaml routes must be allowed (COM-1282, COM-877).
        from src.config.layered_settings import read_project_settings

        routed = read_project_settings(project_path).get("roles")
        allowed = PIPELINE_ROLES + [
            r for r in (routed or {}) if r not in PIPELINE_ROLES
        ]
        records = _build_llm_registry_scaffold(provider, model, chat_model, allowed)
        registry.write_text(yaml.safe_dump(records, sort_keys=False), encoding="utf-8")
    from src.journal.store import migrate_journal_store

    if create_identity and seed_model:
        migrate_journal_store(project_path)


@implements("COM-2057", "COM-2057.register_project")
def _register_initialized_project(project_path: Path) -> None:
    """Record the initialised project's path, ports and port slot without stealing home."""
    from src.config.project_identity import load_project_identity
    from src.config.project_registry import (
        allocate_project_ports,
        assign_port_slot,
        project_list,
        project_show,
        register_project,
        registry_home,
    )

    if not (project_path / "project.yaml").is_file():
        return
    identity = load_project_identity(project_path, store_id=False)
    home = registry_home()
    resolved = project_path.resolve()
    existing = project_show(home, identity.key)
    if existing is not None and existing.get("path") not in (None, str(resolved)):
        return
    first = not any(r.get("home") for r in project_list(home).values())
    register_project(home, identity.key, resolved, home=first)
    allocate_project_ports(home, identity.key)
    assign_port_slot(home, identity.key)


#: Deploy command of the scaffolded test host: prints the build facts the build
#: report check reads from stdout (``bundle_sha256=<hex>``, ``built_at=<iso8601>``).
_TEST_HOST_DEPLOY_COMMAND = (
    'python3 -c "import datetime, hashlib, pathlib; '
    "h = hashlib.sha256(); "
    "[h.update(p.read_bytes()) for p in sorted(pathlib.Path('.').rglob('*.py')) "
    "if not any(x in p.parts for x in ('.git', '.venv', 'node_modules'))]; "
    "print('bundle_sha256=' + h.hexdigest()); "
    "print('built_at=' + datetime.datetime.now(datetime.timezone.utc).isoformat())\""
)


@implements(
    "COM-2492",
    "COM-2492.scaffold_test_host",
    "REQ-483",
    note="built from the type name; readers find the; what the stand placement reads (REQ-488)",
)
def scaffold_test_host(project_path: Path) -> None:
    """Write the project's own test host, eligible, with a deploy command that passes the build report check."""
    import platform

    from src.config.host_lookup import shared_tree_host_id
    from src.storage.filesystem import shared_storage
    from src.storage.models import Element, ElementStatus

    storage = shared_storage(project_path)
    if shared_tree_host_id(project_path) is not None:
        return
    # The CLI start-up may have built this storage before init wrote methodology.yaml;
    # without the host schema `kind: test` would read back as a relationship.
    storage.reload_schema()
    host_type = "host"
    storage.write_element(
        Element(
            aspect="implementation",
            element_type=host_type,
            # host by its attributes, never by this id.
            id=f"{host_type.upper()}-local",
            title="Local test host",
            status=ElementStatus.CONFIRMED,
            attributes={
                "kind": "test",
                "shared_tree": True,
                "local_stand": True,
                "slots": 1,  # its single stand (REQ-482)
                "os": platform.system().lower(),
                "deploy_command": _TEST_HOST_DEPLOY_COMMAND,
            },
        ),
        dedupe_by_title=False,
        intent="create",
        actor="init",
    )


@implements(
    "DSC-005",
    "COM-2257.write_ignore_rules",
    "MOD-002.write_ignore_rules",
    "COM-1323",
    note="client files with absolute machine paths",
)
def _write_ignore_rules(project_path: Path) -> None:
    """Append missing runtime ignore rules, preserving existing bytes and order."""
    from src.config.project_runtime_paths import PROJECT_RUNTIME_PATHS

    ignore = project_path / ".gitignore"
    if ignore.is_symlink() or (ignore.exists() and not ignore.is_file()):
        _init_path_available(ignore)
        return
    existing = ignore.read_bytes() if ignore.exists() else b""
    lines = set(existing.splitlines())
    from src.cli.mcp_clients import CLIENTS

    machine = [f for c in CLIENTS.values() if (f := c.project_file(project_path))]
    missing = [
        rule.encode("utf-8")
        for rule in [*PROJECT_RUNTIME_PATHS, *machine]
        if rule.encode("utf-8") not in lines
    ]
    if not missing:
        return
    with ignore.open("ab") as stream:
        if existing and not existing.endswith((b"\n", b"\r")):
            stream.write(b"\n")
        stream.write(b"\n".join(missing) + b"\n")


@implements("COM-1384.scaffold_working_project", "COM-2253")
def _init_git_repo(project_path: Path) -> None:
    """Create and commit a repository only when outside any existing repository."""
    run = partial(
        subprocess.run, cwd=project_path, capture_output=True, text=True, timeout=30
    )
    if run(["git", "rev-parse", "--show-toplevel"]).returncode == 0:
        return
    try:
        run(["git", "init", "-q"], check=True)
        run(["git", "add", "-A"], check=True)
        run([
            "git", "-c", "user.name=spec-editor", "-c", "user.email=spec-editor@localhost",
            "commit", "-q", "-m", "Initial commit",
        ], check=True)  # fmt: skip
    except (OSError, subprocess.SubprocessError) as exc:
        raise click.ClickException(
            f"Could not initialize the Git repository: {exc}"
        ) from exc


@cli.command(name="propose-starting-kpis")
@click.option(
    "--path", "-p", default=".", type=click.Path(exists=True), help="Project directory."
)
@click.option("--dry-run", is_flag=True, help="Name the KPIs and write nothing")
@json_output_option
@implements("COM-1743", "COM-600")
def propose_starting_kpis_command(path: str, dry_run: bool) -> None:
    """Propose the starting KPIs to an existing project as draft elements the
    owner confirms. Idempotent: KPIs already present are not proposed again.


    """
    from src.config._data_path import data_path
    from src.config.methodology import MethodologyManager
    from src.mcp.kpi import propose_missing_starting_kpis, seed_starting_kpis

    method_path = MethodologyManager().find("software") or data_path(
        "methodologies/software.yaml"
    )
    method = load_methodology(method_path)
    method.kpi_templates = seed_starting_kpis(method)
    proposals = propose_missing_starting_kpis(
        Path(path).resolve(), method, dry_run=dry_run
    )
    if dry_run:
        console.print(f"Dry run: would propose {len(proposals)} starting KPI(s)")
        for element in proposals:
            console.print(f"  {element.id} {element.title}")
        return
    console.print(f"Proposed {len(proposals)} starting KPI(s)")


@implements("COM-080")
def _form_starting_team(
    project_path: Path, method: Methodology, domain_text: str
) -> None:
    """Have the Product Manager form the project's starting team of roles.

    COM-080's ``init`` half: the domain analysis over the selected
    methodology, the project's own description of its domain, the connected
    sources and the Modules aspect, and then one composed ``RoleSpec`` for
    every required skill no role of the Agents tree covers — through the role
    composer, without asking the owner, each justified in ``team/composed``.

    A failure here does not fail `init`: the project is written and usable
    either way, so the reason is reported and the team can be formed again by
    re-running `init`.


    """
    from src.agents.product_manager.team_formation import form_starting_team

    try:
        formation = form_starting_team(
            project_path,
            method,
            project_tags=(domain_text,) if domain_text.strip() else (),
        )
    except Exception as exc:
        console.print(f"  [yellow]⚠ Starting team not composed:[/yellow] {exc}")
        return

    if formation.composed:
        console.print(
            "  [green]✓[/green] Composed roles: " + ", ".join(formation.composed_names)
        )
    for item in formation.blocked:
        console.print(
            f"  [yellow]⚠ no role composed for '{item.skill}':[/yellow] {item.detail}"
        )


@implements("COM-2653", "REQ-010")
def _write_agents_config(agents_path: Path, agents_yaml: dict[str, Any]) -> None:
    """Write a v2 ``agents.yaml``; move an old-schema one to a dated backup.


    Existing v2 records are kept and missing defaults are added.
    An old-schema file is not parsed: it is moved aside and a fresh v2 file
    is written from init's own defaults.
    """
    if agents_path.is_file():
        text = agents_path.read_text(encoding="utf-8")
        if _has_v2_agents_header(text):
            _add_missing_agents(agents_path, yaml.safe_load(text), agents_yaml)
            return
        stamp = datetime.now().strftime("%Y%m%d")
        backup = agents_path.with_name(f"{agents_path.name}.{stamp}.bak")
        n = 1
        while backup.exists() or backup.is_symlink():
            n += 1
            backup = agents_path.with_name(f"{agents_path.name}.{stamp}-{n}.bak")
        agents_path.rename(backup)
        console.print(
            f"  Old-schema {agents_path.name} moved to backup {backup.name}; "
            f"wrote new v2 {agents_path.name}",
            markup=False,
            soft_wrap=True,
        )
    elif not _init_path_available(agents_path):
        return
    with agents_path.open("x", encoding="utf-8") as f:
        yaml.dump(
            agents_yaml,
            f,
            allow_unicode=True,
            default_flow_style=False,
            sort_keys=False,
        )


@implements("COM-2653")
def _add_missing_agents(
    agents_path: Path, existing: Any, defaults: dict[str, Any]
) -> None:
    """Add missing default agents and keep existing records."""
    if not (isinstance(existing, dict) and existing.get("version") == 2):
        _init_path_available(agents_path)
        return
    have = existing.get("agents")
    if have is None:
        have = existing["agents"] = {}
    if not isinstance(have, dict):
        _init_path_available(agents_path)
        return
    missing = [k for k in defaults.get("agents", {}) if k not in have]
    profiles = existing.get("llm_profiles")
    if profiles is None:
        profiles = existing["llm_profiles"] = {}
    missing_profiles = [
        k for k in defaults.get("llm_profiles", {}) if k not in (profiles or {})
    ]
    if not missing and not missing_profiles:
        return
    for key in missing:
        have[key] = defaults["agents"][key]
    for key in missing_profiles:
        profiles[key] = defaults["llm_profiles"][key]
    teams = existing.get("teams")
    if not isinstance(teams, list):
        teams = existing["teams"] = []
    for team in defaults.get("teams", []):
        mine = next(
            (t for t in teams if isinstance(t, dict) and t.get("key") == team["key"]),
            None,
        )
        if mine is None:
            teams.append(team)
        else:
            members = mine.setdefault("agents", [])
            members.extend(a for a in team["agents"] if a not in members)
    agents_path.write_text(
        yaml.dump(
            existing, allow_unicode=True, default_flow_style=False, sort_keys=False
        ),
        encoding="utf-8",
    )
    console.print(
        f"  Added missing agents to {agents_path.name}: {', '.join(missing) or 'none'}",
        markup=False,
        soft_wrap=True,
    )


@implements("COM-2785", "MOD-002.reconcile_role_routes")
def reconcile_role_routes(project_path: Path) -> list[str]:
    """Leave out of local.yaml every role the kept llm.models does not allow.


    Returns the names of the roles left out; init reports them.
    """
    from src.config.layered_settings import (
        read_project_settings,
        write_project_settings,
    )
    from src.providers.model_registry import load_registry

    registry_file = project_path / "config" / "llm.models.yaml"
    settings = read_project_settings(project_path)
    roles = settings.get("roles")
    if not registry_file.is_file() or not isinstance(roles, dict):
        return []
    registry = load_registry(registry_file, use_cache=False)
    left_out: list[str] = []
    for name, route in roles.items():
        llm = route.get("llm") if isinstance(route, dict) else None
        model_id = llm.get("model") if isinstance(llm, dict) else None
        if not isinstance(model_id, str):
            continue
        record = registry.get(model_id)
        if record is None or not record.allows(str(name)):
            left_out.append(str(name))
    if left_out:
        settings["roles"] = {k: v for k, v in roles.items() if k not in left_out}
        write_project_settings(project_path, settings)
        console.print(
            "  Left out of local.yaml (llm.models does not allow them): "
            + ", ".join(left_out),
            markup=False,
            soft_wrap=True,
        )
    return left_out


@implements("COM-2786", "MOD-002.sync_shipped_skills")
def sync_shipped_skills(project_path: Path) -> list[str]:
    """Take shipped skills from the installed version, keep project skill files.


    A shipped file whose project copy differs is replaced by the shipped text;
    the project's text stays beside it as ``<name>.project`` and is reported.
    Files the project added itself are left untouched. Returns the reported
    project-relative paths.
    """
    shipped = _BUILTIN_METHODOLOGIES.parent / "skills"
    if not shipped.is_dir():
        return []
    dest = project_path / "skills"
    if dest.is_symlink() or (dest.exists() and not dest.is_dir()):
        _init_path_available(dest)
        return []
    differing: list[str] = []
    for src_file in sorted(p for p in shipped.rglob("*") if p.is_file()):
        rel = src_file.relative_to(shipped)
        target = dest / rel
        if target.is_symlink():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            if target.read_bytes() == src_file.read_bytes():
                continue
            kept = target.with_name(target.name + ".project")
            if not kept.exists():
                shutil.copyfile(target, kept)
            differing.append(f"skills/{rel.as_posix()}")
        shutil.copyfile(src_file, target)
    if differing:
        console.print(
            "  Kept project skill files that differ from the shipped ones "
            "(as <name>.project): " + ", ".join(differing),
            markup=False,
            soft_wrap=True,
        )
    return differing


@implements("COM-2653")
def _fill_empty_roles(project_path: Path, roles: dict[str, Any]) -> None:
    """Fill an empty or old ``roles`` block of an existing local.yaml.


    Supply current roles while preserving existing role records and settings.
    """
    from src.config.layered_settings import (
        read_project_settings,
        write_project_settings,
    )

    settings = read_project_settings(project_path)
    existing = settings.get("roles")
    if not isinstance(existing, dict):
        existing = {}
    if all(name in existing for name in roles):
        return
    settings["roles"] = {**roles, **existing}
    write_project_settings(project_path, settings)
    console.print(
        "  Filled the empty roles block of local.yaml with init's roles",
        markup=False,
        soft_wrap=True,
    )


@implements("COM-2653", "REQ-010")
def _has_v2_agents_header(text: str) -> bool:
    """Inspect version tokens without parsing old agent records."""
    depth = 0
    key_pending = version_pending = False
    try:
        for token in yaml.scan(text):
            if isinstance(
                token,
                (
                    yaml.BlockMappingStartToken,
                    yaml.FlowMappingStartToken,
                    yaml.BlockSequenceStartToken,
                    yaml.FlowSequenceStartToken,
                ),
            ):
                depth += 1
            elif isinstance(
                token,
                (
                    yaml.BlockEndToken,
                    yaml.FlowMappingEndToken,
                    yaml.FlowSequenceEndToken,
                ),
            ):
                depth -= 1
            elif depth == 1:
                if isinstance(token, yaml.KeyToken):
                    key_pending, version_pending = True, False
                elif isinstance(token, yaml.ScalarToken):
                    if key_pending:
                        version_pending = token.value == "version"
                        key_pending = False
                    elif version_pending:
                        return token.value == "2" and token.style is None
    except yaml.YAMLError:
        return False
    return False


def _build_v2_agents_yaml(
    method: Methodology,
    provider: str,
    model: str,
    chat_model: str,
    agents_config: AgentsConfig,
) -> dict[str, Any]:
    """v2 ``agents.yaml`` dict from ``method.roles`` (contract 6.4d).

    One agent per role: key/``role``/``role_ref`` = the role's name,
    ``name`` = its title, ``skills``/``aspects`` copied verbatim.
    ``llm_profile`` is the role's own (if declared), else ``"reasoning"``
    for an ``analysis: true`` role (so
    ``AgentRegistry.resolve_llm``/the analytical supervisor pick up the
    same reasoning model as legacy ``agent_1``) or ``"chat"`` otherwise
    (same model as legacy ``agent_2``). Every role joins one ``"project"``
    team, in ``method.roles`` declaration order.
    """
    agents: dict[str, Any] = {}
    for role in method.roles:
        llm_profile = role.llm_profile or ("reasoning" if role.analysis else "chat")
        agents[role.name] = {
            "name": role.title,
            "role": role.name,
            "role_ref": role.name,
            "skills": list(role.skills),
            "aspects": list(role.aspects),
            "llm_profile": llm_profile,
        }
    teams = (
        [
            {
                "key": "project",
                "name": "Project Team",
                "agents": [role.name for role in method.roles],
            }
        ]
        if method.roles
        else []
    )
    return {
        "version": 2,
        "llm_profiles": {
            "reasoning": {
                "chain": [{"provider": provider, "model": model}],
                "suspension": {"first_output_s": INIT_FIRST_OUTPUT_S},
            },
            "chat": {
                "chain": [{"provider": provider, "model": chat_model}],
                "suspension": {"first_output_s": INIT_FIRST_OUTPUT_S},
            },
        },
        "agents": agents,
        "teams": teams,
        "max_rounds": agents_config.max_rounds,
        "max_time_minutes": agents_config.max_time_minutes,
    }


# Time to first output allowed to a profile route: fits a whole-project
# reengineer start with a prompt of about 900k tokens.
INIT_FIRST_OUTPUT_S = 600


# @implements PM-298b0f5c
def _create_default_agents_config(
    provider: str, model: str, chat_model: str
) -> AgentsConfig:
    return AgentsConfig(
        agent_1=AgentConfig(provider=provider, model=model, temperature=0.7),
        agent_2=AgentConfig(provider=provider, model=chat_model, temperature=0.7),
        orchestrator=AgentConfig(provider=provider, model=model, temperature=0.3),
        max_rounds=20,
        max_time_minutes=30,
    )


def _validate_project_config(project_path: Path, config: dict[str, Any]) -> None:
    """Validate project configuration for common misconfigurations.

    Checks:
        - auth.backend=casbin but no policy configured
        - templates.backend=copier but no source URL
        - enforcement.backend requires extra dependencies
    """
    warnings: list[str] = []

    # Auth validation
    auth_cfg = config.get("auth", {})
    if auth_cfg.get("backend") == "casbin":
        casbin_cfg = auth_cfg.get("casbin", {})
        if not casbin_cfg.get("policy") and not casbin_cfg.get("policy_file"):
            warnings.append(
                "auth.backend is 'casbin' but no policy or policy_file configured. "
                "All access will be denied until a policy is added."
            )

    # Templates validation
    tmpl_cfg = config.get("templates", {})
    if tmpl_cfg.get("backend") == "copier":
        if not tmpl_cfg.get("source"):
            warnings.append(
                "templates.backend is 'copier' but no 'source' URL configured. "
                "Set source to a git URL or local path."
            )

    # Enforcement validation
    enf_cfg = config.get("enforcement", {})
    enf_backend = enf_cfg.get("backend", "pytest")
    if enf_backend == "pytest_arch":
        try:
            import pytest_arch  # noqa: F401
        except ImportError:
            warnings.append(
                "enforcement.backend is 'pytest_arch' but pytest-arch is not installed. "
                "Install with: pip install pytest-arch"
            )
    elif enf_backend == "import_linter":
        try:
            import importlinter  # noqa: F401
        except ImportError:
            warnings.append(
                "enforcement.backend is 'import_linter' but import-linter is not installed. "
                "Install with: pip install import-linter"
            )

    # Events validation
    events_cfg = config.get("events", {})
    if events_cfg.get("backend") == "nats":
        try:
            import nats  # noqa: F401
        except ImportError:
            warnings.append(
                "events.backend is 'nats' but nats-py is not installed. "
                "Install with: pip install nats-py"
            )

    # Secrets validation
    secrets_cfg = config.get("secrets", {})
    if secrets_cfg.get("backend") == "aws_secrets":
        try:
            import boto3  # noqa: F401
        except ImportError:
            warnings.append(
                "secrets.backend is 'aws_secrets' but boto3 is not installed. "
                "Install with: pip install boto3"
            )
    elif secrets_cfg.get("backend") == "vault":
        try:
            import hvac  # noqa: F401
        except ImportError:
            warnings.append(
                "secrets.backend is 'vault' but hvac is not installed. "
                "Install with: pip install hvac"
            )

    if warnings:
        console.print("\n[yellow]⚠ Configuration warnings:[/yellow]")
        for w in warnings:
            console.print(f"  [yellow]• {w}[/yellow]")
