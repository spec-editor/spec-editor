"""Ignore rules for generated project state and private local configuration.

Add new server or pipeline output paths here so init excludes them from Git.


"""

from __future__ import annotations

from pathlib import Path

from src.tracing import implements, implements_module

implements_module("COM-2257", "COM-2864", "COM-3152")


DOT_SPEC_EDITOR_DIR = ".spec-editor"


@implements("COM-3152")
def project_runtime_dir(project_path: str | Path) -> Path:
    """Return the project's runtime directory under ``.spec-editor/runtime``.

    Falls back to legacy top-level ``<project>/runtime`` when it exists
    and ``.spec-editor/runtime`` does not yet exist.
    """
    root = Path(project_path)
    consolidated = root / DOT_SPEC_EDITOR_DIR / "runtime"
    legacy = root / "runtime"
    if not consolidated.exists() and legacy.is_dir():
        return legacy
    return consolidated


@implements("COM-3152")
def project_logs_dir(project_path: str | Path) -> Path:
    """Return the project's logs directory under ``.spec-editor/logs``.

    Falls back to legacy top-level ``<project>/logs`` when it exists
    and neither ``.spec-editor/logs`` nor ``.spec-editor/runtime`` exists.
    """
    root = Path(project_path)
    consolidated = root / DOT_SPEC_EDITOR_DIR / "logs"
    consolidated_runtime = root / DOT_SPEC_EDITOR_DIR / "runtime"
    legacy = root / "logs"
    if (
        not consolidated.exists()
        and not consolidated_runtime.exists()
        and legacy.is_dir()
    ):
        return legacy
    return consolidated


@implements("COM-3152")
def project_cache_dir(project_path: str | Path) -> Path:
    """Return the project's cache directory under ``.spec-editor/cache``."""
    return Path(project_path) / DOT_SPEC_EDITOR_DIR / "cache"


PROJECT_OWN_PATHS: frozenset[str] = frozenset(
    {
        "aspects",
        "skills",
        "config",
        "journal",
        "runtime",
        "logs",
        "sources_raw",
        ".spec-editor",
        "project.yaml",
        "methodology.yaml",
        "agents.yaml",
        "agents.composed.yaml",
        "local.yaml",
        ".env",
        ".gitignore",
    }
)


PIPELINE_RUNTIME_STATE_FILES: tuple[str, ...] = (
    "agents.composed.yaml",
    "agents.composed.yaml.lock",
    "questions.jsonl.lock",
    "questions.jsonl.*.tmp",
    ".owner_push.json.lock",
)


PROJECT_RUNTIME_PATHS: tuple[str, ...] = (
    ".env",
    "local.yaml",
    "runtime/",
    "logs/",
    ".spec-editor/",
    "__pycache__/",
    "/journal/",
    ".blue-revisions/",
    "delivery/",
    "tasks/",
    "questions.jsonl",
    "questions.counter",
    "questions.counter.tmp",
    "questions.archive.jsonl",
    "questions.sqlite",
    "questions.sqlite-*",
    "questions.premigration/",
    "duty_classes.json",
    "provider_outages.json",
    "standing_decisions.jsonl",
    *PIPELINE_RUNTIME_STATE_FILES,
)
