"""Ignore rules for generated project state and private local configuration.

Add new server or pipeline output paths here so init excludes them from Git.


"""

from src.tracing import implements_module

implements_module("COM-2257", "COM-2864")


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
