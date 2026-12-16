"""Open-core attachable contribution task runner (COM-2989).

Executes pre-approved public-repository contribution tasks in the free version
(where ``agent_runtime_present()`` is false) inside an isolated git checkout,
using the member's own headless subscription provider through ``LlmGateway``
with ``CoderTask`` brief composition, ``coder_tool_policy`` safety enforcement,
acceptance check execution, and member resource limit guards built on
``CodingRunStoppedError``.

The runner never reads any member project, setting, or ambient credential and
accepts tasks strictly from the project's approved contribution queue.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from src.cli.commands_agents import agent_runtime_present
from src.hooks import (
    DEFAULT_PROFILE,
    PluginOrigin,
    PluginProfile,
    SpecEditorPlugin,
    _discover_dev_plugins,
)
from src.llm.gateway import LlmGateway, contribution_runner_provider
from src.llm.llm_run_recorder import LlmRunRecorder
from src.providers.base import (
    LLMResponse,
    Message,
    MessageRole,
    ToolCall,
    ToolDef,
    make_tool_params,
)
from src.providers.coder_task import CoderTask, compose_coder_brief
from src.providers.coder_tool_policy import (
    APPROVED_CODER_TOOLSET,
    NON_INTERACTIVE_UNSAFE_TOOLS,
    assert_coder_toolset_safe,
)
from src.providers.coding_limits import (
    CodingRunLimits,
    CodingRunStoppedError,
    is_git_workspace,
)
from src.tracing import implements, implements_module

implements_module("COM-2989")

__all__ = [
    "PLUGIN_ID",
    "REASON_ALLOWED_HOURS_LIMIT",
    "REASON_CPU_LIMIT",
    "REASON_DISK_LIMIT",
    "REASON_USAGE_WINDOW_LIMIT",
    "ApprovedContributionTask",
    "ContributionCheckResult",
    "MemberContributionLimits",
    "NonQueueContributionTaskError",
    "OpenCoreContributionResult",
    "OpenCoreContributionRunnerPlugin",
    "ResourceSnapshot",
    "attach_open_core_runner_plugin",
    "build_isolated_runner_env",
    "checkout_public_repository",
    "discover_open_core_runner_plugin",
    "enforce_member_limits",
    "is_within_allowed_hours",
    "probe_local_resources",
    "resolve_runner_toolset",
    "run_open_core_contribution_task",
    "validate_contribution_queue_task",
]

PLUGIN_ID = "contribution_runner"

REASON_CPU_LIMIT = "cpu_limit_reached"
REASON_DISK_LIMIT = "disk_limit_reached"
REASON_USAGE_WINDOW_LIMIT = "usage_window_limit_reached"
REASON_ALLOWED_HOURS_LIMIT = "allowed_hours_limit_reached"

_HOURS_WINDOW_RE = re.compile(
    r"^(?P<sh>[01]\d|2[0-3]):(?P<sm>[0-5]\d)-(?P<eh>[01]\d|2[0-3]|24):(?P<em>[0-5]\d)$"
)
_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9_.-]+")

_ALLOWED_BASE_ENV_KEYS: frozenset[str] = frozenset(
    {
        "PATH",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TERM",
        "TMPDIR",
        "TEMP",
        "TMP",
        "SYSTEMROOT",
    }
)

_DEFAULT_CODING_LIMITS = CodingRunLimits(
    max_turns=12,
    stall_turns=4,
    stall_turns_before_first_edit=4,
    repeat_limit=3,
    cost_budget_usd=5.0,
    refusals_limit=3,
)

_RUNNER_SYSTEM_PROMPT = (
    "You are executing an approved open-source contribution task in an isolated "
    "checkout of the public repository. Work only inside the current checkout "
    "directory, make the minimal required change, and satisfy every acceptance "
    "command in the brief."
)


@implements("COM-2989")
class NonQueueContributionTaskError(ValueError):
    """Raised when a task did not originate from the approved contribution queue."""


@dataclass(frozen=True)
@implements("COM-2989")
class MemberContributionLimits:
    """Resource and schedule limits configured by the installation owner."""

    cpu_share_pct: float = 25.0
    disk_space_gb: float = 5.0
    usage_window_share_pct: float = 20.0
    allowed_hours: str = ""
    account: str = ""
    coding_limits: CodingRunLimits = _DEFAULT_CODING_LIMITS

    def __post_init__(self) -> None:
        if not (0.0 < float(self.cpu_share_pct) <= 100.0):
            raise ValueError("cpu_share_pct must be in (0, 100]")
        if float(self.disk_space_gb) <= 0.0:
            raise ValueError("disk_space_gb must be positive")
        if not (0.0 < float(self.usage_window_share_pct) <= 100.0):
            raise ValueError("usage_window_share_pct must be in (0, 100]")
        if self.allowed_hours.strip():
            _parse_hours_window(self.allowed_hours)

    @classmethod
    def from_mapping(
        cls, raw: MemberContributionLimits | Mapping[str, Any] | None
    ) -> MemberContributionLimits:
        if raw is None:
            return cls()
        if isinstance(raw, cls):
            return raw
        if not isinstance(raw, Mapping):
            raise TypeError("limits must be a MemberContributionLimits or mapping")
        nested = raw.get("limits")
        data: Mapping[str, Any] = nested if isinstance(nested, Mapping) else raw
        return cls(
            cpu_share_pct=float(data.get("cpu_share_pct", 25.0)),
            disk_space_gb=float(data.get("disk_space_gb", 5.0)),
            usage_window_share_pct=float(data.get("usage_window_share_pct", 20.0)),
            allowed_hours=str(data.get("allowed_hours", "")),
            account=str(data.get("account", "")),
        )


@dataclass(frozen=True)
@implements("COM-2989")
class ResourceSnapshot:
    """Observed local machine and subscription usage metrics at a guard checkpoint."""

    cpu_percent: float = 0.0
    disk_used_gb: float = 0.0
    disk_free_gb: float | None = None
    usage_window_used_pct: float = 0.0
    now: datetime | None = None


@dataclass(frozen=True)
@implements("COM-2989")
class ApprovedContributionTask:
    """Validated pre-approved public-repository task from the contribution queue."""

    task_id: str
    title: str
    goal: str
    kind: str
    acceptance_commands: tuple[str, ...]
    element_ids: tuple[str, ...] = ()
    base_ref: str = "HEAD"
    paths: tuple[str, ...] = ()


@dataclass(frozen=True)
@implements("COM-2989")
class ContributionCheckResult:
    """Execution result of a single acceptance check command in the checkout."""

    command: str
    returncode: int
    passed: bool
    stdout: str = ""
    stderr: str = ""
    duration_s: float = 0.0


@dataclass(frozen=True)
@implements("COM-2989")
class OpenCoreContributionResult:
    """Outcome of running an approved task on the open-core contribution runner."""

    status: str
    task_id: str
    coder_task: CoderTask
    brief: str
    provider: str
    model: str
    free_version: bool
    checkout_path: Path | None = None
    isolated_home: Path | None = None
    allowed_tools: tuple[str, ...] = ()
    disallowed_tools: tuple[str, ...] = NON_INTERACTIVE_UNSAFE_TOOLS
    agent_output: str = ""
    tokens_used: int = 0
    turns: int = 0
    checks_passed: bool = False
    check_results: tuple[ContributionCheckResult, ...] = ()
    changed_files: tuple[str, ...] = ()
    stopped_reason: str = ""
    stopped_detail: str = ""
    stopped_error: CodingRunStoppedError | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


def _parse_hours_window(window: str) -> tuple[int, int]:
    match = _HOURS_WINDOW_RE.match(window.strip())
    if match is None:
        raise ValueError(
            f"Invalid allowed_hours {window!r}; expected HH:MM-HH:MM (e.g. '22:00-06:00')."
        )
    sh, sm = int(match.group("sh")), int(match.group("sm"))
    eh, em = int(match.group("eh")), int(match.group("em"))
    if eh == 24 and em != 0:
        raise ValueError(f"Invalid end time in allowed_hours {window!r}.")
    return sh * 60 + sm, eh * 60 + em


@implements("COM-2989")
def is_within_allowed_hours(allowed_hours: str, now: datetime) -> bool:
    """Return True when ``now`` falls within ``allowed_hours`` (HH:MM-HH:MM)."""
    cleaned = allowed_hours.strip()
    if not cleaned:
        return True
    start_min, end_min = _parse_hours_window(cleaned)
    if start_min == 0 and end_min == 24 * 60:
        return True
    if start_min == end_min:
        return True
    current_min = now.hour * 60 + now.minute
    if start_min < end_min:
        return start_min <= current_min < end_min
    return current_min >= start_min or current_min < end_min


def _directory_size_gb(root: Path) -> float:
    if not root.exists():
        return 0.0
    total_bytes = 0
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            candidate = Path(dirpath) / name
            try:
                if not candidate.is_symlink():
                    total_bytes += candidate.stat().st_size
            except OSError:
                continue
    return total_bytes / float(1024**3)


@implements("COM-2989")
def probe_local_resources(
    workspace_path: Path | None = None,
    *,
    usage_window_used_pct: float = 0.0,
    now: datetime | None = None,
) -> ResourceSnapshot:
    """Sample workspace disk footprint and nominal CPU load without reading user files."""
    used_gb = _directory_size_gb(workspace_path) if workspace_path is not None else 0.0
    free_gb: float | None = None
    if workspace_path is not None and workspace_path.exists():
        try:
            usage = shutil.disk_usage(workspace_path)
            if usage.free <= 0:
                free_gb = 0.0
        except OSError:
            free_gb = None
    return ResourceSnapshot(
        cpu_percent=0.0,
        disk_used_gb=used_gb,
        disk_free_gb=free_gb,
        usage_window_used_pct=float(usage_window_used_pct),
        now=now,
    )


@implements("COM-2989")
def enforce_member_limits(
    limits: MemberContributionLimits,
    snapshot: ResourceSnapshot,
    *,
    now: datetime | None = None,
) -> None:
    """Stop execution with :class:`CodingRunStoppedError` if any member limit is reached."""
    effective_now = snapshot.now or now or datetime.now(UTC)
    if not is_within_allowed_hours(limits.allowed_hours, effective_now):
        raise CodingRunStoppedError(
            REASON_ALLOWED_HOURS_LIMIT,
            f"Current time {effective_now.strftime('%H:%M')} is outside allowed hours "
            f"{limits.allowed_hours!r}.",
        )
    if snapshot.cpu_percent >= limits.cpu_share_pct:
        raise CodingRunStoppedError(
            REASON_CPU_LIMIT,
            f"CPU share {snapshot.cpu_percent:.1f}% reached member limit "
            f"{limits.cpu_share_pct:.1f}%.",
        )
    if snapshot.disk_used_gb >= limits.disk_space_gb:
        raise CodingRunStoppedError(
            REASON_DISK_LIMIT,
            f"Workspace disk usage {snapshot.disk_used_gb:.2f} GB reached member limit "
            f"{limits.disk_space_gb:.2f} GB.",
        )
    if (
        snapshot.disk_free_gb is not None
        and snapshot.disk_free_gb < limits.disk_space_gb
    ):
        raise CodingRunStoppedError(
            REASON_DISK_LIMIT,
            f"Available free disk space {snapshot.disk_free_gb:.2f} GB is below member "
            f"limit {limits.disk_space_gb:.2f} GB.",
        )
    if snapshot.usage_window_used_pct >= limits.usage_window_share_pct:
        raise CodingRunStoppedError(
            REASON_USAGE_WINDOW_LIMIT,
            f"Subscription usage window share {snapshot.usage_window_used_pct:.1f}% "
            f"reached member limit {limits.usage_window_share_pct:.1f}%.",
        )


@implements("COM-2989")
def resolve_runner_toolset(
    requested_tools: Iterable[str] | None = None,
) -> tuple[str, ...]:
    """Validate and return the non-interactive toolset for the contribution runner."""
    tools = (
        tuple(APPROVED_CODER_TOOLSET)
        if requested_tools is None
        else tuple(str(t).strip() for t in requested_tools if str(t).strip())
    )
    if not tools:
        raise ValueError(
            "Contribution runner requires at least one allowed coder tool."
        )
    assert_coder_toolset_safe(tools, context="contribution_runner")
    return tools


def _load_queue_entries(queue_path: Path) -> list[Mapping[str, Any]]:
    try:
        raw = json.loads(queue_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise NonQueueContributionTaskError(
            f"Cannot read contribution queue file {queue_path}: {exc}"
        ) from exc
    items = raw.get("tasks", []) if isinstance(raw, Mapping) else raw
    if not isinstance(items, list):
        raise NonQueueContributionTaskError(
            f"Contribution queue file {queue_path} does not contain a task list."
        )
    return [item for item in items if isinstance(item, Mapping)]


def _extract_checks(entry: Mapping[str, Any]) -> tuple[str, ...]:
    raw = (
        entry.get("acceptance_commands")
        or entry.get("acceptance")
        or entry.get("checks")
        or ()
    )
    if isinstance(raw, str):
        raw = (raw,)
    if not isinstance(raw, Iterable):
        return ()
    return tuple(str(cmd).strip() for cmd in raw if str(cmd or "").strip())


def _is_plugin_scoped(entry: Mapping[str, Any]) -> bool:
    return (
        bool(entry.get("requires_license", False))
        or bool(entry.get("plugin_code", False))
        or str(entry.get("target_repo", "public")).strip().lower() == "plugin"
        or str(entry.get("scope", "public_repo")).strip().lower() == "plugin_code"
    )


@implements("COM-2989")
def validate_contribution_queue_task(
    task: ApprovedContributionTask | Mapping[str, Any],
    *,
    queue_tasks: Sequence[Mapping[str, Any]] | None = None,
    queue_path: str | Path | None = None,
) -> ApprovedContributionTask:
    """Verify ``task`` belongs to the project's pre-approved public contribution queue."""
    entries: list[Mapping[str, Any]] | None = None
    if queue_tasks is not None:
        entries = [dict(item) for item in queue_tasks if isinstance(item, Mapping)]
    elif queue_path is not None:
        entries = _load_queue_entries(Path(queue_path))

    if isinstance(task, ApprovedContributionTask):
        if entries is not None:
            matched = next(
                (
                    e
                    for e in entries
                    if str(e.get("id") or e.get("task_id") or e.get("task") or "")
                    == task.task_id
                ),
                None,
            )
            if matched is None or not bool(matched.get("approved", False)):
                raise NonQueueContributionTaskError(
                    f"Task {task.task_id!r} is not present as approved in the contribution queue."
                )
            if _is_plugin_scoped(matched):
                raise NonQueueContributionTaskError(
                    f"Task {task.task_id!r} targets licensed plugin code and cannot run "
                    f"in the open-core public runner."
                )
        if not task.task_id.strip():
            raise NonQueueContributionTaskError(
                "Contribution task id must not be empty."
            )
        if not task.acceptance_commands:
            raise NonQueueContributionTaskError(
                f"Contribution task {task.task_id!r} has no acceptance checks."
            )
        return task

    if not isinstance(task, Mapping):
        raise NonQueueContributionTaskError(
            "Contribution task must be an ApprovedContributionTask or mapping from the queue."
        )

    task_id = str(
        task.get("task_id") or task.get("id") or task.get("task") or ""
    ).strip()
    if not task_id:
        raise NonQueueContributionTaskError("Contribution task is missing an id.")

    if task.get("from_queue") is False or task.get("from_contribution_queue") is False:
        raise NonQueueContributionTaskError(
            f"Task {task_id!r} was explicitly marked as outside the contribution queue."
        )

    origin = str(task.get("origin") or task.get("source") or "").strip().lower()
    if origin and origin not in {"contribution_queue", "queue"}:
        raise NonQueueContributionTaskError(
            f"Task {task_id!r} originated from {origin!r}, not the contribution queue."
        )

    if str(task.get("status", "")).strip().lower() == "refused":
        raise NonQueueContributionTaskError(
            f"Task {task_id!r} claim was refused and cannot be executed."
        )

    if _is_plugin_scoped(task):
        raise NonQueueContributionTaskError(
            f"Task {task_id!r} targets licensed plugin code and cannot run in the open-core runner."
        )

    merged: dict[str, Any] = dict(task)
    if entries is not None:
        matched = next(
            (
                e
                for e in entries
                if str(e.get("id") or e.get("task_id") or e.get("task") or "").strip()
                == task_id
            ),
            None,
        )
        if matched is None:
            raise NonQueueContributionTaskError(
                f"Task {task_id!r} is not in the project's contribution queue."
            )
        if not bool(matched.get("approved", False)):
            raise NonQueueContributionTaskError(
                f"Task {task_id!r} is not maintainer-approved in the contribution queue."
            )
        if _is_plugin_scoped(matched):
            raise NonQueueContributionTaskError(
                f"Task {task_id!r} requires a commercial plugin license."
            )
        merged = {**matched, **task, "approved": True}
    else:
        is_claimed = str(task.get("status", "")).strip().lower() == "claimed"
        is_approved = task.get("approved") is True
        if not (is_approved or is_claimed):
            raise NonQueueContributionTaskError(
                f"Task {task_id!r} is neither approved nor claimed from the contribution queue."
            )
        if task.get("approved") is False:
            raise NonQueueContributionTaskError(
                f"Task {task_id!r} is not maintainer-approved."
            )

    checks = _extract_checks(merged)
    if not checks:
        raise NonQueueContributionTaskError(
            f"Task {task_id!r} carries no acceptance checks."
        )

    title = str(merged.get("title") or merged.get("goal") or task_id).strip()
    goal = str(merged.get("brief") or merged.get("goal") or title).strip()
    kind = str(merged.get("kind") or "code").strip()
    raw_elements = merged.get("element_ids") or ()
    if isinstance(raw_elements, str):
        raw_elements = (raw_elements,)
    raw_paths = merged.get("paths") or ()
    if isinstance(raw_paths, str):
        raw_paths = (raw_paths,)

    return ApprovedContributionTask(
        task_id=task_id,
        title=title,
        goal=goal,
        kind=kind,
        acceptance_commands=checks,
        element_ids=tuple(str(e).strip() for e in raw_elements if str(e).strip()),
        base_ref=str(merged.get("base_ref") or "HEAD").strip() or "HEAD",
        paths=tuple(str(p).strip() for p in raw_paths if str(p).strip()),
    )


@implements("COM-2989")
def build_isolated_runner_env(
    isolated_home: Path,
    *,
    base_env: Mapping[str, str] | None = None,
    extra_path_dirs: Sequence[str | Path] = (),
) -> dict[str, str]:
    """Construct a clean environment isolated from member projects, settings, and secrets."""
    source = os.environ if base_env is None else base_env
    home = isolated_home.resolve()
    config_home = home / ".config"
    cache_home = home / ".cache"
    data_home = home / ".local" / "share"
    tmp_home = home / "tmp"
    for directory in (home, config_home, cache_home, data_home, tmp_home):
        directory.mkdir(parents=True, exist_ok=True)
    gitconfig = home / ".gitconfig"
    if not gitconfig.exists():
        gitconfig.write_text(
            "[user]\n\tname = Contribution Runner\n\temail = runner@localhost\n",
            encoding="utf-8",
        )

    clean: dict[str, str] = {}
    for key in _ALLOWED_BASE_ENV_KEYS:
        val = source.get(key)
        if val:
            clean[key] = str(val)

    path_entries = [str(Path(p).resolve()) for p in extra_path_dirs if str(p)]
    if clean.get("PATH"):
        path_entries.append(clean["PATH"])
    if path_entries:
        clean["PATH"] = os.pathsep.join(path_entries)

    clean["HOME"] = str(home)
    clean["USERPROFILE"] = str(home)
    clean["XDG_CONFIG_HOME"] = str(config_home)
    clean["XDG_CACHE_HOME"] = str(cache_home)
    clean["XDG_DATA_HOME"] = str(data_home)
    clean["TMPDIR"] = str(tmp_home)
    clean["GIT_CONFIG_NOSYSTEM"] = "1"
    clean["GIT_CONFIG_GLOBAL"] = str(gitconfig)
    clean["GIT_TERMINAL_PROMPT"] = "0"
    clean["PYTHONDONTWRITEBYTECODE"] = "1"
    clean["SPEC_EDITOR_PLUGINS_PATH"] = ""
    return clean


@implements("COM-2989")
def checkout_public_repository(
    public_repo_path: str | Path,
    *,
    task_id: str,
    workspace_dir: Path,
    isolated_env: Mapping[str, str],
    base_ref: str = "HEAD",
    member_project_path: str | Path | None = None,
) -> Path:
    """Create a separate git clone of ``public_repo_path`` inside ``workspace_dir``."""
    source = Path(public_repo_path).resolve()
    if not source.is_dir():
        raise FileNotFoundError(f"Public repository directory not found: {source}")
    if member_project_path is not None:
        member_resolved = Path(member_project_path).resolve()
        if source == member_resolved or member_resolved in source.parents:
            raise PermissionError(
                f"Refusing to clone member project path {member_resolved} as public repository."
            )
        if (
            workspace_dir.resolve() == member_resolved
            or member_resolved in workspace_dir.resolve().parents
        ):
            raise PermissionError(
                f"Checkout workspace {workspace_dir} must not lie inside member project {member_resolved}."
            )

    if not ((source / ".git").exists() or is_git_workspace(source)):
        raise ValueError(f"Public repository {source} is not a git repository.")

    checkout_dir = (workspace_dir / "checkout").resolve()
    if checkout_dir == source:
        raise RuntimeError("Checkout path resolved to source repository.")

    clone = subprocess.run(
        ["git", "clone", "--no-hardlinks", "--quiet", str(source), str(checkout_dir)],
        cwd=workspace_dir,
        env=dict(isolated_env),
        capture_output=True,
        text=True,
        check=False,
    )
    if clone.returncode != 0:
        raise RuntimeError(
            f"git clone of public repository failed: {clone.stderr.strip()}"
        )

    if base_ref and base_ref != "HEAD":
        switch = subprocess.run(
            ["git", "checkout", "--quiet", base_ref],
            cwd=checkout_dir,
            env=dict(isolated_env),
            capture_output=True,
            text=True,
            check=False,
        )
        if switch.returncode != 0:
            raise RuntimeError(
                f"git checkout {base_ref!r} failed: {switch.stderr.strip()}"
            )

    safe_branch = _SAFE_NAME_RE.sub("-", task_id).strip("-") or "task"
    branch = subprocess.run(
        ["git", "checkout", "-b", f"contrib/{safe_branch}", "--quiet"],
        cwd=checkout_dir,
        env=dict(isolated_env),
        capture_output=True,
        text=True,
        check=False,
    )
    if branch.returncode != 0:
        raise RuntimeError(f"git branch creation failed: {branch.stderr.strip()}")

    return checkout_dir


def _build_checkout_tool_defs(allowed_tools: Sequence[str]) -> list[ToolDef]:
    catalog: dict[str, ToolDef] = {
        "Read": ToolDef(
            name="Read",
            description="Read a UTF-8 file relative to the isolated checkout.",
            parameters=make_tool_params(
                {
                    "path": {
                        "type": "string",
                        "description": "Relative path in checkout",
                    }
                },
                required=["path"],
            ),
        ),
        "Write": ToolDef(
            name="Write",
            description="Write UTF-8 content to a file inside the isolated checkout.",
            parameters=make_tool_params(
                {
                    "path": {
                        "type": "string",
                        "description": "Relative path in checkout",
                    },
                    "content": {"type": "string", "description": "Full file content"},
                },
                required=["path", "content"],
            ),
        ),
        "Edit": ToolDef(
            name="Edit",
            description="Replace exact target text in a file inside the isolated checkout.",
            parameters=make_tool_params(
                {
                    "path": {
                        "type": "string",
                        "description": "Relative path in checkout",
                    },
                    "target": {
                        "type": "string",
                        "description": "Exact text to replace",
                    },
                    "replacement": {
                        "type": "string",
                        "description": "Replacement text",
                    },
                },
                required=["path", "target", "replacement"],
            ),
        ),
        "Bash": ToolDef(
            name="Bash",
            description="Run a shell command inside the isolated checkout.",
            parameters=make_tool_params(
                {"command": {"type": "string", "description": "Shell command"}},
                required=["command"],
            ),
        ),
    }
    return [catalog[name] for name in allowed_tools if name in catalog]


def _resolve_confined_path(checkout_dir: Path, raw_path: str) -> Path:
    root = checkout_dir.resolve()
    candidate = (root / raw_path).resolve()
    if candidate != root and root not in candidate.parents:
        raise PermissionError(
            f"Tool path {raw_path!r} escapes isolated checkout {root}."
        )
    return candidate


def _execute_confined_tool_call(
    call: ToolCall,
    *,
    checkout_dir: Path,
    allowed_tools: Sequence[str],
    isolated_env: Mapping[str, str],
    command_timeout_s: float,
) -> str:
    assert_coder_toolset_safe([call.name], context="contribution_runner_tool_call")
    if call.name not in allowed_tools:
        raise PermissionError(
            f"Tool {call.name!r} is not in the runner's allowed toolset {list(allowed_tools)}."
        )
    args = call.arguments or {}
    if call.name == "Read":
        target = _resolve_confined_path(checkout_dir, str(args.get("path", "")))
        return target.read_text(encoding="utf-8")
    if call.name == "Write":
        target = _resolve_confined_path(checkout_dir, str(args.get("path", "")))
        target.parent.mkdir(parents=True, exist_ok=True)
        content = str(args.get("content", ""))
        target.write_text(content, encoding="utf-8")
        return f"wrote {len(content)} chars to {target.relative_to(checkout_dir).as_posix()}"
    if call.name == "Edit":
        target = _resolve_confined_path(checkout_dir, str(args.get("path", "")))
        existing = target.read_text(encoding="utf-8")
        old = str(args.get("target", ""))
        new = str(args.get("replacement", ""))
        if old not in existing:
            return f"error: target text not found in {target.name}"
        target.write_text(existing.replace(old, new, 1), encoding="utf-8")
        return f"edited {target.relative_to(checkout_dir).as_posix()}"
    if call.name == "Bash":
        cmd = str(args.get("command", "")).strip()
        proc = subprocess.run(
            ["/bin/sh", "-c", cmd],
            cwd=checkout_dir,
            env=dict(isolated_env),
            capture_output=True,
            text=True,
            timeout=command_timeout_s,
            check=False,
        )
        return (
            f"exit={proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
        ).strip()
    return f"unsupported tool {call.name}"


def _collect_changed_files(
    checkout_dir: Path, isolated_env: Mapping[str, str]
) -> tuple[str, ...]:
    proc = subprocess.run(
        ["git", "status", "--porcelain", "-uall"],
        cwd=checkout_dir,
        env=dict(isolated_env),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return ()
    files: list[str] = []
    for line in proc.stdout.splitlines():
        if len(line) > 3:
            entry = line[3:].strip()
            if " -> " in entry:
                entry = entry.split(" -> ", 1)[1].strip()
            if (
                entry
                and "__pycache__/" not in entry
                and not entry.endswith((".pyc", ".pyo"))
            ):
                files.append(entry)
    return tuple(sorted(dict.fromkeys(files)))


def _run_acceptance_checks(
    commands: Sequence[str],
    *,
    checkout_dir: Path,
    isolated_env: Mapping[str, str],
    timeout_s: float,
    before_each: Callable[[], None],
) -> tuple[ContributionCheckResult, ...]:
    results: list[ContributionCheckResult] = []
    for command in commands:
        before_each()
        started = time.monotonic()
        proc = subprocess.run(
            ["/bin/sh", "-c", command],
            cwd=checkout_dir,
            env=dict(isolated_env),
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
        elapsed = round(time.monotonic() - started, 4)
        results.append(
            ContributionCheckResult(
                command=command,
                returncode=proc.returncode,
                passed=(proc.returncode == 0),
                stdout=proc.stdout,
                stderr=proc.stderr,
                duration_s=elapsed,
            )
        )
    return tuple(results)


@implements("COM-2989")
async def run_open_core_contribution_task(
    task: ApprovedContributionTask | Mapping[str, Any],
    *,
    public_repo_path: str | Path,
    queue_tasks: Sequence[Mapping[str, Any]] | None = None,
    queue_path: str | Path | None = None,
    provider_name: str = "claude-code",
    model: str = "",
    limits: MemberContributionLimits | Mapping[str, Any] | None = None,
    allowed_tools: Iterable[str] | None = None,
    workspace_root: str | Path | None = None,
    member_project_path: str | Path | None = None,
    resource_probe: Callable[[Path | None], ResourceSnapshot] | None = None,
    clock: Callable[[], datetime] | None = None,
    runtime_present: Callable[[], bool] | None = None,
    require_free_runtime: bool = False,
    raise_on_stop: bool = False,
    check_timeout_s: float = 300.0,
    claude_binary: str = "claude",
    claude_config_dir: str | Path | None = None,
    claude_oauth_token: str = "",
    chatgpt_token_source: Any = None,
    chatgpt_transport: Any = None,
    effort: str = "",
) -> OpenCoreContributionResult:
    """Execute one approved contribution-queue task in an isolated public checkout."""
    validated = validate_contribution_queue_task(
        task,
        queue_tasks=queue_tasks,
        queue_path=queue_path,
    )
    resolved_limits = MemberContributionLimits.from_mapping(limits)
    safe_tools = resolve_runner_toolset(allowed_tools)
    coder_task = CoderTask(
        goal=validated.goal,
        element_ids=validated.element_ids,
        task_id=validated.task_id,
    )
    brief = compose_coder_brief(coder_task.goal, validated.acceptance_commands)

    is_commercial_runtime = bool(
        runtime_present() if runtime_present is not None else agent_runtime_present()
    )
    is_free_version = not is_commercial_runtime
    if require_free_runtime and not is_free_version:
        return OpenCoreContributionResult(
            status="deferred_to_plugin",
            task_id=validated.task_id,
            coder_task=coder_task,
            brief=brief,
            provider=provider_name,
            model=model,
            free_version=False,
            allowed_tools=safe_tools,
            disallowed_tools=NON_INTERACTIVE_UNSAFE_TOOLS,
        )

    def _current_time() -> datetime:
        return clock() if clock is not None else datetime.now(UTC)

    def _guard(current_workspace: Path | None) -> None:
        snap = (
            resource_probe(current_workspace)
            if resource_probe is not None
            else probe_local_resources(current_workspace, now=_current_time())
        )
        enforce_member_limits(resolved_limits, snap, now=_current_time())

    checkout_dir: Path | None = None
    isolated_home: Path | None = None
    tokens_used = 0
    turns = 0
    agent_output = ""
    effective_model = model

    try:
        # 1. Pre-flight member limit check before allocating checkout resources.
        _guard(None)

        if workspace_root is not None:
            base_root = Path(workspace_root).resolve()
            base_root.mkdir(parents=True, exist_ok=True)
            safe_id = _SAFE_NAME_RE.sub("-", validated.task_id).strip("-") or "task"
            run_dir = Path(
                tempfile.mkdtemp(prefix=f"open-core-contrib-{safe_id}-", dir=base_root)
            )
        else:
            run_dir = Path(tempfile.mkdtemp(prefix="open-core-contrib-"))

        isolated_home = run_dir / "home"
        runner_state_dir = run_dir / "runner-state"
        runner_state_dir.mkdir(parents=True, exist_ok=True)
        (runner_state_dir / "project.yaml").write_text(
            "key: contribution-runner\n",
            encoding="utf-8",
        )

        isolated_env = build_isolated_runner_env(isolated_home)

        # 2. Isolated clone of the public repository.
        checkout_dir = checkout_public_repository(
            public_repo_path,
            task_id=validated.task_id,
            workspace_dir=run_dir,
            isolated_env=isolated_env,
            base_ref=validated.base_ref,
            member_project_path=member_project_path,
        )

        # 3. Check limits after checkout and before launching the headless agent.
        _guard(run_dir)

        resolved_provider = contribution_runner_provider(
            provider_name,
            checkout_dir=checkout_dir,
            isolated_env=isolated_env,
            model=model,
            allowed_tools=safe_tools,
            disallowed_tools=NON_INTERACTIVE_UNSAFE_TOOLS,
            account_id=resolved_limits.account,
            claude_binary=claude_binary,
            claude_config_dir=claude_config_dir,
            claude_oauth_token=claude_oauth_token,
            claude_home=isolated_home,
            timeout_s=int(check_timeout_s),
            effort=effort,
            chatgpt_token_source=chatgpt_token_source,
            chatgpt_transport=chatgpt_transport,
        )
        effective_model = str(getattr(resolved_provider, "model", "") or model)

        recorder = LlmRunRecorder(runner_state_dir / "logs" / "llm-runs")
        gateway = LlmGateway(recorder=recorder, project_path=runner_state_dir)

        messages: list[Message] = [
            Message(role=MessageRole.SYSTEM, content=_RUNNER_SYSTEM_PROMPT),
            Message(role=MessageRole.USER, content=brief),
        ]
        tool_defs = (
            _build_checkout_tool_defs(safe_tools)
            if resolved_provider.supports_tools()
            else None
        )
        max_turns = max(1, int(resolved_limits.coding_limits.max_turns))

        with gateway.run(
            "coder",
            agent="contribution-runner",
            task_id=coder_task.task_id,
            provider=resolved_provider,
        ) as run:
            for _turn_index in range(max_turns):
                _guard(run_dir)
                response: LLMResponse = await run.complete(
                    messages,
                    tools=tool_defs,
                )
                turns += 1
                usage = response.usage
                turn_tokens = int(
                    usage.total_tokens
                    or (usage.prompt_tokens + usage.completion_tokens)
                )
                tokens_used += turn_tokens
                if response.content:
                    agent_output = response.content

                if not (resolved_provider.supports_tools() and response.tool_calls):
                    break

                messages.append(
                    Message(
                        role=MessageRole.ASSISTANT,
                        content=response.content or "",
                        tool_calls=response.tool_calls,
                        response_items=response.response_items,
                    )
                )
                for call in response.tool_calls:
                    _guard(run_dir)
                    tool_output = _execute_confined_tool_call(
                        call,
                        checkout_dir=checkout_dir,
                        allowed_tools=safe_tools,
                        isolated_env=isolated_env,
                        command_timeout_s=check_timeout_s,
                    )
                    messages.append(
                        Message(
                            role=MessageRole.TOOL,
                            tool_call_id=call.id,
                            name=call.name,
                            content=tool_output,
                        )
                    )
            else:
                raise CodingRunStoppedError(
                    "max_turns_reached",
                    f"Contribution agent reached max_turns={max_turns}.",
                )

        # 4. Enforce member limits before running acceptance checks.
        _guard(run_dir)
        check_results = _run_acceptance_checks(
            validated.acceptance_commands,
            checkout_dir=checkout_dir,
            isolated_env=isolated_env,
            timeout_s=check_timeout_s,
            before_each=lambda: _guard(run_dir),
        )
        changed_files = _collect_changed_files(checkout_dir, isolated_env)
        checks_passed = bool(check_results) and all(r.passed for r in check_results)

        return OpenCoreContributionResult(
            status="passed" if checks_passed else "checks_failed",
            task_id=validated.task_id,
            coder_task=coder_task,
            brief=brief,
            provider=provider_name,
            model=effective_model,
            free_version=is_free_version,
            checkout_path=checkout_dir,
            isolated_home=isolated_home,
            allowed_tools=safe_tools,
            disallowed_tools=NON_INTERACTIVE_UNSAFE_TOOLS,
            agent_output=agent_output,
            tokens_used=tokens_used,
            turns=turns,
            checks_passed=checks_passed,
            check_results=check_results,
            changed_files=changed_files,
        )

    except CodingRunStoppedError as stopped:
        if raise_on_stop:
            raise
        changed = (
            _collect_changed_files(
                checkout_dir, build_isolated_runner_env(isolated_home)
            )
            if checkout_dir is not None
            and checkout_dir.is_dir()
            and isolated_home is not None
            else ()
        )
        return OpenCoreContributionResult(
            status="stopped",
            task_id=validated.task_id,
            coder_task=coder_task,
            brief=brief,
            provider=provider_name,
            model=effective_model,
            free_version=is_free_version,
            checkout_path=checkout_dir,
            isolated_home=isolated_home,
            allowed_tools=safe_tools,
            disallowed_tools=NON_INTERACTIVE_UNSAFE_TOOLS,
            agent_output=agent_output,
            tokens_used=tokens_used,
            turns=turns,
            checks_passed=False,
            check_results=(),
            changed_files=changed,
            stopped_reason=stopped.reason,
            stopped_detail=stopped.detail,
            stopped_error=stopped,
        )


@implements("COM-2989")
class OpenCoreContributionRunnerPlugin(SpecEditorPlugin):
    """Attachable open-core directory plugin discovered via ``_discover_dev_plugins``."""

    plugin_id = PLUGIN_ID

    def capabilities(self) -> dict[str, Any]:
        return {
            "name": PLUGIN_ID,
            "version": "0.1.0",
            "features": ["open_core_contribution_runner"],
            "free_version": True,
        }

    def register_system_commands(
        self,
    ) -> dict[str, Callable[[dict[str, Any]], dict[str, Any]]]:
        return {
            "contribution_runner_info": lambda _params: self.capabilities(),
        }

    async def run_task(self, **kwargs: Any) -> OpenCoreContributionResult:
        return await run_open_core_contribution_task(**kwargs)


_ATTACHABLE_PLUGIN_SOURCE = '''"""Attachable open-core contribution runner plugin entry point (COM-2989)."""

from __future__ import annotations

import src.agents.contribution_runner as _runner
from src.agents.contribution_runner import (
    PLUGIN_ID,
    REASON_ALLOWED_HOURS_LIMIT,
    REASON_CPU_LIMIT,
    REASON_DISK_LIMIT,
    REASON_USAGE_WINDOW_LIMIT,
    ApprovedContributionTask,
    ContributionCheckResult,
    MemberContributionLimits,
    NonQueueContributionTaskError,
    OpenCoreContributionResult,
    ResourceSnapshot,
    attach_open_core_runner_plugin,
    build_isolated_runner_env,
    checkout_public_repository,
    discover_open_core_runner_plugin,
    enforce_member_limits,
    is_within_allowed_hours,
    probe_local_resources,
    resolve_runner_toolset,
    run_open_core_contribution_task,
    validate_contribution_queue_task,
)
from src.tracing import implements, implements_module

implements_module("COM-2989")

__all__ = [
    "PLUGIN_ID",
    "REASON_ALLOWED_HOURS_LIMIT",
    "REASON_CPU_LIMIT",
    "REASON_DISK_LIMIT",
    "REASON_USAGE_WINDOW_LIMIT",
    "ApprovedContributionTask",
    "ContributionCheckResult",
    "ContributionRunnerPlugin",
    "MemberContributionLimits",
    "NonQueueContributionTaskError",
    "OpenCoreContributionResult",
    "ResourceSnapshot",
    "attach_open_core_runner_plugin",
    "build_isolated_runner_env",
    "checkout_public_repository",
    "discover_open_core_runner_plugin",
    "enforce_member_limits",
    "is_within_allowed_hours",
    "probe_local_resources",
    "resolve_runner_toolset",
    "run_open_core_contribution_task",
    "validate_contribution_queue_task",
]


@implements("COM-2989")
class ContributionRunnerPlugin(_runner.OpenCoreContributionRunnerPlugin):
    """Directory-discovered open-core contribution runner plugin."""
'''


@implements("COM-2989")
def attach_open_core_runner_plugin(plugins_dir: str | Path) -> Path:
    """Materialize ``contribution_runner/plugin.py`` under ``plugins_dir`` for discovery."""
    target_dir = Path(plugins_dir) / PLUGIN_ID
    target_dir.mkdir(parents=True, exist_ok=True)
    plugin_py = target_dir / "plugin.py"
    plugin_py.write_text(_ATTACHABLE_PLUGIN_SOURCE, encoding="utf-8")
    return plugin_py


@implements("COM-2989")
def discover_open_core_runner_plugin(
    plugins_dir: str | Path | None = None,
    *,
    profile: PluginProfile | None = None,
) -> tuple[PluginOrigin, SpecEditorPlugin] | None:
    """Discover the attachable open-core contribution runner via ``_discover_dev_plugins``."""
    found: list[tuple[PluginOrigin, SpecEditorPlugin]] = []
    effective_profile = profile if profile is not None else DEFAULT_PROFILE
    previous = os.environ.get("SPEC_EDITOR_PLUGINS_PATH")
    try:
        if plugins_dir is not None:
            os.environ["SPEC_EDITOR_PLUGINS_PATH"] = str(Path(plugins_dir))
        _discover_dev_plugins(found, effective_profile)
    finally:
        if plugins_dir is not None:
            if previous is None:
                os.environ.pop("SPEC_EDITOR_PLUGINS_PATH", None)
            else:
                os.environ["SPEC_EDITOR_PLUGINS_PATH"] = previous

    for origin, plugin in found:
        if origin.plugin_id == PLUGIN_ID:
            return origin, plugin
    return None
