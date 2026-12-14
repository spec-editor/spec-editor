"""Application settings via Pydantic BaseSettings."""

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from src.config.layered_settings import (  # noqa: F401
    load_settings,
    load_user_settings,
)
from src.tracing import implements, implements_module

implements_module("COM-1279")


# ------------------------------------------------------------------
# Agent configuration
# ------------------------------------------------------------------


class AgentConfig(BaseModel):
    """Configuration for a single agent."""

    provider: str = Field(default="openai")
    model: str = Field(default="gpt-4o")
    temperature: float = Field(default=0.7, ge=0.0, le=2.0)
    max_tokens: int = Field(default=4096)
    role: str = Field(
        default="", description="Agent role: coding, tester, devops, etc."
    )
    skills: list[str] = Field(
        default_factory=list,
        description="Skill names loaded from skills/*.yaml",
    )


class AgentsConfig(BaseModel):
    """Configuration for all agents and dialogue parameters."""

    agent_1: AgentConfig = Field(default_factory=AgentConfig)
    agent_2: AgentConfig = Field(default_factory=AgentConfig)
    orchestrator: AgentConfig = Field(default_factory=AgentConfig)
    max_rounds: int = Field(default=20)
    max_time_minutes: int = Field(default=480)
    max_agents: int = Field(default=8)

    @classmethod
    def from_yaml(cls, path: Path) -> "AgentsConfig":
        """Load agent configuration from a YAML file, with env overrides."""
        import os

        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f)

        from src.config.unknown_fields import skip_unknown_fields

        agents_data, _ = skip_unknown_fields(
            AgentsConfig, data.get("agents", data), file=path
        )

        def _agent_from_data(key: str, prefix: str) -> AgentConfig:
            raw = agents_data.get(key, {})
            return AgentConfig(
                provider=os.environ.get(
                    f"{prefix}__PROVIDER", raw.get("provider", "openai")
                ),
                model=os.environ.get(f"{prefix}__MODEL", raw.get("model", "gpt-4o")),
                temperature=float(
                    os.environ.get(
                        f"{prefix}__TEMPERATURE",
                        raw.get("temperature", 0.7),
                    )
                ),
                max_tokens=int(
                    os.environ.get(
                        f"{prefix}__MAX_TOKENS",
                        raw.get("max_tokens", 4096),
                    )
                ),
            )

        return cls(
            agent_1=_agent_from_data("agent_1", "SPEC_EDITOR__AGENT_1"),
            agent_2=_agent_from_data("agent_2", "SPEC_EDITOR__AGENT_2"),
            orchestrator=_agent_from_data("orchestrator", "SPEC_EDITOR__ORCHESTRATOR"),
            max_rounds=data.get("max_rounds", 20),
            max_time_minutes=data.get("max_time_minutes", 480),
        )


# ------------------------------------------------------------------
# License configuration
# ------------------------------------------------------------------


class LicenseSettings(BaseModel):
    """License configuration for spec-editor monetization.

    Supports three backends:
    - ``noop`` (default): Always valid FREE tier — OSS version
    - ``gumroad``: Validates against GumRoad's /v2/licenses/verify API
    - ``file``: Offline validation via signed .license file

    Configured via ``local.yaml`` → ``license:`` section or
    environment variables with ``SPEC_EDITOR__LICENSE__`` prefix.
    """

    backend: str = Field(
        default="noop",
        description="License backend: noop | gumroad | file",
    )
    key: str = Field(
        default="",
        description="License key (GumRoad format: XXXX-XXXX-XXXX-XXXX)",
    )
    product_id: str = Field(
        default="",
        description="GumRoad product permalink ID for /v2/licenses/verify",
    )
    cache_path: str = Field(
        default="~/.spec-editor/license.cache",
        description="Path to local license validation cache file",
    )
    cache_ttl_days: int = Field(
        default=7,
        description="Number of days to cache a successful validation",
    )
    offline_validation: bool = Field(
        default=False,
        description="If true, never hit the network — use cache or fail",
    )
    file_path: str = Field(
        default="",
        description="Path to .license file (for 'file' backend)",
    )
    public_key: str = Field(
        default="",
        description="Ed25519 public key for verifying signed .license files",
    )


@implements("COM-124")
class OpenAIApiSettings(BaseModel):
    """

    Config for the optional OpenAI-compatible ``/v1/chat/completions``
    and ``/v1/models`` endpoints.

    Off by default: when ``enabled`` is ``False`` those endpoints answer
    404. ``agents`` is the registry of agent ids exposed as OpenAI
    "models"; ``spec-editor`` must always be present.

    Configured via ``local.yaml`` → ``openai_api:`` section or environment
    variables with the ``SPEC_EDITOR__OPENAI_API__`` prefix.
    """

    enabled: bool = Field(
        default=False,
        description="Serve the OpenAI-compatible chat completions endpoint",
    )
    agents: list[str] = Field(
        default_factory=lambda: ["spec-editor"],
        description="Agent ids exposed as OpenAI 'models'",
    )


# ------------------------------------------------------------------
# Global settings
# ------------------------------------------------------------------


@implements("COM-859")
class Settings(BaseSettings):
    """Global settings for Spec Editor.

    Loaded from environment variables (prefix SPEC_EDITOR__)
    and .env file.
    """

    model_config = SettingsConfigDict(
        env_prefix="SPEC_EDITOR__",
        env_nested_delimiter="__",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Logging
    log_level: str = Field(default="INFO")
    log_file: Path | None = Field(default=None)
    log_json: bool = Field(default=False)
    # logging.retention (COM-1006): rotate a log file at this size, keep N rotated files
    log_retention_max_file_mb: int = Field(default=50, ge=1)
    log_retention_backups: int = Field(default=3, ge=0)
    # logging.max_field_bytes (REQ-007): per-field cap of an LLM run-log record
    log_max_field_bytes: int = Field(default=256 * 1024, ge=0)

    # Project paths
    project_path: Path | None = Field(default=None)
    methodology_path: Path | None = Field(default=None)
    agents_config_path: Path | None = Field(default=None)

    # Agent limits
    max_llm_calls: int = Field(default=30, description="Max LLM calls per run()")
    token_budget: int = Field(
        default=50000, description="Token budget before auto-compaction"
    )
    max_agents: int = Field(default=8, description="Max concurrent agents")

    # How long a coder run's MCP access check retries a server that does not
    # answer during a restart (COM-2829); at least the 20 s outage it must ride out.
    mcp_retry_bound_s: float = Field(default=60.0, ge=20)

    # Graph index buffer pool (COM-2446): MB overriding the size computed from the
    # model and host memory; unset keeps the computed value.
    graph_buffer_pool_mb: int | None = Field(default=None, ge=1)

    # Error points (COM-2611): records written per signature and code fingerprint
    error_record_budget: int = Field(default=3, ge=1)

    # SRS template
    srs_template: Path = Field(
        default=Path("srs_template.yaml"), description="Path to SRS template"
    )

    # Source element protection
    restrict_source_deletion: bool = Field(
        default=True,
        description="Prevent deletion of SRC-* source elements",
    )

    # Dialogue timeouts
    max_time_minutes: int = Field(
        default=480, description="Max dialogue duration (min)"
    )

    # LLM timeouts
    llm_request_timeout: int = Field(
        default=90, description="Single request timeout (sec)"
    )
    llm_total_timeout: int = Field(
        default=90, description="Total timeout with retry (sec)"
    )

    # Blind voting
    adaptive_voting_strategy: bool = Field(
        default=False,
        description="Auto-select voting strategy by task context",
    )

    # Language
    prompt_language: str = Field(
        default="en",
        description="Language for agent prompts (en, ru, es, fr, de)",
    )

    # Language of model content (titles, descriptions, criteria, notes) --
    content_language: str = Field(
        default="en",
        description="Language code the model's content is written in (MOD-005)",
    )

    # License
    license: LicenseSettings = Field(
        default_factory=LicenseSettings,
        description="License configuration for paid/Cloud tiers",
    )

    # OpenAI-compatible API (COM-124)
    openai_api: OpenAIApiSettings = Field(
        default_factory=OpenAIApiSettings,
        description="Optional OpenAI-compatible chat completions endpoint",
    )

    # COM-677: how many added source files a coder task may carry unnamed
    max_unnamed_added_files: int = Field(
        default=5,
        ge=0,
        description="Unnamed added source files a task may carry before it is refused",
    )


# ------------------------------------------------------------------
# Provider factory
# ------------------------------------------------------------------


#: ``src.providers.fake_provider.FakeEchoProvider`` — e2e/demo only (see
#: that module's docstring). Deliberately not added to
#: ``src.agents.constants.ALL_PROVIDERS`` (the ``spec-editor init`` wizard's
#: provider choice) — it's reached only by hand-writing ``local.yaml``.
_FAKE_PROVIDER_NAMES = frozenset({"fake"})


class ProviderNotConfiguredError(RuntimeError):
    """A provider the project's ``local.yaml`` does not configure was asked for."""


def _resolve_local_litellm_credentials(
    project_path: Path,
    provider: str,
    model: str,
    account_id: str = "",
) -> tuple[str | None, str | None, int | None]:
    """Resolve ``(api_key, api_base, request_timeout)`` from ``local.yaml`` ``llm.models``."""
    import os
    import re

    from src.config.layered_settings import read_project_settings
    from src.secrets import create_secret_provider

    data = read_project_settings(project_path)
    llm = data.get("llm") if isinstance(data, dict) else None
    models = llm.get("models") if isinstance(llm, dict) else None
    if not isinstance(models, list):
        return None, None, None

    records = [
        r
        for r in models
        if isinstance(r, dict) and str(r.get("provider") or "") == provider
    ]
    if not records:
        return None, None, None

    chosen: dict | None = None
    if account_id:
        chosen = next(
            (r for r in records if str(r.get("account_id") or "") == account_id),
            None,
        )
    if chosen is None and model:
        chosen = next(
            (r for r in records if str(r.get("model") or "") == model),
            None,
        )
    if chosen is None:
        chosen = records[0]

    raw_creds = chosen.get("credentials")
    creds: dict[str, Any] = raw_creds if isinstance(raw_creds, dict) else {}
    raw_key = str(creds.get("api_key") or "").strip()
    api_key: str | None = None
    if raw_key:
        env_match = re.fullmatch(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", raw_key)
        if env_match:
            var_name = env_match.group(1)
            api_key = (
                os.environ.get(var_name)
                or create_secret_provider(project_path).get_secret(var_name)
                or None
            )
        else:
            api_key = raw_key

    base_url = str(creds.get("base_url") or "").strip().rstrip("/") or None
    raw_timeout = chosen.get("request_timeout") or creds.get("request_timeout")
    request_timeout: int | None = None
    if raw_timeout is not None:
        try:
            request_timeout = int(raw_timeout)
        except (TypeError, ValueError):
            request_timeout = None
    elif base_url:
        request_timeout = 300
    return api_key, base_url, request_timeout


@implements("COM-2730", note="every CLI provider consumer shares the pool preflight.")
def create_provider(
    config: AgentConfig,
    settings: "Settings | None" = None,
    *,
    project_path: str | Path | None = None,
    account_id: str = "",
):
    """Create an LLM provider from agent configuration.

    ``project_path`` is the project this provider works in; it defaults to
    the process's working directory. It is handed to
    :class:`~src.providers.claude_code_provider.ClaudeCodeProvider`, which
    cannot resolve MCP access for an agent role without it (COM-162) —
    every caller that knows its project must pass it rather than rely on
    the cwd fallback.

    ``config.provider == "fake"`` dispatches to
    :class:`~src.providers.fake_provider.FakeEchoProvider` — no network, no
    subprocess, no Secrets Provider lookup; e2e/demo only (see that
    module's docstring).

    ``config.provider == "claude-code"`` (also accepts ``claude_code``/
    ``claudecode``) dispatches to :class:`~src.providers.claude_code_provider.ClaudeCodeProvider`
    instead — it shells out to the local ``claude`` CLI under the user's
    Claude Code subscription login, so it needs no API key and skips the
    Secrets Provider lookup entirely. Availability is only logged here
    (never raised) so a :class:`~src.providers.profiles.ProfileProvider`
    chain with ``claude-code`` as one of several routes can still fail over
    to the next route at call time instead of blowing up at construction
    time when the CLI happens to be missing. Construction itself goes
    through :func:`~src.providers.factory.build_claude_code_provider`
    (COM-183): the call runs as the account the pool's cost policy chose
    (COM-121/COM-123), or not at all —
    :class:`~src.providers.factory.NoPoolAccountError` when the pool has
    nothing available and
    :class:`~provider_pipeline.model_registry.PoolConfigError` when the project
    declares no pool to choose from (FIE-029).

    For every other provider: uses the Secrets Provider for API key
    resolution, falling back to environment variables if no secrets backend
    is configured. If a cloud proxy URL and cloud token are configured in
    license settings, routes through the Spec Editor Cloud Proxy for
    metered usage.
    """
    if config.provider in _FAKE_PROVIDER_NAMES:
        from src.providers.clients import build_fake_provider

        return build_fake_provider(config.model or "echo")

    import click

    if click.get_current_context(silent=True) is not None:
        from src.cli.commands_agents import require_usable_model_pool

        require_usable_model_pool(str(project_path or Path.cwd()))

    from src.providers.subscriptions import get_subscription_adapter

    adapter = get_subscription_adapter(config.provider)
    if adapter is not None:
        return adapter.build_provider(
            config.model,
            account_id=adapter.configured_account(project_path),
            project_path=project_path,
            role=config.role,
        )

    from src.providers.clients import build_litellm_provider
    from src.providers.role_llm import provider_configured_in_local
    from src.secrets import create_secret_provider

    root = Path(project_path) if project_path else Path.cwd()
    if not provider_configured_in_local(root, config.provider):
        raise ProviderNotConfiguredError(
            f"provider {config.provider!r} is not configured in local.yaml "
            "(llm.models); an API key in the environment does not make it usable"
        )

    # Prefer credentials/base_url on the matching local.yaml pool record;
    # fall back to the secrets backend for providers without inline credentials.
    api_key, api_base, request_timeout = _resolve_local_litellm_credentials(
        root, config.provider, config.model, account_id=account_id
    )
    if not api_key:
        secrets = create_secret_provider(Path.cwd())
        provider_upper = config.provider.upper()
        api_key = secrets.get_secret(f"{provider_upper}_API_KEY")

    return build_litellm_provider(
        config.model,
        api_key=api_key,
        api_base=api_base,
        request_timeout=request_timeout,
        account_id=account_id,
        project_path=root,
    )
