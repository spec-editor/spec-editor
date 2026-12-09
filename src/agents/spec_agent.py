"""Requirements developer agent (Agent 1 / Agent 2)."""

from src.agents.base import BaseAgent
from src.agents.prompts import get_spec_agent_prompt
from src.agents.role import AgentRole
from src.agents.tools import build_all_handlers, get_tool_definitions
from src.config.methodology import Methodology, format_methodology
from src.providers.base import LLMProvider
from src.storage.adapter import StorageAdapter


class SpecAgent(BaseAgent):
    """Requirements developer agent.

    Created from AgentRole — the role defines writable and prompt.
    """

    def __init__(
        self,
        name: str,
        provider: LLMProvider,
        storage: StorageAdapter,
        methodology: Methodology,
        source_dir: str | None = None,
        spawner=None,
        max_llm_calls: int = 30,
        token_budget: int = 50000,
        role: AgentRole | None = None,
        tools: list | None = None,
        tool_handlers: dict | None = None,
        system_prompt: str | None = None,
    ) -> None:
        """``tools``/``tool_handlers``/``system_prompt`` let a caller override
        the role-derived defaults (e.g. reengineer mode's code-scanning tool
        set) without a second agent implementation — the one engine still
        runs this same :class:`SpecAgent`.
        """
        # Role defines writable and prompt
        if role is None:
            role = AgentRole.spec_agent(name)

        if tools is None:
            tools = get_tool_definitions(writable=role.writable)
            # Filter tools if role restricts which tools are allowed
            if role._allowed_tools:
                tools = [t for t in tools if t.name in role._allowed_tools]

        if tool_handlers is None:
            tool_handlers = build_all_handlers(
                storage, methodology, source_dir, spawner, agent_for_compact=self
            )

        methodology_text = format_methodology(methodology)
        if system_prompt is None:
            system_prompt = (
                role.prompt.format(methodology_description=methodology_text)
                if role.prompt
                else get_spec_agent_prompt().format(
                    methodology_description=methodology_text
                )
            )

        self._my_methodology = methodology
        self._my_source_dir = source_dir
        self._methodology = methodology  # for AgentProvider.get_methodology()
        self._source_dir = source_dir  # for AgentProvider.get_source_dir()

        super().__init__(
            name=name,
            provider=provider,
            system_prompt=system_prompt,
            tools=tools,
            tool_handlers=tool_handlers,
            max_llm_calls=max_llm_calls,
            token_budget=token_budget,
        )

    def _get_methodology(self):
        return self._my_methodology

    def get_methodology(self):
        """Public alias for AgentProvider compatibility."""
        return self._my_methodology

    def _get_source_dir(self):
        return self._my_source_dir
