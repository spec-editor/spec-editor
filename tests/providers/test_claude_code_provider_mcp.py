"""Tests for the shared spec-editor MCP access handed to agent roles:
``src/providers/mcp_access.py`` and its use by
``src/providers/claude_code_provider.py``.

Covers COM-152 (transport selection: HTTP endpoint -> stdio fallback ->
"model access unavailable" without failing the run), COM-153 (the single
declarative read-only allowlist) and COM-155 (the coder gets the same
access, plus its task's element ids and acceptance criteria), and COM-110
where its formula meets a real launch: a composed role's structural type
takes tools off the launch whatever its skills grant, and the methodology's
restriction narrows the result once more without ever adding one. No network
and no subprocess — both probes are injected.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from src.delegation.role_spec import (
    AttachedSkill,
    Author,
    RoleSpec,
    RoleStructuralType,
)
from src.delegation.role_store import save_composed_roles
from src.delegation.skill_catalog_service import SkillSecurityPolicy, save_policy
from src.providers.claude_code_provider import ClaudeCodeProvider
from src.providers.coder_task import (
    ELEMENTS_UNREADABLE,
    CoderTask,
    read_task_elements,
)
from src.providers.mcp_access import (
    ANALYSIS_SELF_CHECK_TOOLS,
    ANALYST_CODE_TOOLS,
    CODER_CODE_TOOLS,
    MCP_SERVER_NAME,
    MODEL_ACCESS_UNAVAILABLE,
    READ_ONLY_TOOLS,
    McpAccess,
    McpAccessError,
    build_mcp_access,
    is_coder_role,
)
from src.tracing import verifies

# Roles this requirement names: analysis, management, judging.
AGENT_ROLES = ["analyst", "analyst-manager", "project-manager", "judge"]

# What the coder role is called across the registry and composed agents.
CODER_ROLE_NAMES = ["coder", "coding", "coding_agent", "coder-2", "developer-1"]


@pytest.fixture(autouse=True)
def registered_run_project(tmp_path, monkeypatch):
    """Every role launch belongs to a registered project (COM-1369)."""
    from src.config.project_registry import register_project, registry_home
    from src.journal.context import run_context

    monkeypatch.setenv("SPEC_EDITOR_HOME", str(tmp_path / "home"))
    (tmp_path / "project.yaml").write_text("key: tst\n")
    monkeypatch.setattr("src.tracing._process_project", tmp_path.resolve())
    record = register_project(registry_home(), "tst", tmp_path)
    record["port"] = 19999
    (registry_home() / "projects.json").write_text(json.dumps({"tst": record}))
    with run_context(project_path=tmp_path):
        yield


def _up(_url: str) -> bool:
    return True


def _down(_url: str) -> bool:
    return False


def _mcp_config(args: list[str]) -> dict:
    """The ``--mcp-config`` payload out of a built command line."""
    return json.loads(args[args.index("--mcp-config") + 1])


# ──────────────────────────────────────────────────────────────────
# Transport selection and fallback (COM-152)
# ──────────────────────────────────────────────────────────────────


class TestTransportSelection:
    @pytest.fixture
    def registered_project(self, tmp_path, monkeypatch):
        from tests.providers.test_mcp_access_registry_headers import _register

        return _register(monkeypatch, tmp_path, "tst", "http://127.0.0.1:19999/mcp")

    def test_http_endpoint_is_the_primary_transport(self, registered_project) -> None:
        access = build_mcp_access(registered_project, http_probe=_up)

        assert access.transport == "http"
        assert access.available is True
        assert access.warning is None
        server = access.config["mcpServers"][MCP_SERVER_NAME]
        assert server["type"] == "http"
        assert server["url"] == "http://127.0.0.1:19999/mcp"

    def test_http_health_check_uses_the_registry_port(self, registered_project) -> None:
        probed: list[str] = []

        def probe(url: str) -> bool:
            probed.append(url)
            return True

        build_mcp_access(registered_project, http_probe=probe)

        assert probed == ["http://127.0.0.1:19999/mcp"]

    def test_unreachable_server_fails_fast_as_a_provider_failure(self) -> None:
        from src.providers.errors import ProviderError

        with pytest.raises(ProviderError) as raised:
            build_mcp_access(http_probe=_down)

        assert raised.value.retryable

    def test_allowlist_read_only_contents_are_exact(self) -> None:
        assert set(READ_ONLY_TOOLS) == {
            "get_project_info",
            "read_element",
            "search_elements",
            "list_all_elements",
            "element_attributes",  # REQ-050: what list_all_elements omits
            "list_aspect",
            "find_related",  # traceability / links
            "run_validate",
            "journal_query",
            "get_trace",  # COM-857: common read list
            "list_trace",
        }

    def test_allowlist_read_only_has_no_model_write_tool(self) -> None:
        """Fails the moment a write tool is added to the allowlist.

        Matches by name shape rather than by an enumerated blacklist, so a
        *newly invented* write tool (``create_*``, ``update_*``,
        ``journal_append``, ...) trips it too.
        """
        write_prefixes = (
            "write_",
            "create_",
            "update_",
            "delete_",
            "remove_",
            "add_",
            "deprecate",
            "restore",
            "journal_write",
            "journal_append",
            "apply_",
            "set_",
        )
        offenders = [t for t in READ_ONLY_TOOLS if t.startswith(write_prefixes)]
        assert offenders == [], f"write tools in the read-only allowlist: {offenders}"

    def test_allowlist_read_only_is_named_for_the_cli(self) -> None:
        access = build_mcp_access(http_probe=_up)

        assert access.tool_names() == tuple(
            f"mcp__{MCP_SERVER_NAME}__{tool}" for tool in READ_ONLY_TOOLS
        )

    def test_allowlist_read_only_is_the_same_for_every_role(self) -> None:
        allowlists = {
            role: tuple(
                ClaudeCodeProvider(
                    role=role,
                    mcp_access=McpAccess(transport="http", config={"mcpServers": {}}),
                )
                .resolve_mcp_access()
                .allowed_tools
            )
            for role in AGENT_ROLES
        }

        assert set(allowlists.values()) == {READ_ONLY_TOOLS}


# ──────────────────────────────────────────────────────────────────
# A composed role's derived rights reach the launch (ENT-007)
# ──────────────────────────────────────────────────────────────────


def _composed_project(
    tmp_path: Path,
    *,
    tools: tuple[str, ...],
    prohibitions: tuple[str, ...] = (),
    name: str = "physics_modeller",
    structural_type: RoleStructuralType = RoleStructuralType.EXECUTOR,
) -> Path:
    """A project holding one composed role built from one catalog skill."""
    save_composed_roles(
        tmp_path,
        [
            RoleSpec(
                name=name,
                purpose="model the physics of the domain",
                skills=(AttachedSkill(name="physics", tools=tools),),
                structural_type=structural_type,
            )
        ],
        author=Author.AGENT,
    )
    if prohibitions:
        save_policy(tmp_path, SkillSecurityPolicy(prohibitions=prohibitions))
    return tmp_path


def _restrict_role(tmp_path: Path, role: str, tools: list[str]) -> None:
    """Declare COM-110's methodology restriction for ``role`` in the project."""
    (tmp_path / "methodology.yaml").write_text(
        yaml.safe_dump(
            {
                "name": "restricted",
                "version": "1.0",
                "aspects": [],
                "roles": [
                    {
                        "name": role,
                        "title": role.replace("_", " ").title(),
                        "restricted_tools": tools,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )


class TestComposedRoleRights:
    def test_a_composed_role_is_launched_with_its_skills_tools_only(
        self, tmp_path: Path
    ) -> None:
        _composed_project(tmp_path, tools=("read_element", "search_elements"))

        access = build_mcp_access(tmp_path, role="physics_modeller", http_probe=_up)

        assert access.allowed_tools == ("read_element", "search_elements")
        assert access.tool_count == 2

    def test_a_project_prohibition_is_taken_off_the_launch(
        self, tmp_path: Path
    ) -> None:
        _composed_project(
            tmp_path,
            tools=("read_element", "journal_query"),
            prohibitions=("journal_query",),
        )

        access = build_mcp_access(tmp_path, role="physics_modeller", http_probe=_up)

        assert access.allowed_tools == ("read_element",)

    def test_a_composed_coder_keeps_only_the_code_tools_its_skills_grant(
        self, tmp_path: Path
    ) -> None:
        _composed_project(
            tmp_path,
            tools=("read_element", "Read", "Edit"),
            prohibitions=("Edit",),
            name="coder",
        )

        access = build_mcp_access(tmp_path, role="coder", http_probe=_up)

        assert access.allowed_tools == ("read_element",)
        assert access.extra_allowed_tools == ("Read",)
        assert "Bash" not in access.extra_allowed_tools

    def test_a_declared_role_keeps_the_shared_allowlist(self, tmp_path: Path) -> None:
        _composed_project(tmp_path, tools=("read_element",))

        access = build_mcp_access(tmp_path, role="tester", http_probe=_up)

        assert access.allowed_tools == READ_ONLY_TOOLS

    def test_without_a_project_the_run_is_refused(self, tmp_path: Path) -> None:
        from src.journal.context import run_context

        _composed_project(tmp_path, tools=("read_element",))

        with run_context(project_path=""):
            with pytest.raises(McpAccessError, match="project is not specified"):
                build_mcp_access(role="physics_modeller", http_probe=_up)

    def test_the_provider_launches_the_role_with_the_derived_set(
        self, tmp_path: Path
    ) -> None:
        _composed_project(tmp_path, tools=("read_element",))
        access = build_mcp_access(tmp_path, role="physics_modeller", http_probe=_up)

        provider = ClaudeCodeProvider(role="physics_modeller", mcp_access=access)
        args = provider._tool_args()

        allowed = args[args.index("--allowed-tools") + 1].split(",")
        assert allowed == [f"mcp__{MCP_SERVER_NAME}__read_element"]


# ──────────────────────────────────────────────────────────────────
# COM-110's own layers reach the launch: the structural type, and the
# methodology's separate restriction on top of the resolved rights
# ──────────────────────────────────────────────────────────────────


class TestStructuralTypeAtTheLaunch:
    def test_a_verifiers_structural_type_takes_the_edit_tools_off_the_launch(
        self, tmp_path: Path
    ) -> None:
        # The skill grants Read, Edit and Write; the position the role stands
        # in forbids editing what it checks, and no skill lifts that.
        _composed_project(
            tmp_path,
            tools=("read_element", "Read", "Edit", "Write"),
            name="coder",
            structural_type=RoleStructuralType.VERIFIER,
        )

        access = build_mcp_access(tmp_path, role="coder", http_probe=_up)

        assert access.extra_allowed_tools == ("Read",)
        assert access.allowed_tools == ("read_element",)

    def test_an_executor_keeps_what_the_same_skill_grants(self, tmp_path: Path) -> None:
        # The same skill and the same project: only the position differs, so
        # the difference above is the structural type's and nothing else's.
        _composed_project(
            tmp_path,
            tools=("read_element", "Read", "Edit", "Write"),
            name="coder",
            structural_type=RoleStructuralType.EXECUTOR,
        )

        access = build_mcp_access(tmp_path, role="coder", http_probe=_up)

        assert set(access.extra_allowed_tools) == {"Read", "Edit", "Write"}

    def test_an_analysts_structural_type_forbids_writing_and_running(
        self, tmp_path: Path
    ) -> None:
        _composed_project(
            tmp_path,
            tools=("read_element", "Read", "Write", "Bash"),
            name="coder",
            structural_type=RoleStructuralType.ANALYST,
        )

        access = build_mcp_access(tmp_path, role="coder", http_probe=_up)

        assert access.extra_allowed_tools == ("Read",)


class TestMethodologyRestrictionAtTheLaunch:
    def test_the_methodologys_restriction_narrows_the_launch(
        self, tmp_path: Path
    ) -> None:
        _composed_project(tmp_path, tools=("read_element", "search_elements"))
        _restrict_role(tmp_path, "physics_modeller", ["read_element"])

        access = build_mcp_access(tmp_path, role="physics_modeller", http_probe=_up)

        assert access.allowed_tools == ("read_element",)

    def test_the_methodology_cannot_add_a_tool_the_skills_never_granted(
        self, tmp_path: Path
    ) -> None:
        _composed_project(tmp_path, tools=("read_element",))
        _restrict_role(
            tmp_path, "physics_modeller", ["read_element", "search_elements"]
        )

        access = build_mcp_access(tmp_path, role="physics_modeller", http_probe=_up)

        assert access.allowed_tools == ("read_element",)


# ──────────────────────────────────────────────────────────────────
# Command line built for an agent role launch (COM-152)
# ──────────────────────────────────────────────────────────────────


class TestProviderCommandLine:
    @pytest.mark.parametrize("role", AGENT_ROLES)
    def test_mcp_config_passed_for_agent_role(self, role: str) -> None:
        provider = ClaudeCodeProvider(
            role=role, mcp_access=build_mcp_access(http_probe=_up)
        )

        args = provider._tool_args()

        assert "--mcp-config" in args
        assert MCP_SERVER_NAME in _mcp_config(args)["mcpServers"]
        allowed = args[args.index("--allowed-tools") + 1].split(",")
        assert allowed == [f"mcp__{MCP_SERVER_NAME}__{t}" for t in READ_ONLY_TOOLS]
        # The whole point of COM-152: no more "every tool disabled".
        assert "--tools" not in args

    @pytest.mark.parametrize("role", AGENT_ROLES)
    def test_unreachable_server_fails_the_role_launch(self, role: str) -> None:
        from src.providers.errors import ProviderError

        with pytest.raises(ProviderError):
            build_mcp_access(role=role, http_probe=_down)

    def test_role_less_call_keeps_tools_disabled(self) -> None:
        provider = ClaudeCodeProvider()

        assert provider.resolve_mcp_access() is None
        assert provider._tool_args() == ["--tools", "", "--strict-mcp-config"]

    @pytest.mark.parametrize("role", AGENT_ROLES)
    def test_strict_mcp_config_always_accompanies_a_config(self, role: str) -> None:
        provider = ClaudeCodeProvider(
            role=role, mcp_access=build_mcp_access(http_probe=_up)
        )

        args = provider._tool_args()

        assert args.index("--mcp-config") < args.index("--strict-mcp-config")

    def test_analysis_role_gets_only_read_only_code_tools_in_its_allowlist(
        self,
    ) -> None:
        """COM-442: the analyst gets search_code/search_semantic on top of
        the model allowlist, plus the CLI's own Read -- nothing that writes
        or executes (those stay coder-only, COM-155)."""
        provider = ClaudeCodeProvider(
            role="analyst", mcp_access=build_mcp_access(role="analyst", http_probe=_up)
        )

        allowed = provider._tool_args()[
            provider._tool_args().index("--allowed-tools") + 1
        ].split(",")

        assert [tool for tool in allowed if not tool.startswith("mcp__")] == ["Read"]
        assert set(ANALYST_CODE_TOOLS) <= {
            tool.rsplit("__", 1)[-1] for tool in allowed if tool.startswith("mcp__")
        }

    @pytest.mark.parametrize(
        "role", ["analyst", "analyst-2", "scenario_designer", "scenario-designer"]
    )
    def test_analysis_doc_roles_get_the_self_check_tool(self, role: str) -> None:
        """SRC-068 item 3: every role that answers with an analysis document
        -- the analyst seats and scenario_designer -- is launched with
        ``check_analysis_doc`` in its MCP allowlist."""
        provider = ClaudeCodeProvider(
            role=role, mcp_access=build_mcp_access(role=role, http_probe=_up)
        )

        args = provider._tool_args()
        allowed = args[args.index("--allowed-tools") + 1].split(",")

        assert ANALYSIS_SELF_CHECK_TOOLS == ("check_analysis_doc",)
        assert f"mcp__{MCP_SERVER_NAME}__check_analysis_doc" in allowed
        assert MCP_SERVER_NAME in _mcp_config(args)["mcpServers"]

    @pytest.mark.parametrize("role", ["project-manager", "tester", "coder"])
    def test_other_roles_do_not_get_the_self_check_tool(self, role: str) -> None:
        access = build_mcp_access(role=role, http_probe=_up)

        assert "check_analysis_doc" not in access.allowed_tools
        assert "check_analysis_doc" not in access.extra_allowed_tools

    def test_transport_is_resolved_once_per_provider(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Even a failed resolution is cached — no re-probing per call."""
        resolved: list[str] = []

        def fake_build(project_path=None, role="", **kwargs):
            resolved.append(role)
            return McpAccess(transport="none", warning=MODEL_ACCESS_UNAVAILABLE)

        monkeypatch.setattr(
            "src.providers.factory.grant_headless_role_access", fake_build
        )

        provider = ClaudeCodeProvider(role="analyst")
        provider._tool_args()
        provider._tool_args()

        assert resolved == ["analyst"]


# ──────────────────────────────────────────────────────────────────
# The coder session: same access, plus its task's elements (COM-155)
# ──────────────────────────────────────────────────────────────────


class TestCoderCommandLine:
    @pytest.mark.parametrize("role", CODER_ROLE_NAMES)
    def test_coder_role_is_recognised_under_every_name(self, role: str) -> None:
        assert is_coder_role(role) is True

    @pytest.mark.parametrize("role", AGENT_ROLES)
    def test_analysis_roles_are_not_the_coder(self, role: str) -> None:
        assert is_coder_role(role) is False

    @pytest.mark.parametrize("role", CODER_ROLE_NAMES)
    def test_coder_session_gets_mcp_config_and_the_read_only_allowlist(
        self, role: str
    ) -> None:
        provider = ClaudeCodeProvider(
            role=role, mcp_access=build_mcp_access(role=role, http_probe=_up)
        )

        args = provider._tool_args()

        assert MCP_SERVER_NAME in _mcp_config(args)["mcpServers"]
        allowed = args[args.index("--allowed-tools") + 1].split(",")
        model_tools = [tool for tool in allowed if tool.startswith("mcp__")]
        assert model_tools == [f"mcp__{MCP_SERVER_NAME}__{t}" for t in READ_ONLY_TOOLS]

    def test_coder_keeps_its_code_tools_beside_the_model_tools(self) -> None:
        """The model allowlist must not take the coder's editing tools away."""
        provider = ClaudeCodeProvider(
            role="coder", mcp_access=build_mcp_access(role="coder", http_probe=_up)
        )

        args = provider._tool_args()
        allowed = args[args.index("--allowed-tools") + 1].split(",")

        assert [t for t in allowed if not t.startswith("mcp__")] == list(
            CODER_CODE_TOOLS
        )

    def test_coder_model_allowlist_is_the_shared_read_only_one(self) -> None:
        """COM-442 widens the analyst's own allowlist with code-search tools,
        but the coder's stays the plain shared one."""
        coder = build_mcp_access(role="coder", http_probe=_up)

        assert coder.allowed_tools == READ_ONLY_TOOLS


class TestCoderTaskElements:
    """The coder reads the task's element ids before touching code."""

    ELEMENTS = {
        "COM-155": {
            "id": "COM-155",
            "title": "The coder gets read-only access to the model",
            "content": "The coder role session MUST be started with --mcp-config.",
            "acceptance": [
                {
                    "id": "AC-1",
                    "kind": "deterministic",
                    "command": (
                        "pytest tests/providers/"
                        "test_claude_code_provider_mcp.py -k coder -q"
                    ),
                    "expected": "The test passes.",
                }
            ],
        }
    }

    def _read(self, element_id: str) -> dict:
        try:
            return self.ELEMENTS[element_id]
        except KeyError:
            return {"error": f"Element with ID '{element_id}' not found"}

    def test_coder_task_carries_element_ids_beside_the_goal(self) -> None:
        task = CoderTask(goal="wire the MCP", element_ids=("COM-155", "", "COM-155"))

        assert task.element_ids == ("COM-155",)  # blanks and dupes dropped

    def test_coder_reads_the_elements_and_their_acceptance_criteria(self) -> None:
        calls: list[str] = []

        def read(element_id: str) -> dict:
            calls.append(element_id)
            return self._read(element_id)

        context = read_task_elements(
            CoderTask(goal="wire the MCP", element_ids=("COM-155",)), read
        )

        assert calls == ["COM-155"]  # read_element, before any code is touched
        assert context.complete is True
        block = context.prompt_block()
        assert "COM-155" in block
        assert "Acceptance criteria:" in block
        assert "pytest tests/providers/test_claude_code_provider_mcp.py" in block
        assert context.run_result()["status"] == "ok"

    def test_coder_reports_an_unreadable_id_instead_of_working_from_the_goal(
        self,
    ) -> None:
        context = read_task_elements(
            CoderTask(
                goal="wire the MCP",
                element_ids=("COM-155", "COM-999"),
                task_id="T-1",
            ),
            self._read,
        )

        result = context.run_result()

        assert context.complete is False
        assert context.unreadable == ("COM-999",)
        assert result["status"] == "failed"
        assert ELEMENTS_UNREADABLE in result["reason"]
        assert "COM-999" in result["reason"]
        assert result["elements_read"] == ["COM-155"]
        assert "UNREADABLE" in context.prompt_block()

    def test_coder_reports_a_tool_that_blew_up_as_unreadable(self) -> None:
        def read(element_id: str) -> dict:
            raise ConnectionError("mcp gone")

        context = read_task_elements(
            CoderTask(goal="wire the MCP", element_ids=("COM-155",)), read
        )

        assert context.run_result()["status"] == "failed"
        assert context.unreadable == ("COM-155",)


@verifies("COM-152", note="one shared HTTP config; unreachable server fails the run.")
def test_mcp_unreachable_fails_fast(tmp_path, monkeypatch):
    """"""
    from src.providers.errors import ProviderError
    from tests.providers.test_mcp_access_registry_headers import _register

    project = _register(monkeypatch, tmp_path, "tst", "http://127.0.0.1:19999/mcp")
    events: list[tuple] = []
    monkeypatch.setattr(
        "src.tracing.emit_op_event", lambda *a, **k: events.append((a, k))
    )
    monkeypatch.setattr(
        "src.providers.mcp_access.probe_http", lambda url, timeout_s=1.0: False
    )
    for role in ("analyst-manager", "project-manager", "analyst"):
        provider = ClaudeCodeProvider(role=role, project_path=str(project))
        for _ in range(2):
            with pytest.raises(ProviderError):
                provider.resolve_mcp_access()
    kinds = [a[0][0] for a in events]
    assert [k for k in kinds if k.startswith("mcp/")] == ["mcp/connect_failure"] * 3
