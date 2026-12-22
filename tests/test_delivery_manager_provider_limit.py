"""COM-089 AC-1 under the root test suite — a provider-limited task is
re-issued to an allowed alternative model on the same attempt, and waits for
the reset only when there is none.

The delivery manager is an optional extension; it is reached through
:func:`plugin_symbol`, so a checkout without the extension skips these tests
instead of failing collection.


"""

from __future__ import annotations

import importlib.util
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

import src.tracing as tracing
from src.agents.registry import AgentRegistry
from src.config._data_path import data_path
from src.extensions.symbols import PluginUnavailableError, plugin_symbol
from src.journal import reset_journal_cache
from src.journal.reader import JournalReader
from src.providers.base import LLMProvider
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus
from src.tracing import implements_module, verifies
from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH
from tests.needs_plugin import NEEDS_PLUGIN

implements_module("COM-089")


#: The CLI text of SRC-BUG-048, classified as ``provider_limited``.
SESSION_LIMIT_MESSAGE = "You've hit your session limit · resets 9:10pm (Europe/Moscow)"

#: The account pool (``local.yaml``): the limited route, a second model of
#: the same provider and a model of another provider.
POOL = """
llm:
  models:
    - account_id: other-provider
      provider: opencode
      model: deepseek-chat
    - account_id: primary
      provider: claude-code
      model: sonnet
    - account_id: same-provider-alt
      provider: claude-code
      model: opus
"""


def registry_yaml(*, alternatives_for: str = "coding") -> str:
    """The ``llm.models`` registry; ``alternatives_for`` is the role both
    alternatives are allowed for."""
    return f"""
version: 1
providers:
  claude-code: {{}}
  opencode: {{}}
models:
  - id: primary
    provider: claude-code
    model: sonnet
    price: {{input_per_m: 1.50, output_per_m: 7.50, cache_read_per_m: 0.03, cache_write_per_m: 0.4}}
    efforts: {{medium: 1.0}}
    allowed_roles: [coding]
    vision: true
    max_cost_usd: 2.00
  - id: same-provider-alt
    provider: claude-code
    model: opus
    price: {{input_per_m: 3.00, output_per_m: 15.00, cache_read_per_m: 0.03, cache_write_per_m: 0.4}}
    efforts: {{medium: 1.0}}
    allowed_roles: [{alternatives_for}]
    vision: true
    max_cost_usd: 2.00
  - id: other-provider
    provider: opencode
    model: deepseek-chat
    price: {{input_per_m: 0.30, output_per_m: 1.50, cache_read_per_m: 0.03, cache_write_per_m: 0.4}}
    efforts: {{medium: 1.0}}
    allowed_roles: [{alternatives_for}]
    vision: true
    max_cost_usd: 0.50
"""


def symbol(module: str, name: str):
    try:
        return plugin_symbol(module, name)
    except PluginUnavailableError:
        pytest.skip(NEEDS_PLUGIN)


class RaisingProvider(LLMProvider):
    """A provider limit must never reach an LLM."""

    async def complete(
        self, messages, tools=None, temperature: float = 0.7, max_tokens: int = 4096
    ):
        raise AssertionError("LLM should not have been called on this path")

    def supports_tools(self) -> bool:
        return False


@pytest.fixture(autouse=True)
def _clean_journal_cache():
    reset_journal_cache()
    yield
    reset_journal_cache()


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    shutil.copy(SAMPLE_METHODOLOGY_PATH, tmp_path / "methodology.yaml")
    # Storage op events and the journal need a bound, keyed project (COM-1371).
    (tmp_path / "project.yaml").write_text("key: tst\n", encoding="utf-8")
    monkeypatch.setattr(tracing, "_process_project", tmp_path.resolve())
    return tmp_path


@pytest.fixture
def storage(project: Path) -> FilesystemStorage:
    return FilesystemStorage(project)


@pytest.fixture
def queue(project: Path):
    return symbol("task_queue", "FileTaskQueue")(f"file://{project / 'tasks'}")


@pytest.fixture
def manager(project: Path, storage: FilesystemStorage, queue):
    gate_service = symbol("gates.service", "GateService")
    return symbol("delivery.manager", "ProjectManager")(
        project,
        storage,
        gates=gate_service(project, storage),
        registry=AgentRegistry.load(project),
        queue=queue,
        provider_factory=lambda role: RaisingProvider(),
        attempts_coding=3,
    )


@pytest.fixture
def plan_id(project: Path, storage: FilesystemStorage) -> str:
    """One requirement with one active plan holding a single WBS task."""
    storage.write_element(
        Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="A requirement",
            status=ElementStatus.REVIEWED,
            attributes={
                "acceptance": [
                    {
                        "id": "AC-1",
                        "kind": "deterministic",
                        "command": "true",
                        "expected": "exits 0",
                    }
                ]
            },
        ),
        dedupe_by_title=False,
    )
    gate_service = symbol("gates.service", "GateService")
    plan = symbol("delivery.plans", "create_plan")(
        project,
        storage,
        gate_service(project, storage),
        AgentRegistry.load(project),
        element_ids=["MOD-001"],
        tasks=[
            {
                "id": "T1",
                "goal": "Implement it",
                "skills": ["coding_agent"],
                "depends_on": [],
                "acceptance": ["MOD-001#AC-1"],
                "ac_ref": "MOD-001#AC-1",
                "path": "methodology.yaml",
                "what_to_change": "Reroute on provider_limited",
                "code_target": "select_alternative_route",
            }
        ],
    )
    gates = gate_service(project, storage)
    request = gates.status("plan", "MOD-001")
    if request is not None and request.decision == "pending":
        gates.decide(
            "plan", "MOD-001", "approved", by="human:owner", via_inbox_answer=True
        )
    return plan.plan_id


def write_registry(project: Path, *, models: str | None = None) -> None:
    (project / "local.yaml").write_text(POOL, encoding="utf-8")
    registry_file = project / "config" / "llm.models.yaml"
    registry_file.parent.mkdir(parents=True, exist_ok=True)
    registry_file.write_text(models or registry_yaml(), encoding="utf-8")


def failed_payload(plan_id: str, *, attempt: int = 1, model: str = "sonnet") -> dict:
    return {
        "action": "task_failed",
        "reason": "failure_analysis",
        "plan_id": plan_id,
        "task_id": "T1",
        "role": "coding",
        "element_ids": ["MOD-001"],
        "attempt": attempt,
        "error": SESSION_LIMIT_MESSAGE,
        "provider": "claude-code",
        "model": model,
    }


def events(project: Path, kind: str) -> list[dict]:
    return [e.payload for e in JournalReader(project).iter_events(kinds=[kind])]


def pause_for(project: Path, role: str):
    return symbol("delivery.manager", "provider_pause_for")(project, role)


async def test_reroute_reissues_to_an_allowed_alternative_on_the_same_attempt(
    project, storage, queue, manager, plan_id
):
    write_registry(project)

    outcome = await manager.handle(failed_payload(plan_id, attempt=2))

    assert outcome.action == "provider_rerouted"
    assert pause_for(project, "coding") is None
    pending = await queue.pending("coding")
    assert [(t.payload["model"], t.payload["attempt"]) for t in pending] == [
        ("opus", 2)
    ]
    assert storage.read_element("MOD-001").status is ElementStatus.REVIEWED
    rerouted = events(project, "provider/rerouted")
    assert len(rerouted) == 1
    assert (rerouted[0]["from_model"], rerouted[0]["to_model"]) == ("sonnet", "opus")
    assert rerouted[0]["reason"] == "session_limit"


async def test_reroute_without_an_alternative_waits_for_the_reset(
    project, storage, queue, manager, plan_id
):
    write_registry(project, models=registry_yaml(alternatives_for="analyst"))

    outcome = await manager.handle(failed_payload(plan_id, attempt=3))

    assert outcome.action == "provider_limited"
    assert not events(project, "provider/rerouted")
    pause = pause_for(project, "coding")
    assert pause is not None
    assert (pause.provider, pause.model) == ("claude-code", "sonnet")
    assert await queue.pending("coding") == []
    assert storage.read_element("MOD-001").status is ElementStatus.REVIEWED

    await manager.resume_elapsed_pauses(datetime.now(UTC) + timedelta(days=2))
    assert [t.payload["attempt"] for t in await queue.pending("coding")] == [3]


#: This file inside the audited tree; the audit must keep accepting it here.
AUDITED = "tests/test_delivery_manager_provider_limit.py"


@pytest.fixture
def audit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    """Run the public tree audit on a tree of this file and the planted files.

    Returns ``(exit code, printed report)``.
    """
    script = Path(__file__).resolve().parent.parent / "scripts/check_public_tree.py"
    spec = importlib.util.spec_from_file_location("check_public_tree", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "ROOT", tmp_path)
    monkeypatch.setattr(module, "git", lambda *args: "")
    # The scratch tree ships no translated artefacts.
    monkeypatch.setattr(module, "translation_findings", lambda: [])
    monkeypatch.setattr(module, "check_translation_completeness", lambda: [])
    monkeypatch.setattr("sys.argv", [str(script)])

    def run(**planted: str) -> tuple[int, str]:
        files = {AUDITED: Path(__file__).read_text(encoding="utf-8"), **planted}
        for rel, text in files.items():
            (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / rel).write_text(text, encoding="utf-8")
        return module.main(), capsys.readouterr().out

    return run


@verifies("COM-385", note="this core test stays in tests/ without a finding.")
def test_public_tree_audit_accepts_this_core_test(audit):
    code, report = audit(**{"src/core.py": "import json\n"})
    assert code == 0, report
    assert AUDITED not in report


@verifies("COM-385", note="a plugin path back in the docstring fails the audit.")
def test_public_tree_audit_rejects_a_plugin_path_in_the_docstring(audit):
    text = Path(__file__).read_text(encoding="utf-8")
    path = "/".join(("plugins", "cycle", "tests"))
    code, report = audit(**{AUDITED: text.replace('"""', f'"""{path} ', 1)})
    assert code == 1
    assert [line for line in report.splitlines() if AUDITED in line] == [
        f"  {'names a private plugin (1 line(s))':48s} {AUDITED}"
    ]


@pytest.mark.parametrize(
    "name",
    [
        "Auto" + "nomic",
        "spec-editor Auto" + "nomic",
        "P" + "ro",
        "spec-editor-p" + "ro",
    ],
)
@pytest.mark.parametrize(
    "rel", [AUDITED, "src/cli/help.py", "docs/guide.md", "config/ui-presentation.json"]
)
@verifies("COM-385", note="every plugin name is printed with file and line.")
def test_public_tree_audit_bans_every_plugin_name(audit, rel, name):
    code, report = audit(**{rel: f'"ok"\n"Needs {name} here"\n'})
    assert code == 1
    assert f"{'banned plugin name':48s} {rel}:2\n" in report


@pytest.mark.parametrize(
    ("source", "kind", "indicator"),
    [
        ("import docker\n", "execution data", "import docker"),
        ("from x import incident_log\n", "execution data", "incident_log"),
        ("import celery\n", "task queue", "import celery"),
        ("from x import y\n\ny.deploy_release()\n", "deploy", "deploy_release("),
        ("from x import account_pool\n", "account pool", "account_pool"),
    ],
)
@verifies("COM-385", note="a misplaced src/ module is printed with its indicator.")
def test_public_tree_audit_rejects_a_plugin_module_in_src(
    audit, source, kind, indicator
):
    code, report = audit(**{"src/innocent_name.py": source})
    assert code == 1
    [line] = [ln for ln in report.splitlines() if "src/innocent_name.py" in ln]
    assert f"plugin logic in public tree: {kind}" in line
    assert repr(indicator) in line
