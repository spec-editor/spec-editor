"""The layered settings parser: the single entry to settings.














Three places hold settings, each with its own set of known keys:

* the installation host element (``HOST-*`` with ``installation: true`` in the
  home project) -- machine facts of this installation;
* ``local.yaml`` of the project -- project policy only;
* ``~/.spec-editor/user.yaml`` -- licence key, secrets and UI preferences;
* ``~/.spec-editor/accounts.yaml`` -- subscription accounts by alias (config
  dir, provider, tariff, priority, weekly reset); never a token.

:func:`load_settings` merges, later over earlier: package defaults, the host
layer, ``local.yaml``, ``user.yaml``, environment (``SPEC_EDITOR__<KEY>``).
This module is the only code that opens ``local.yaml`` for its settings.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import structlog
import yaml

from src.tracing import implements, implements_module

implements_module(
    "COM-1279",
    "REQ-145",
    "MOD-005.load_settings",
    "MOD-005.load_user_settings",
    "COM-1280",
    "COM-1283",
    "MOD-005.load_accounts",
    "MOD-005.check_misplaced_settings",
    "MOD-005.scaffold_project_settings",
    "MOD-005.migrate_settings",
    "FIE-028",
    "FIE-029",
    "COM-2996",
    "COM-3131",
    "COM-3134",
    "COM-3140",
    "COM-3141",
)


logger = structlog.get_logger(__name__)

USER_FILE = "user.yaml"
ACCOUNTS_FILE = "accounts.yaml"
LOCAL_FILE = "local.yaml"

#: Package defaults: one default per key, defined here and nowhere else.
DEFAULTS: dict[str, Any] = {
    "queue_url": "redis://localhost:6379",
    "use_web_ui": True,
    "log_level": "INFO",
    "content_language": "en",
    "max_unnamed_added_files": 5,
    "fingerprint_reuse_ms": 1000,
    "implements_refresh_min_s": 5,
    # The minimum connectivity index of a reengineer run without --ci.
    "reengineer_ci_threshold": 0.7,
    # COM-2851: the check for a newer release, and the seconds between two checks.
    "release_check": True,
    "release_check_interval_s": 3600,
    "duty": {
        "answer_mode": True,
        "max_retry_rounds": 2,
        "prompt_budget_tokens": 8000,
        # raise_blocked_question_incident: hours a blocking team question may stay unanswered (max 24)
        "blocked_question_limit_hours": 4,
        # COM-2599: the one editable text that tells a minor validator remark from a substantive one.
        "minor_remark_rule": (
            "A remark is substantive when it says that an existing element already owns the "
            "behaviour or is contradicted, that a source point is not covered or is narrowed in a "
            "way that changes what is built or verified, that an acceptance command or test is "
            "presented as existing but does not exist, or that the analysis contradicts the code "
            "or an owner rule. Every other remark is minor, for example a live_signal "
            "declaration, a wording or file-path slip, or an added detail that contradicts "
            "nothing. In doubt: substantive."
        ),
    },
    "validation": {"flood_limit": 50},
    "feedback_widget": {"enabled": False, "location": "footer", "public_endpoint": ""},
    "publish_endpoint": "https://publish.spec-editor.com/api/v1/publish",
    "control_contour_backend": "python",
}

#: Keys of the host layer (machine facts of the installation).
MACHINE_KEYS = frozenset(
    {
        "queue_url",
        "server",
        "mcp",
        "log_file",
        "port_range",
        "stand_ports",
        "state_dir",
        "build_store",
        "memory_limit",
        "engine_revision",
    }
)
#: Keys of the personal layer.
PERSONAL_KEYS = frozenset({"accounts", "license_key", "secrets", "ui", "use_web_ui"})
#: Keys of the project layer (``local.yaml``): policy only.
PROJECT_KEYS = frozenset(
    {
        "project_path",
        "project_slug",
        "llm",
        "local_endpoints",
        "channels",
        "breakpoints",
        "delivery",
        "validation",
        "coding",
        "role_timeout",
        "roles",
        "modules",
        "methodology_file",
        "log_level",
        "license",
        "openai_api",
        "hosts",
        "max_unnamed_added_files",
        "prompt_language",
        "content_language",
        "code",
        "speech",
        "native_core",
        "fingerprint_reuse_ms",
        "implements_refresh_min_s",
        "reengineer_ci_threshold",
        "memory",
        "duty",
        "release_check",
        "release_check_interval_s",
        "feedback_widget",
        "publish_endpoint",
        "control_contour_backend",
        "routing_rules",
        "org_governance",
    }
)
_LAYER_KEYS = {"host": MACHINE_KEYS, "project": PROJECT_KEYS, "user": PERSONAL_KEYS}
_ENV_KEYS = MACHINE_KEYS | PERSONAL_KEYS | PROJECT_KEYS

#: Never stored in user.yaml.
_TOKEN_KEYS = frozenset({"token", "access_token", "oauth_token", "api_token"})

_WARNED: set[tuple[str, str]] = set()

#: Runtime readers of ``llm.models`` in ``local.yaml`` (COM-1941, the migrate
#: guard). Each reader registers itself from its own module with
#: :func:`register_llm_models_reader` and unregisters by ceasing to read.
LLM_MODELS_READERS: tuple[str, ...] = ()


@implements("COM-1941")
def register_llm_models_reader(name: str) -> None:
    """Register a runtime reader of ``llm.models`` in ``local.yaml`` with the migrate guard."""
    global LLM_MODELS_READERS
    if name not in LLM_MODELS_READERS:
        LLM_MODELS_READERS = (*LLM_MODELS_READERS, name)


class SettingsMigrationRefusedError(RuntimeError):
    """The migrate guard: a runtime reader of ``llm.models`` in ``local.yaml`` remains."""

    def __init__(self, readers: tuple[str, ...]) -> None:
        self.readers = readers
        super().__init__(
            "migrate settings refused, nothing moved: llm.models in local.yaml is still "
            "read at runtime by " + ", ".join(readers)
        )


def _read_yaml(path: Path) -> dict[str, Any]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def read_project_settings(project_path: str | Path) -> dict[str, Any]:
    """The project layer: ``<project>/local.yaml`` as a dict; ``{}`` when absent or invalid."""
    return _read_yaml(Path(project_path) / LOCAL_FILE)


def write_project_settings(project_path: str | Path, data: dict[str, Any]) -> Path:
    """Write ``data`` as the human-readable ``<project>/local.yaml`` (COM-2552)."""
    path = Path(project_path) / LOCAL_FILE
    path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    return path


def _strip_tokens(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            k: _strip_tokens(v)
            for k, v in value.items()
            if str(k).lower() not in _TOKEN_KEYS
        }
    if isinstance(value, list):
        return [_strip_tokens(v) for v in value]
    return value


def registry_home() -> Path:
    from src.config.project_registry import registry_home as _home

    return _home()


def user_settings_path(home: Path | None = None) -> Path:
    return Path(home) / USER_FILE if home else registry_home() / USER_FILE


def load_user_settings(home: Path | None = None) -> dict[str, Any]:
    """The personal layer from ``~/.spec-editor/user.yaml``; a token is dropped."""
    return _strip_tokens(_read_yaml(user_settings_path(home)))


_ACCOUNT_FIELDS = (
    "config_dir",
    "provider",
    "tariff",
    "priority",
    "weekly_reset",
    "render_mode",
    "mcp_probe",
)


def accounts_path(home: Path | None = None) -> Path:
    return Path(home) / ACCOUNTS_FILE if home else registry_home() / ACCOUNTS_FILE


def load_accounts(home: Path | None = None) -> dict[str, dict[str, Any]]:
    """Accounts from ``~/.spec-editor/accounts.yaml`` keyed by alias; a token is dropped.

    The file is a mapping ``alias -> {config_dir, provider, tariff, priority,
    weekly_reset}``; a list of records carrying ``alias`` is read the same way.
    """
    raw = _strip_tokens(_read_yaml(accounts_path(home)))
    raw = raw.get("accounts", raw)
    if isinstance(raw, list):
        raw = {
            str(r["alias"]): {k: v for k, v in r.items() if k != "alias"}
            for r in raw
            if isinstance(r, dict) and r.get("alias")
        }
    out: dict[str, dict[str, Any]] = {}
    for alias, rec in raw.items():
        if isinstance(rec, dict):
            out[str(alias)] = {k: rec.get(k) for k in _ACCOUNT_FIELDS}
    return out


def _local_account_records(local: dict[str, Any]) -> list[dict[str, Any]]:
    llm = local.get("llm")
    models = llm.get("models") if isinstance(llm, dict) else None
    return (
        [m for m in models if isinstance(m, dict)] if isinstance(models, list) else []
    )


def home_project_path(registry: Path | None = None) -> Path | None:
    """The installation's home project: the registry record marked ``home``."""
    import json

    from src.storage.registry_path import resolve_registry_path

    f = resolve_registry_path(registry or registry_home())
    try:
        records = json.loads(f.read_text() or "{}")
    except (OSError, ValueError):
        return None
    for record in records.values():
        if isinstance(record, dict) and record.get("home") and record.get("path"):
            return Path(record["path"])
    return None


def _frontmatter(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    if not text.startswith("---"):
        return {}
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}
    try:
        data = yaml.safe_load(parts[1]) or {}
    except yaml.YAMLError:
        return {}
    return data if isinstance(data, dict) else {}


def _find_installation_host(home_project: Path | None):
    """Return ``(storage, element)`` for the installation HOST-* element, or ``(None, None)``."""
    if home_project is None:
        return None, None
    root = Path(home_project)
    if not root.is_dir():
        return None, None
    from src.storage.filesystem import shared_storage

    storage = shared_storage(root)
    candidates = [
        *storage.list_by_type("implementation", "host"),
        *storage.list_by_type("", "host"),
    ]
    seen: set[str] = set()
    for summary in candidates:
        if summary.id in seen:
            continue
        seen.add(summary.id)
        try:
            elem = storage.read_element(summary.id)
        except KeyError:
            continue
        if elem.attributes.get("installation") is True:
            return storage, elem
    return storage, None


def _host_facts(storage: Any, elem: Any) -> tuple[dict[str, Any], str]:
    loc = storage.element_location(elem.id) if storage is not None else None
    if loc:
        meta = _frontmatter(Path(loc))
        return {k: meta[k] for k in MACHINE_KEYS if k in meta}, str(loc)
    return {
        k: elem.attributes[k] for k in MACHINE_KEYS if k in elem.attributes
    }, elem.id


@implements("COM-3018")
def installation_host_path(home_project: Path | None) -> Path | None:
    storage, elem = _find_installation_host(home_project)
    if storage is None or elem is None:
        return None
    loc = storage.element_location(elem.id)
    return Path(loc) if loc else None


@implements("COM-3018")
def load_installation_host_facts(home_project: Path | None) -> dict[str, Any]:
    """Machine facts: attributes of the installation host element."""
    storage, elem = _find_installation_host(home_project)
    if elem is None:
        return {}
    facts, _ = _host_facts(storage, elem)
    return facts


def _env_layer(env: dict[str, str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in _ENV_KEYS:
        raw = env.get(f"SPEC_EDITOR__{key.upper()}")
        if raw is not None:
            try:
                out[key] = yaml.safe_load(raw)
            except yaml.YAMLError:
                out[key] = raw
    return out


def _warn_unknown(layer: str, source: str, data: dict[str, Any]) -> None:
    known = _LAYER_KEYS[layer]
    for key in data:
        if key in known or (layer == "project" and key in MACHINE_KEYS | PERSONAL_KEYS):
            continue
        if (source, key) in _WARNED:
            continue
        _WARNED.add((source, key))
        logger.warning("config_unknown_field_skipped", file=source, field=key)


class LayeredSettings:
    """Merged values with typed accessors; one default per key (``DEFAULTS``)."""

    def __init__(self, values: dict[str, Any], origin: dict[str, str]) -> None:
        self.values = values
        self.origin = origin

    def get(self, key: str, default: Any = None) -> Any:
        if key in self.values:
            return self.values[key]
        return DEFAULTS.get(key, default)

    def get_str(self, key: str) -> str:
        v = self.get(key, "")
        return "" if v is None else str(v)

    def get_int(self, key: str) -> int:
        return int(self.get(key, 0))

    def get_bool(self, key: str) -> bool:
        v = self.get(key, False)
        return v.lower() in ("1", "true", "yes") if isinstance(v, str) else bool(v)

    def get_path(self, key: str) -> Path | None:
        v = self.get(key)
        return Path(str(v)).expanduser() if v else None

    def get_dict(self, key: str) -> dict[str, Any]:
        v = self.get(key, {})
        return v if isinstance(v, dict) else {}


@implements("COM-3131", "COM-3140")
def load_settings(
    project_path: str | Path | None = None,
    *,
    home_project: str | Path | None = None,
    user_home: Path | None = None,
    env: dict[str, str] | None = None,
) -> LayeredSettings:
    """Merge defaults, host facts, ``local.yaml``, ``user.yaml`` and environment."""
    values: dict[str, Any] = dict(DEFAULTS)
    origin: dict[str, str] = dict.fromkeys(values, "default")

    def merge(layer: str, data: dict[str, Any]) -> None:
        for k, v in data.items():
            if k in _ENV_KEYS or layer == "env":
                values[k] = v
                origin[k] = layer

    home = Path(home_project) if home_project else home_project_path()
    storage, host_elem = _find_installation_host(home)
    if host_elem is not None:
        host, host_source = _host_facts(storage, host_elem)
        _warn_unknown("host", host_source, host)
    else:
        host = {}
    merge("host", host)

    local: dict[str, Any] = {}
    if project_path is not None:
        lf = Path(project_path) / LOCAL_FILE
        local = _read_yaml(lf)
        _warn_unknown("project", str(lf), local)
    merge("project", local)

    uf = user_settings_path(user_home)
    user = load_user_settings(user_home)
    _warn_unknown("user", str(uf), user)
    merge("user", user)
    values["accounts"] = load_accounts(user_home)
    origin["accounts"] = "accounts"

    merge("env", _env_layer(dict(os.environ if env is None else env)))
    if "routing_rules" in values:
        from src.agents.question_routing_dsl import load_routing_rules

        values["routing_rules"] = load_routing_rules(values["routing_rules"])
    if "org_governance" in values and values["org_governance"] is not None:
        from src.agents.org_governance_dsl import (
            load_org_governance,
            verify_guardrail_precedence,
        )

        org_gov = load_org_governance(values["org_governance"])
        verify_guardrail_precedence(org_gov)
        values["org_governance"] = org_gov
    return LayeredSettings(values, origin)


#: Operator settings whose environment variable is the bare upper-case name.
_WALK_BOUND_ENV = {
    "fingerprint_reuse_ms": "SPEC_EDITOR_FINGERPRINT_REUSE_MS",
    "implements_refresh_min_s": "SPEC_EDITOR_IMPLEMENTS_REFRESH_MIN_S",
}


@implements("COM-1844")
def walk_bound_settings(
    project_path: str | Path | None = None, *, env: dict[str, str] | None = None
) -> dict[str, float]:
    """Defaults of SPEC_EDITOR_FINGERPRINT_REUSE_MS and SPEC_EDITOR_IMPLEMENTS_REFRESH_MIN_S.

    The environment variable overrides ``local.yaml``; a missing key or an
    unparsable or negative value falls back to the built-in default.


    """
    environ = os.environ if env is None else env
    local = (
        _read_yaml(Path(project_path) / LOCAL_FILE) if project_path is not None else {}
    )
    out: dict[str, float] = {}
    for key, var in _WALK_BOUND_ENV.items():
        for raw in (environ.get(var), local.get(key)):
            try:
                value = float(raw)  # type: ignore[arg-type]  # None -> TypeError, caught below
            except (TypeError, ValueError):
                continue
            if value >= 0:
                out[key] = value
                break
        else:
            out[key] = float(DEFAULTS[key])
    return out


@implements("COM-2851")
def release_check_settings(
    project_path: str | Path | None = None, *, env: dict[str, str] | None = None
) -> tuple[bool, float]:
    """Whether the release check is on, and the seconds between two checks.

    SPEC_EDITOR_RELEASE_CHECK overrides ``release_check`` of ``local.yaml``; an
    interval that is not a positive number falls back to the built-in default.
    """
    environ = os.environ if env is None else env
    local = (
        _read_yaml(Path(project_path) / LOCAL_FILE) if project_path is not None else {}
    )
    switch = environ.get("SPEC_EDITOR_RELEASE_CHECK") or local.get(
        "release_check", DEFAULTS["release_check"]
    )
    enabled = str(switch).strip().lower() not in ("0", "false", "no", "off")
    try:
        interval = float(local.get("release_check_interval_s"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        interval = 0.0
    if not interval > 0:
        interval = float(DEFAULTS["release_check_interval_s"])
    return enabled, interval


#: SRC-BUG-1792: how a process that does not own the model reaches the owning server.
#: ``storage_remote_clients`` 1 (default) turns remote storage on; ``storage_remote_retry_s``
#: is how long a remote call waits for a restarting server before it fails.
STORAGE_CLIENT_DEFAULTS: dict[str, float] = {
    "storage_remote_clients": 1,
    "storage_remote_retry_s": 300,
}
_STORAGE_CLIENT_ENV = {
    "storage_remote_clients": "SPEC_EDITOR_STORAGE_REMOTE_CLIENTS",
    "storage_remote_retry_s": "SPEC_EDITOR_STORAGE_REMOTE_RETRY_S",
}


@implements("COM-3017")
def storage_client_settings(
    project_path: str | Path | None = None, *, env: dict[str, str] | None = None
) -> dict[str, float]:
    """The environment variable overrides ``local.yaml``; else the default above."""
    environ = os.environ if env is None else env
    local = (
        _read_yaml(Path(project_path) / LOCAL_FILE) if project_path is not None else {}
    )
    out: dict[str, float] = {}
    for key, var in _STORAGE_CLIENT_ENV.items():
        for raw in (environ.get(var), local.get(key)):
            try:
                value = float(raw)  # type: ignore[arg-type]  # None -> TypeError, caught below
            except (TypeError, ValueError):
                continue
            if value >= 0:
                out[key] = value
                break
        else:
            out[key] = float(STORAGE_CLIENT_DEFAULTS[key])
    return out


#: Selectable control contour backend (``"python"`` or ``"se-server"``).
CONTROL_CONTOUR_BACKENDS: frozenset[str] = frozenset({"python", "se-server"})
CONTROL_CONTOUR_BACKEND_DEFAULT: str = "python"
CONTROL_CONTOUR_BACKEND_KEY: str = "control_contour_backend"
CONTROL_CONTOUR_BACKEND_ENV: str = "SPEC_EDITOR_CONTROL_CONTOUR_BACKEND"


@implements("COM-3116", "COM-3116.serve_capabilities_and_backend_config")
def control_contour_backend(
    project_path: str | Path | None = None,
    *,
    env: dict[str, str] | None = None,
    override: str | None = None,
) -> str:
    """Control contour backend: ``"python"`` (default) or ``"se-server"``.

    Precedence: explicit ``override`` (e.g. CLI flag), then
    ``SPEC_EDITOR_CONTROL_CONTOUR_BACKEND``, then ``control_contour_backend``
    in ``local.yaml``, else ``"python"``.
    """
    environ = os.environ if env is None else env
    local = (
        _read_yaml(Path(project_path) / LOCAL_FILE) if project_path is not None else {}
    )
    for raw in (
        override,
        environ.get(CONTROL_CONTOUR_BACKEND_ENV),
        local.get(CONTROL_CONTOUR_BACKEND_KEY),
    ):
        if isinstance(raw, str):
            candidate = raw.strip().lower()
            if candidate in CONTROL_CONTOUR_BACKENDS:
                return candidate
    return CONTROL_CONTOUR_BACKEND_DEFAULT


def check_misplaced_settings(project_path: str | Path) -> list[dict[str, str]]:
    """Machine or personal keys found in ``local.yaml``, each with where it belongs."""
    local = _read_yaml(Path(project_path) / LOCAL_FILE)
    out = []
    for key in local:
        if key in MACHINE_KEYS and key not in PROJECT_KEYS:
            out.append({"key": key, "belongs": "installation host element"})
        elif key in PERSONAL_KEYS and key not in PROJECT_KEYS:
            out.append({"key": key, "belongs": str(user_settings_path())})
    return out


@implements("COM-1282")
def scaffold_project_settings(project_path: str | Path, **policy: Any) -> Path:
    """Write a policy-only ``local.yaml``; machine and personal keys are refused."""
    path = Path(project_path) / LOCAL_FILE
    data = _read_yaml(path)
    data["project_path"] = str(Path(project_path))
    for k, v in policy.items():
        if k in MACHINE_KEYS | PERSONAL_KEYS:
            continue
        data[k] = v
    for k in MACHINE_KEYS | PERSONAL_KEYS:
        data.pop(k, None)
    path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    return path


@implements(
    "COM-1941",
    "REQ-483",
    note="(guard_account_migration); the installation host is read from the model;",
)
def migrate_settings(
    project_path: str | Path,
    *,
    home_project: str | Path | None = None,
    user_home: Path | None = None,
    dry_run: bool = False,
) -> dict[str, list[str]]:
    """Move machine keys to the host element, personal keys to user.yaml; journal it.



    The guard comes first: while a runtime reader of ``llm.models`` in
    ``local.yaml`` remains (:data:`LLM_MODELS_READERS`) it raises
    :class:`SettingsMigrationRefusedError` and moves nothing.
    """
    if LLM_MODELS_READERS:
        raise SettingsMigrationRefusedError(LLM_MODELS_READERS)
    project_path = Path(project_path)
    lf = project_path / LOCAL_FILE
    local = _read_yaml(lf)
    machine = [k for k in local if k in MACHINE_KEYS]
    personal = [k for k in local if k in PERSONAL_KEYS]
    records = _local_account_records(local)
    moved = {"machine": machine, "personal": personal}
    if records:
        moved["accounts"] = [
            str(r.get("account_id") or r.get("alias")) for r in records
        ]
    if dry_run or not (machine or personal or records):
        return moved

    if records:
        af = accounts_path(user_home)
        accounts = load_accounts(user_home)
        for r in records:
            alias = str(r.get("account_id") or r.get("alias"))
            rec_creds: dict[str, Any] = (
                r["credentials"] if isinstance(r.get("credentials"), dict) else {}
            )
            accounts[alias] = {
                "config_dir": rec_creds.get("config_dir", r.get("config_dir")),
                "provider": r.get("provider"),
                "tariff": r.get("tariff"),
                "priority": r.get("priority"),
                "weekly_reset": r.get("weekly_reset"),
            }
        af.parent.mkdir(parents=True, exist_ok=True)
        af.write_text(
            yaml.safe_dump(accounts, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
        del local["llm"]["models"]

    if personal:
        uf = user_settings_path(user_home)
        user = _read_yaml(uf)
        for k in personal:
            user[k] = _strip_tokens(local.pop(k))
        uf.parent.mkdir(parents=True, exist_ok=True)
        uf.write_text(
            yaml.safe_dump(user, allow_unicode=True, sort_keys=False), encoding="utf-8"
        )
    if machine:
        home = (
            Path(home_project)
            if home_project
            else (home_project_path() or project_path)
        )
        host = installation_host_path(home)
        if host is not None:
            # none is created here under a name written in code, so without one
            # the machine keys stay in local.yaml.
            meta = _frontmatter(host)
            body = host.read_text(encoding="utf-8").split("---", 2)[2]
            for k in machine:
                meta[k] = local.pop(k)
            host.write_text(
                "---\n"
                + yaml.safe_dump(meta, allow_unicode=True, sort_keys=True)
                + "---"
                + body,
                encoding="utf-8",
            )
    lf.write_text(
        yaml.safe_dump(local, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )

    import json
    import time

    journal = project_path / "journal"
    journal.mkdir(exist_ok=True)
    with (journal / "settings_migration.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(
            json.dumps({"event": "settings/migrated", "ts": time.time(), **moved})
            + "\n"
        )
    return moved
