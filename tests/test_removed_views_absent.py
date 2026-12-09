"""Removed views stay removed."""

import re
from pathlib import Path

import pytest

from src.tracing import implements_module, verifies

implements_module(
    "COM-669",
    "SCR-014",
    "COM-608",
    note="exercise the plugin shipped in the public snapshot.",
)


ROOT = Path(__file__).resolve().parent.parent
REMOVED_IDS = ("agents", "runs", "prompts", "pipeline", "incident", "beforeafter")
PLUGIN_SRC = ROOT / "plugins" / "atlas" / "src" / "plugin"
BUNDLE_DIR = ROOT / "packages" / "frontend" / "out"
SHELL_SRC = ROOT / "packages" / "frontend" / "src"

REMOVED_COMPONENTS = (
    "AgentsView",
    "RunsView",
    "PromptsView",
    "PipelineView",
    "IncidentView",
    "BeforeAfterView",
    "OrgGraph",
    "AgentInspector",
    "RunTaskForm",
)
WORKER_ENGINE_TESTIDS = (
    "start-worker",
    "stop-worker",
    "worker-controls",
    "engine-controls",
    "run-task-form",
    "org-graph",
)


def _files(root: Path, suffixes: tuple[str, ...]):
    return [
        p
        for p in root.rglob("*")
        if p.is_file() and p.suffix in suffixes and "__tests__" not in p.parts
    ]


def _mounted_sources(root: Path, *entries: str):
    """Follow the UI entry points; unregistered view files are not mounted."""
    pending = [root / entry for entry in entries]
    seen = set()
    while pending:
        path = pending.pop()
        if path in seen or not path.is_file():
            continue
        seen.add(path)
        yield path
        for spec in re.findall(
            r"""(?:from\s*|import\s*(?:\(\s*)?)["']([^"']+)["']""", path.read_text()
        ):
            if spec.startswith("@/"):
                base = root / spec[2:]
            elif spec.startswith("."):
                base = path.parent / spec
            else:
                continue
            candidates = [
                base,
                *(Path(str(base) + ext) for ext in (".ts", ".tsx")),
                base / "index.ts",
                base / "index.tsx",
            ]
            pending.extend(
                p.resolve()
                for p in candidates
                if p.suffix in (".ts", ".tsx") and p.is_file()
            )


def test_plugin_registers_none_of_the_removed_view_ids():
    index = (PLUGIN_SRC / "index.tsx").read_text()
    registered = set(re.findall(r"""\bid:\s*["']([\w-]+)["']""", index))
    assert registered, "plugin registers nothing — parse is broken"
    assert not registered & set(REMOVED_IDS)
    assert not re.search(
        r"registerViewTools\(\s*[\"'](" + "|".join(REMOVED_IDS) + r")[\"']", index
    )


@verifies("REQ-501", note="name the absent export, including partial builds.")
def test_built_bundle_has_no_removed_components():
    if not (BUNDLE_DIR / "index.html").is_file():
        pytest.skip(
            f"missing {BUNDLE_DIR / 'index.html'}; run npm run export in packages/frontend"
        )
    js = _files(BUNDLE_DIR, (".js", ".html"))
    assert js
    text = "\n".join(p.read_text(errors="ignore") for p in js)
    found = [name for name in REMOVED_COMPONENTS if re.search(rf"\b{name}\b", text)]
    assert not found, found


def test_ui_has_no_worker_or_engine_controls():
    if BUNDLE_DIR.is_dir():
        text = "\n".join(
            p.read_text(errors="ignore") for p in _files(BUNDLE_DIR, (".js", ".html"))
        )
        found = [t for t in WORKER_ENGINE_TESTIDS if t in text]
        assert not found, found
    # SCR-014 governs mounted views, reached from the plugin and shell entries.
    sources = [
        *_mounted_sources(PLUGIN_SRC, "index.tsx"),
        *_mounted_sources(SHELL_SRC, "pages/_app.tsx", "pages/index.tsx"),
    ]
    assert sources
    for p in sources:
        if p.name == "WorkerChip.tsx":
            continue
        assert "<WorkerChip" not in p.read_text(), p
