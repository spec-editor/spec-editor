"""AgentFactory tests — creating agents from configuration."""

from src.agents.role import AgentRole
from src.tracing import verifies


class FakeProvider:
    def __init__(self):
        self._supports_tools = True

    async def complete(self, messages, tools=None, **kwargs):
        from src.providers.base import LLMResponse

        return LLMResponse(content="ok")

    def supports_tools(self) -> bool:
        return self._supports_tools


class FakeStorage:
    def list_all(self):
        return []

    def read_element(self, id):
        raise KeyError(id)

    def write_element(self, e):
        pass


class FakeMethodology:
    name = "test"
    version = "1.0"
    description = ""
    aspects = []
    skills = []
    roles = []


class TestAgentFactory:
    """AgentFactory: creating agents from Role + Config."""

    def test_create_agent_from_role_and_provider(self):
        """Factory creates SpecAgent from AgentRole + Provider."""
        from src.agents.factory import AgentFactory
        from src.agents.spec_agent import SpecAgent

        factory = AgentFactory(
            provider=FakeProvider(),
            storage=FakeStorage(),
            methodology=FakeMethodology(),
        )
        role = AgentRole(name="test", writable=True, prompt="YOU ARE TEST")
        agent = factory.create(role, name="test_agent")

        assert isinstance(agent, SpecAgent)
        assert agent.name == "test_agent"

    def test_create_readonly_agent(self):
        """writable=False role creates an agent without write tools."""
        from src.agents.factory import AgentFactory
        from src.agents.spec_agent import SpecAgent

        factory = AgentFactory(
            provider=FakeProvider(),
            storage=FakeStorage(),
            methodology=FakeMethodology(),
        )
        role = AgentRole.orchestrator()
        agent = factory.create(role, name="orch")

        assert isinstance(agent, SpecAgent)
        # Orchestrator is also SpecAgent, but with RO tools

    def test_factory_uses_config_defaults(self):
        """Without explicit parameters, defaults are used."""
        from src.agents.factory import AgentFactory

        factory = AgentFactory(
            provider=FakeProvider(),
            storage=FakeStorage(),
            methodology=FakeMethodology(),
        )
        # Should work without errors
        role = AgentRole.spec_agent()
        agent = factory.create(role)
        assert agent is not None


@verifies("COM-066", note="two acceptance entries with one id are refused by name.")
async def test_write_element_refuses_duplicate_acceptance_id(
    tmp_path, identified_tool_caller
):
    """"""
    from src.agents.tools import write_element_tool
    from src.config.methodology import load_methodology
    from src.storage.filesystem import FilesystemStorage

    (tmp_path / "methodology.yaml").write_text(
        'name: test\nversion: "1.0"\naspects:\n  - name: modules\n    title: M\n'
        "    element_types:\n      - name: module\n        title: Module\n"
        "        attributes:\n          - name: acceptance\n            type: list\n"
        "            title: Acceptance\n",
        encoding="utf-8",
    )
    methodology = load_methodology(tmp_path / "methodology.yaml")
    storage = FilesystemStorage(tmp_path)
    criteria = [
        {"id": "AC-1", "text": "first", "judge_prompt": "p"},
        {"id": "AC-1", "text": "second", "judge_prompt": "p"},
    ]

    result = await write_element_tool(
        storage,
        methodology,
        aspect="modules",
        element_type="module",
        id="MOD-001",
        title="T",
        content="c",
        intent="create",
        attributes={"acceptance": criteria},
    )

    assert result["status"] == "error"
    assert "AC-1" in result["message"]
    assert not [e for e in storage.list_all() if e.id == "MOD-001"]


@verifies("COM-702", note="no actor is refused; the engine needs the rule id.")
def test_write_element_engine_deprecates_source_only_via_close_released_source(
    tmp_path,
):
    """"""
    import pytest

    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import Element, ElementStatus, StatusChangeActorMissingError

    store = FilesystemStorage(tmp_path)
    el = Element(
        id="SRC-BUG-001",
        aspect="sources",
        element_type="source",
        title="S",
        status=ElementStatus.CONFIRMED,
    )
    store.write_element(el)
    el.status = ElementStatus.DEPRECATED

    with pytest.raises(StatusChangeActorMissingError, match="SRC-BUG-001"):
        store.write_element(el)
    with pytest.raises(ValueError, match="close_released_source"):
        store.write_element(el, actor="engine", run_id="r1")
    assert store.read_element("SRC-BUG-001").status == ElementStatus.CONFIRMED

    store.write_element(
        el,
        actor="engine",
        run_id="r1",
        reason="status",
        caused_by="close_released_source",
    )
    assert store.read_element("SRC-BUG-001").status == ElementStatus.DEPRECATED
