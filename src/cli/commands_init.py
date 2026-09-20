"""CLI subcommand."""

import asyncio
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import click
import yaml
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from src.agents.constants import (
    AGENT_1,
    AGENT_2,
    ALL_PROVIDERS,
    CONFIG_KEY_AGENTS,
    CONFIG_KEY_MAX_ROUNDS,
    CONFIG_KEY_MAX_TIME_MINUTES,
    DEFAULT_CHAT_MODEL,
    DEFAULT_METHODOLOGY,
    DEFAULT_PROVIDER,
    DEFAULT_REASONING_MODEL,
    DEFAULT_REDIS_URL,
    ORCHESTRATOR,
    PROVIDER_ENV_VARS,
)
from src.cli.commands import (
    _BUILTIN_METHODOLOGIES,
    _EXAMPLE_TEMPLATE,
    _README_TEMPLATE,
    cli,
    console,
)
from src.config.methodology import Methodology, MethodologyManager, load_methodology
from src.config.methodology_catalog import describe_catalog, select_methodology
from src.config.methodology_gen import (
    GeneratedMethodology,
    MethodologyGenerationError,
    MethodologyGenerator,
)
from src.config.settings import AgentConfig, AgentsConfig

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


def _check_docker() -> bool:
    """Check if Docker is installed and running."""
    try:
        result = subprocess.run(
            ["docker", "info"], capture_output=True, text=True, timeout=5
        )
        return result.returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False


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
            config = yaml.safe_load(agents_yaml.read_text())
            agents = config.get(CONFIG_KEY_AGENTS, {})
            defaults["agent_1_provider"] = agents.get(AGENT_1, {}).get("provider", DEFAULT_PROVIDER)
            defaults["agent_1_model"] = agents.get(AGENT_1, {}).get("model", DEFAULT_REASONING_MODEL)
            defaults["agent_2_model"] = agents.get(AGENT_2, {}).get("model", DEFAULT_CHAT_MODEL)
        except Exception:
            pass

    local_yaml = project_path / "local.yaml"
    if local_yaml.exists():
        try:
            config = yaml.safe_load(local_yaml.read_text())
            defaults["report_errors"] = config.get("report_errors", True)
            defaults["use_web_ui"] = config.get("use_web_ui", False)
        except Exception:
            pass

    return defaults


def _check_methodology_name_or_exit(methodology: str) -> None:
    """Exit with an error if `methodology` isn't a valid catalog choice.

    Names starting with "_" (e.g. "_kernel") are internal building blocks
    (see ``data/methodologies/_kernel.yaml``, contract 6.5a), not
    selectable methodologies — never a valid init choice.
    """
    method_path = _BUILTIN_METHODOLOGIES / f"{methodology}.yaml"
    if methodology.startswith("_") or not method_path.exists():
        available = [
            p.stem for p in _BUILTIN_METHODOLOGIES.glob("*.yaml")
            if not p.stem.startswith("_")
        ]
        console.print(
            f"[red]Methodology '{methodology}' not found.[/red] "
            f"Available: {', '.join(available)}"
        )
        raise SystemExit(1)


def _provider_for_generation(provider: str, model: str, api_key: str):
    """Build the LLM provider for methodology generation during `init`
    (contract 6.5c), before ``agents.yaml``/``.env`` exist, from the
    provider/model/api_key answers already collected by the "LLM
    Configuration" questions — via the existing
    ``src.config.settings.create_provider`` factory (no agent registry
    exists yet at this point in `init`).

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
        return create_provider(config)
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

    llm_provider = _provider_for_generation(provider, model, api_key)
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
        console.print(Panel(result.yaml_text, title="Proposed methodology.yaml", expand=False))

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
) -> tuple[str, "GeneratedMethodology | None"]:
    """Resolve the methodology to use when ``--methodology`` was NOT given
    explicitly (contract 6.5b/6.5c — catalog selection, or generation on
    request). Returns ``(name, generated)``: `generated` is set only when
    a proposal was generated AND confirmed, in which case `name` is
    `generated.methodology.name` (informational only — the caller writes
    `generated.yaml_text` directly, never a catalog file, when `generated`
    is not None).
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
                provider=provider, model=model, api_key=api_key,
                domain_text=domain, interactive=False, auto_yes=True,
            )
            if generated is None:
                raise SystemExit(1)  # _run_generation already exited on failure
            return generated.methodology.name, generated

        if domain:
            matches = select_methodology(catalog, domain)
            top = matches[0] if matches else None
            name = top.name if top and top.score > 0 else DEFAULT_METHODOLOGY
            return name, None

        return DEFAULT_METHODOLOGY, None

    # ── Interactive ──
    console.print("\n[bold]Methodology[/bold]")
    if generate_methodology:
        domain_text = (
            domain if domain is not None
            else click.prompt("  Describe the domain", default="")
        )
        generated = _run_generation(
            provider=provider, model=model, api_key=api_key,
            domain_text=domain_text, interactive=True, auto_yes=auto_yes,
        )
        if generated is not None:
            return generated.methodology.name, generated
        console.print("  [yellow]Generation declined — using the default methodology.[/yellow]")
        return DEFAULT_METHODOLOGY, None

    domain_text = (
        domain if domain is not None
        else click.prompt(
            "  Describe the domain (leave blank for the default methodology)",
            default="",
        )
    )
    matches = select_methodology(catalog, domain_text)
    top = matches[0] if matches else None

    if not domain_text.strip():
        return (top.name if top else DEFAULT_METHODOLOGY), None

    if top is not None and top.score > 0:
        console.print(f"  Best match: [cyan]{top.name}[/cyan] (score {top.score:.2f})")
        for reason in top.reasons:
            console.print(f"    - {reason}")
        if click.confirm(f"  Use methodology '{top.name}'?", default=True):
            return top.name, None
    else:
        console.print("  [yellow]No good catalog match for that domain.[/yellow]")

    if click.confirm("  Generate a methodology for this domain instead?", default=False):
        generated = _run_generation(
            provider=provider, model=model, api_key=api_key,
            domain_text=domain_text, interactive=True, auto_yes=auto_yes,
        )
        if generated is not None:
            return generated.methodology.name, generated

    console.print("  [yellow]Using the default methodology.[/yellow]")
    return DEFAULT_METHODOLOGY, None


@cli.command()
@click.argument("path", type=click.Path(), default=".")
@click.option(
    "--methodology", "-m", default=None,
    help="Methodology name (skips domain selection/generation entirely — contract 6.5b/6.5c)",
)
@click.option(
    "--domain", default=None,
    help="Domain description for methodology selection (6.5b) or generation (6.5c, needs --generate-methodology)",
)
@click.option(
    "--generate-methodology", is_flag=True,
    help="Generate a new methodology for --domain instead of picking from the catalog (6.5c)",
)
@click.option(
    "--yes", is_flag=True,
    help="Auto-confirm the methodology selection/generation prompts (required with --non-interactive --generate-methodology)",
)
@click.option("--non-interactive", is_flag=True, help="Skip interactive prompts, use defaults")
@click.option("--with-example", is_flag=True, help="Include a sample requirements document to try spec-editor run")
def init(
    path: str,
    methodology: str | None,
    domain: str | None,
    generate_methodology: bool = False,
    yes: bool = False,
    non_interactive: bool = False,
    with_example: bool = False,
) -> None:
    """Initialize a new specification project at PATH.

    Interactive mode asks about LLM provider, API key, error reporting,
    web UI, and — unless ``--methodology`` was given — the project's domain,
    then either picks the best-matching catalog methodology or (on request)
    generates one for that domain (contract 6.5b/6.5c). On re-init, existing
    values are shown as defaults.

    \b
    Interactive:  spec-editor init
    Non-interactive: spec-editor init --non-interactive
    Pick by domain:   spec-editor init --non-interactive --domain "mobile banking"
    Generate:         spec-editor init --non-interactive --domain "..." --generate-methodology --yes
    """
    project_path = Path(path).resolve()
    is_reinit = _check_project_initialized(project_path)

    if is_reinit:
        console.print(f"\n[bold cyan]Re-initializing existing project:[/bold cyan] {project_path}")
    else:
        console.print(f"\n[bold green]Creating new project:[/bold green] {project_path}")

    methodology_explicit = methodology is not None

    if methodology_explicit:
        _check_methodology_name_or_exit(methodology)

    # ── Interactive questions ──
    existing = _read_existing_config(project_path) if is_reinit else {}

    if non_interactive:
        provider = existing.get("agent_1_provider", DEFAULT_PROVIDER)
        model = existing.get("agent_1_model", DEFAULT_REASONING_MODEL)
        chat_model = existing.get("agent_2_model", DEFAULT_CHAT_MODEL)
        api_key = ""
        report_errors = existing.get("report_errors", True)
        use_web_ui = existing.get("use_web_ui", False)
    else:
        console.print("\n[bold]LLM Configuration[/bold]")
        provider = click.prompt(
            "  Provider",
            type=click.Choice(list(ALL_PROVIDERS)),
            default=existing.get("agent_1_provider", DEFAULT_PROVIDER),
        )
        # claude-code (Claude Code CLI, subscription login — see
        # src.providers.claude_code_provider) has its own model aliases
        # ("opus"/"sonnet"/"fable"/"haiku", per `claude --help`) instead of
        # the deepseek/... ids DEFAULT_REASONING_MODEL/DEFAULT_CHAT_MODEL
        # name — default to opus for reasoning (more capable) and sonnet
        # for chat (cheaper/faster), the same split the other providers'
        # defaults follow.
        if provider == "claude-code":
            reasoning_default = existing.get("agent_1_model", "opus") \
                if existing.get("agent_1_provider") == "claude-code" else "opus"
            chat_default = existing.get("agent_2_model", "sonnet") \
                if existing.get("agent_1_provider") == "claude-code" else "sonnet"
        else:
            reasoning_default = existing.get("agent_1_model", DEFAULT_REASONING_MODEL)
            chat_default = existing.get("agent_2_model", DEFAULT_CHAT_MODEL)
        model = click.prompt("  Reasoning model", default=reasoning_default)
        chat_model = click.prompt(
            "  Chat model (for simpler tasks)", default=chat_default
        )
        if provider == "claude-code":
            console.print(
                "  [dim]Uses your Claude Code login (run `claude login` if "
                "you haven't) — no API key needed.[/dim]"
            )
            api_key = ""
        else:
            api_key = click.prompt(
                "  API key",
                default="",
                hide_input=True,
                show_default=False,
            ) or ""

        console.print("\n[bold]Error Reporting[/bold]")
        report_errors = click.confirm(
            "  Report stack traces on errors?",
            default=existing.get("report_errors", True),
        )

        console.print("\n[bold]Web Interface[/bold]")
        docker_available = _check_docker()
        if not docker_available:
            console.print("  [yellow]Docker not detected — web UI unavailable[/yellow]")
            use_web_ui = False
        else:
            use_web_ui = click.confirm(
                "  Start web UI locally (requires Docker)?",
                default=existing.get("use_web_ui", False),
            )

    # ── Methodology selection (6.5b) / generation (6.5c) ──
    # Owner decision 9 (Product/v1-design-and-plan.md line 768): the whole
    # methodology is chosen or generated only here, at init, with human
    # confirmation — never at runtime (per-task deltas are contract 6.5d,
    # via the Formulator instead).
    generated: GeneratedMethodology | None = None
    method_path = _BUILTIN_METHODOLOGIES / f"{methodology}.yaml" if methodology_explicit else None

    if not methodology_explicit:
        methodology, generated = _resolve_methodology(
            domain=domain,
            generate_methodology=generate_methodology,
            auto_yes=yes,
            non_interactive=non_interactive,
            provider=provider,
            model=model,
            api_key=api_key,
        )
        if generated is None:
            method_path = _BUILTIN_METHODOLOGIES / f"{methodology}.yaml"
            _check_methodology_name_or_exit(methodology)

    # ── Create directory structure ──
    project_path.mkdir(parents=True, exist_ok=True)
    aspects_dir = project_path / "aspects"
    aspects_dir.mkdir(exist_ok=True)
    for d in ["source", "sources_raw", "logs", "tests"]:
        (project_path / d).mkdir(exist_ok=True)

    # ── Write methodology.yaml (generated, or copied from the catalog) ──
    if generated is not None:
        method = generated.methodology
        (project_path / "methodology.yaml").write_text(generated.yaml_text, encoding="utf-8")
    else:
        try:
            method = load_methodology(method_path)
        except Exception as exc:
            console.print(f"[red]Error loading methodology:[/red] {exc}")
            raise SystemExit(1)
        shutil.copy(method_path, project_path / "methodology.yaml")

    # ── Seed example source document ──
    if with_example:
        example = (project_path / "source" / "readme.md")
        example.write_text(_EXAMPLE_TEMPLATE, encoding="utf-8")
        console.print("  [green]✓[/green] Example requirements document added to source/")

    skills_path = _BUILTIN_METHODOLOGIES.parent / "skills.yaml"
    if skills_path.exists():
        shutil.copy(skills_path, project_path / "skills.yaml")

    skills_dir = _BUILTIN_METHODOLOGIES.parent.parent / "skills"
    if skills_dir.is_dir():
        dest = project_path / "skills"
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(skills_dir, dest)

    # ── Write agents.yaml ──
    agents_config = _create_default_agents_config()
    agents_config.agent_1.provider = provider
    agents_config.agent_1.model = model
    agents_config.agent_2.model = chat_model

    if method.roles:
        # Contract 6.4d: the methodology declares roles -> a v2 agents.yaml
        # with one agent per role, instead of the legacy agent_1/agent_2/
        # orchestrator slots.
        agents_yaml = _build_v2_agents_yaml(method, provider, model, chat_model, agents_config)
    else:
        agents_yaml = {
            CONFIG_KEY_AGENTS: {
                AGENT_1: agents_config.agent_1.model_dump(),
                AGENT_2: agents_config.agent_2.model_dump(),
                ORCHESTRATOR: agents_config.orchestrator.model_dump(),
            },
            CONFIG_KEY_MAX_ROUNDS: agents_config.max_rounds,
            CONFIG_KEY_MAX_TIME_MINUTES: agents_config.max_time_minutes,
        }
    with open(project_path / "agents.yaml", "w", encoding="utf-8") as f:
        yaml.dump(agents_yaml, f, allow_unicode=True, default_flow_style=False, sort_keys=False)

    # ── Write .env with API key ──
    if api_key:
        env_var = PROVIDER_ENV_VARS.get(provider, "LLM_API_KEY")
        env_path = project_path / ".env"
        existing_env = env_path.read_text() if env_path.exists() else ""
        if env_var not in existing_env:
            with open(env_path, "a") as f:
                f.write(f"{env_var}={api_key}\n")

    # ── Write local.yaml ──
    local_yaml_path = project_path / "local.yaml"
    existing_local: dict[str, Any] = {}
    if local_yaml_path.exists():
        try:
            existing_local = yaml.safe_load(local_yaml_path.read_text()) or {}
        except Exception:
            pass
    existing_local["project_path"] = str(project_path)
    existing_local.setdefault("queue_url", DEFAULT_REDIS_URL)
    existing_local["report_errors"] = report_errors
    existing_local["use_web_ui"] = use_web_ui
    with open(local_yaml_path, "w", encoding="utf-8") as f:
        yaml.dump(existing_local, f, allow_unicode=True, default_flow_style=False)

    # ── Plugin-owned project scaffolding ──
    # Core asks every installed plugin via the generic
    # SpecEditorPlugin.on_init_project hook instead of importing any
    # plugin module directly (core must never import a plugin). No
    # plugin installed -> no-op.
    try:
        from src.hooks import get_plugins

        for _plugin in get_plugins():
            try:
                _plugin.on_init_project(str(project_path))
            except Exception:
                pass
    except Exception:
        pass

    # ── Config validation ──
    _validate_project_config(project_path, existing_local)

    # ── Post-init summary ──
    console.print(f"\n[bold green]Project initialized:[/bold green] {project_path}")
    console.print(f"  Methodology: {method.name} v{method.version}")
    console.print(f"  Reasoning:   {provider} / {model}")
    console.print(f"  Chat:        {provider} / {chat_model}")
    console.print(f"  Error reports: {'Yes' if report_errors else 'No'}")

    # Available paths
    table = Table(title="Available paths")
    table.add_column("Option", style="cyan")
    table.add_column("Command", style="white")
    table.add_column("Description", style="dim")

    table.add_row("A) CLI", f"cd {path} && spec-editor run", "Run the full cycle pipeline")
    table.add_row("B) VSCode", "spec-editor install-vscode", "GUI with diagrams, tree, validation")
    table.add_row("C) Web UI", "http://localhost:3000", "Browser-based interface") if use_web_ui else None
    table.add_row("Analyze", f"spec-editor analyze -t \"...\"", "Quick requirement analysis")
    table.add_row("Status", f"spec-editor status", "View project state")
    console.print(table)

    # Auto-install VSCode extension if code CLI is available
    if _check_code_available():
        console.print("\n[bold]VSCode detected![/bold] Installing extension...")
        try:
            result = subprocess.run(
                ["spec-editor", "install-vscode"],
                capture_output=True, text=True, timeout=30,
            )
            if result.returncode == 0:
                console.print("[green]VSCode extension installed. Reload window to activate.[/green]")
        except Exception:
            pass  # silent — user can run manually

    if not is_reinit:
        console.print("\n[bold]Quick start:[/bold]")
        console.print(f"  cd {path} && spec-editor run")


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
    return {
        "version": 2,
        "llm_profiles": {
            "reasoning": {"chain": [{"provider": provider, "model": model}]},
            "chat": {"chain": [{"provider": provider, "model": chat_model}]},
        },
        "agents": agents,
        "teams": [
            {
                "key": "project",
                "name": "Project Team",
                "agents": [role.name for role in method.roles],
            }
        ],
        "max_rounds": agents_config.max_rounds,
        "max_time_minutes": agents_config.max_time_minutes,
    }


def _create_default_agents_config() -> AgentsConfig:
    from src.agents.constants import DEFAULT_CHAT_MODEL, DEFAULT_REASONING_MODEL
    return AgentsConfig(
        agent_1=AgentConfig(
            provider="deepseek", model=DEFAULT_REASONING_MODEL, temperature=0.7
        ),
        agent_2=AgentConfig(
            provider="deepseek", model=DEFAULT_CHAT_MODEL, temperature=0.7
        ),
        orchestrator=AgentConfig(
            provider="deepseek", model=DEFAULT_REASONING_MODEL, temperature=0.3
        ),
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
