"""COM-162: an agent-role launch really passes ``--mcp-config``, and says so
in the journal.

Verified by execution, as the requirement demands: a fake ``claude``
records the argv it was invoked with (``tests/integration/conftest.py``),
and every assertion here is made on what the CLI actually received — not
on what the provider's source looks like. Reading the code is what let
``ClaudeCodeProvider(model=…, role=…)`` without ``project_path`` pass
review while live runs went out as ``--tools "" --strict-mcp-config``
(SRC-BUG-074).

What the check covers, for the analyst, the project manager and the
tester alike:

- the launched argv carries ``--mcp-config`` for the local endpoint
  ``http://127.0.0.1:8088/mcp`` and the shared read-only allowlist,
  instead of ``--tools ""``;
- :func:`test_readonly_allowlist_in_argv` — the allowlist the CLI really
  got holds only reading tools, no create/update/delete/deprecate
  (COM-153, the deterministic replacement for a judge reading the
  allowlist constant);
- :func:`test_mcp_access_resolved_logged` — exactly one
  ``mcp/access_resolved`` event per agent-role run lands in *the
  project's* journal, carrying role, available, url and tool_count;
  a run whose server does not answer launches nothing and journals one
  ``mcp/connect_failure`` instead (COM-152);
- :func:`check_wiring` — the acceptance check both halves add up to —
  fails when the provider is built without ``project_path``, which is the
  defect this requirement exists for;
- the system prompt that goes out differs with the access: the block
  naming the model's tools with MCP, the "model is NOT reachable" note
  for a launch given an unavailable access (COM-163).



"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.agents.role_alias import fold_role
from src.config.project_registry import registry_home
from src.dispatcher import resolve_engine_url
from src.journal.context import run_context
from src.journal.reader import JournalReader
from src.providers.base import Message, MessageRole
from src.providers.claude_code_provider import ClaudeCodeProvider
from src.providers.mcp_access import (
    ANALYSIS_SELF_CHECK_TOOLS,
    ANALYST_CODE_TOOLS,
    MCP_ACCESS_RESOLVED_KIND,
    MCP_CONNECT_FAILURE_KIND,
    MCP_SERVER_NAME,
    MODEL_CHECK_PROMPT,
    NO_MODEL_TOOLS_PROMPT,
    READ_ONLY_TOOLS,
    McpAccess,
    McpAccessError,
    McpUnreachableError,
    mcp_task_scope,
)
from src.tracing import implements_module
from tests.integration.conftest import CliRecorder
from tests.registry_stub import register_engine

implements_module("COM-162", "COM-153")


#: The roles this requirement names: analysis, management, testing.
AGENT_ROLES = ["analyst", "project-manager", "tester"]


def _expected_allowed_tools(role: str) -> tuple[str, ...]:
    """The model allowlist ``role`` should get (COM-442 widens it for the
    analyst with the spec-editor code-search tools, SRC-068 with the
    analysis self-check)."""
    if role == "analyst":
        return (*READ_ONLY_TOOLS, *ANALYST_CODE_TOOLS, *ANALYSIS_SELF_CHECK_TOOLS)
    return READ_ONLY_TOOLS


def _expected_extra_tools(role: str) -> tuple[str, ...]:
    """Non-model CLI tools ``role`` should get on top (COM-442: analyst's
    own ``Read``)."""
    if role == "analyst":
        return ("Read",)
    return ()


#: The endpoint every role must be pointed at (COM-162).
MCP_URL = "http://127.0.0.1:48088/mcp"

#: Substrings that mark a tool as writing to the model — none of them may
#: appear in the allowlist the CLI is really launched with (COM-153).
WRITE_TOOL_MARKERS = ("create", "update", "delete", "deprecate", "restore", "append")

#: How a role assembles its system prompt: own brief, the shared
#: model-check block, own response schema.
ROLE_SYSTEM_PROMPT = "\n\n".join(
    ("You are an agent on the team.", MODEL_CHECK_PROMPT, "Respond with JSON ONLY.")
)


async def run_role(
    role: str,
    *,
    project_path: Path | None,
    model: str = "sonnet",
    mcp_access: McpAccess | None = None,
) -> None:
    """Launch one agent-role call exactly as a role provider would.

    ``project_path=None`` is the defect shape — a role provider built
    without the project (``ClaudeCodeProvider(model=…, role=…)``).
    """
    provider = ClaudeCodeProvider(
        model=model, role=role, project_path=project_path, mcp_access=mcp_access
    )
    await provider.complete(
        [
            Message(role=MessageRole.SYSTEM, content=ROLE_SYSTEM_PROMPT),
            Message(role=MessageRole.USER, content="Analyse SRC-BUG-074."),
        ]
    )


def access_events(project: Path) -> list[dict]:
    """The ``mcp/access_resolved`` payloads in the project's journal."""
    return [
        event.payload
        for event in JournalReader(project).iter_events(
            kinds=[MCP_ACCESS_RESOLVED_KIND]
        )
    ]


def check_wiring(recorder: CliRecorder, project: Path, *, role: str) -> None:
    """The COM-162 acceptance check over one recorded agent-role run.

    Both halves of the requirement, in the order they fail in practice:
    the CLI was launched against spec-editor's MCP endpoint, and the
    resolution was written down once in the project's journal. A provider
    built without ``project_path`` passes neither half completely — see
    :func:`test_check_fails_without_project_path`.
    """
    argv = recorder.argv()
    assert "--mcp-config" in argv, f"launched without --mcp-config: {argv}"
    server = recorder.mcp_config()["mcpServers"][MCP_SERVER_NAME]
    assert server["url"] == MCP_URL
    assert "--tools" not in argv, "the role was launched with every tool disabled"

    events = access_events(project)
    assert len(events) == 1, f"expected one {MCP_ACCESS_RESOLVED_KIND}, got {events}"
    assert events[0]["role"] == fold_role(role)
    assert events[0]["available"] is True
    assert events[0]["url"] == MCP_URL
    assert events[0]["tool_count"] == len(_expected_allowed_tools(role)) + len(
        _expected_extra_tools(role)
    )


@pytest.fixture(autouse=True)
def _no_ambient_project(monkeypatch: pytest.MonkeyPatch) -> None:
    """No ambient project for the journal to fall back on.

    ``src.journal.context.emit`` resolves ``SPEC_EDITOR_PROJECT`` when no
    path is passed, which would hide a provider built without one.
    """
    monkeypatch.delenv("SPEC_EDITOR_PROJECT", raising=False)
    monkeypatch.delenv("SPEC_EDITOR_JOURNAL", raising=False)


def _register_journaled(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, key: str, path: Path
) -> Path:
    """A registered project whose journal accepts events: a valid key on disk."""
    register_engine(monkeypatch, tmp_path, key, path)
    (path / "project.yaml").write_text(f"key: {key}\n", encoding="utf-8")
    return path


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The project under launch; its journal is read back by these tests."""
    return _register_journaled(monkeypatch, tmp_path, "prj", tmp_path / "proj")


@pytest.fixture
def project_for_role(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A fresh project directory per role, for the tests that loop roles.

    Each role's journal has to be read on its own — one shared directory
    would let one role's ``mcp/access_resolved`` event stand in for
    another's.
    """

    def make(role: str) -> Path:
        return _register_journaled(
            monkeypatch, tmp_path, f"prj-{role}", tmp_path / f"proj-{role}"
        )

    return make


# ──────────────────────────────────────────────────────────────────
# The argv the CLI was really launched with
# ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("role", AGENT_ROLES)
async def test_role_launch_carries_the_local_mcp_endpoint(
    role: str, fake_claude: CliRecorder, project: Path, mcp_transports
) -> None:
    mcp_transports(up=True)

    await run_role(role, project_path=project)

    check_wiring(fake_claude, project, role=role)


@pytest.mark.parametrize("role", AGENT_ROLES)
async def test_registry_headers_record_without_engine_url_reaches_cli(
    role: str, fake_claude: CliRecorder, tmp_path: Path, monkeypatch
) -> None:
    """COM-1369: the launched CLI receives the resolver URL and all four headers."""
    project = register_engine(monkeypatch, tmp_path, "prj", tmp_path / "proj")
    (project / "project.yaml").write_text("key: prj\n", encoding="utf-8")
    record = {"path": str(project), "home": False}
    registry = registry_home() / "projects.json"
    registry.write_text(json.dumps({"prj": record}))
    monkeypatch.setenv("SPEC_EDITOR_CONTROL_PORT", "49123")
    expected_url = f"{resolve_engine_url(project, record)}/mcp"
    probed = []
    monkeypatch.setattr(
        "src.providers.mcp_access.probe_http", lambda url: probed.append(url) or True
    )

    provider = ClaudeCodeProvider(model="sonnet", role=role, project_path=project)
    with (
        run_context(project_path=project, run_id="run-1160"),
        mcp_task_scope("task-1160"),
    ):
        response = await provider.complete(
            [Message(role=MessageRole.USER, content="Check the model.")]
        )

    assert response.content == "OK-FAKE"
    assert len(fake_claude.runs()) == 1
    assert probed == [expected_url]
    assert fake_claude.mcp_config()["mcpServers"][MCP_SERVER_NAME] == {
        "type": "http",
        "url": expected_url,
        "headers": {
            "X-Project-Key": "prj",
            "X-Agent-Role": role,
            "X-Run-Id": "run-1160",
            "X-Task-Id": "task-1160",
        },
    }
    assert json.loads(registry.read_text())["prj"] == record
    (event,) = access_events(project)
    assert event["transport"] == "http"
    assert event["url"] == expected_url
    assert event["available"] is True


async def test_readonly_allowlist_in_argv(
    fake_claude: CliRecorder, project_for_role, mcp_transports
) -> None:
    """COM-153: the allowlist the CLI got holds reading tools only.

    Asserted on the real argv rather than on
    :data:`~src.providers.mcp_access.READ_ONLY_TOOLS`, so a role launched
    with a widened allowlist fails here even if the constant stays clean.
    """
    mcp_transports(up=True)

    for index, role in enumerate(AGENT_ROLES):
        await run_role(role, project_path=project_for_role(role))

        allowed = fake_claude.flag("--allowed-tools", index).split(",")
        expected = [
            f"mcp__{MCP_SERVER_NAME}__{t}" for t in _expected_allowed_tools(role)
        ] + list(_expected_extra_tools(role))
        assert allowed == expected, (
            f"{role} got an allowlist that is not the shared read-only one"
        )
        for tool in allowed:
            assert not any(marker in tool for marker in WRITE_TOOL_MARKERS), (
                f"{role} was allowed a model-writing tool: {tool}"
            )


# ──────────────────────────────────────────────────────────────────
# The defect: a role provider built without the project
# ──────────────────────────────────────────────────────────────────


async def test_check_fails_without_project_path(
    fake_claude: CliRecorder, project: Path, mcp_transports
) -> None:
    """The whole point of COM-162: the check has to catch this shape.

    ``ClaudeCodeProvider(model=…, role=…)`` — no project — resolves
    against the process's working directory, so nothing about this run is
    recorded in the project it was launched for and the resolution is
    invisible outside the CLI's own argv.
    """
    mcp_transports(up=True)

    with pytest.raises(McpAccessError, match="project is not specified"):
        await run_role("analyst", project_path=None)

    assert fake_claude.runs() == []
    assert access_events(project) == []


async def test_no_registry_record_never_launches_cli(
    fake_claude: CliRecorder, project: Path, tmp_path: Path
) -> None:
    """Another project's registered engine cannot authorize this launch (COM-1369)."""
    provider = ClaudeCodeProvider(role="analyst", project_path=tmp_path)
    with pytest.raises(McpAccessError, match="no registry record.*run refused"):
        await provider.complete(
            [Message(role=MessageRole.USER, content="Check the model.")]
        )

    assert fake_claude.runs() == []
    assert access_events(project) == []


# ──────────────────────────────────────────────────────────────────
# One event per agent-role run (COM-162)
# ──────────────────────────────────────────────────────────────────


async def test_mcp_access_resolved_logged(
    fake_claude: CliRecorder, project_for_role, mcp_transports
) -> None:
    """Every agent-role run leaves exactly one ``mcp/access_resolved``.

    One event per run — not per call, and not none: the payload names the
    role, whether the model was reachable, the endpoint that was probed
    and the size of the allowlist the CLI really got. A role's second call
    reuses the provider and must add nothing.
    """
    mcp_transports(up=True)

    for role in AGENT_ROLES:
        project = project_for_role(role)
        provider = ClaudeCodeProvider(model="sonnet", role=role, project_path=project)
        messages = [Message(role=MessageRole.USER, content="Analyse SRC-BUG-074.")]

        await provider.complete(messages)
        await provider.complete(messages)

        events = access_events(project)
        assert len(events) == 1, f"{role}: expected one event, got {events}"
        assert events[0]["role"] == fold_role(role)
        assert events[0]["available"] is True
        assert events[0]["url"] == MCP_URL
        assert events[0]["tool_count"] == len(_expected_allowed_tools(role)) + len(
            _expected_extra_tools(role)
        )

    assert len(fake_claude.runs()) == 2 * len(AGENT_ROLES)


@pytest.mark.parametrize("role", AGENT_ROLES)
async def test_a_run_without_any_transport_is_journaled_too(
    role: str, fake_claude: CliRecorder, project: Path, mcp_transports
) -> None:
    """A launch that lost the model fails, and is visible, not silent (COM-152)."""
    mcp_transports(up=False)

    with pytest.raises(McpUnreachableError):
        await run_role(role, project_path=project)

    assert fake_claude.runs() == []
    assert access_events(project) == []
    (failure,) = JournalReader(project).iter_events(kinds=[MCP_CONNECT_FAILURE_KIND])
    assert failure.payload["role"] == fold_role(role)
    assert failure.payload["url"] == MCP_URL


# ──────────────────────────────────────────────────────────────────
# The prompt follows the access (COM-163)
# ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("role", AGENT_ROLES)
async def test_tool_block_only_in_the_run_that_has_the_tools(
    role: str, fake_claude: CliRecorder, project: Path, mcp_transports
) -> None:
    mcp_transports(up=True)
    await run_role(role, project_path=project)
    await run_role(role, project_path=project, mcp_access=McpAccess(transport="none"))

    with_mcp, without_mcp = (
        fake_claude.system_prompt(0),
        fake_claude.system_prompt(1),
    )
    assert with_mcp != without_mcp
    assert MODEL_CHECK_PROMPT in with_mcp
    assert NO_MODEL_TOOLS_PROMPT not in with_mcp
    assert NO_MODEL_TOOLS_PROMPT in without_mcp
    for tool in READ_ONLY_TOOLS:
        assert tool in with_mcp
        assert tool not in without_mcp
    # Neither run loses the role's own brief.
    for prompt in (with_mcp, without_mcp):
        assert "You are an agent on the team." in prompt
        assert "Respond with JSON ONLY." in prompt
