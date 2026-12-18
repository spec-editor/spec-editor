"""Abstract LLM provider interface and message models."""

from abc import ABC, abstractmethod
from enum import Enum

from pydantic import BaseModel, Field

from src.tracing import implements

# ------------------------------------------------------------------
# Message models
# ------------------------------------------------------------------


class MessageRole(str, Enum):
    """Role of a message in a dialogue."""

    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


class ToolCall(BaseModel):
    """Tool call (function calling)."""

    id: str = Field(description="Unique call ID")
    name: str = Field(description="Tool name")
    arguments: dict = Field(
        default_factory=dict,
        description="Call arguments",
    )


class Message(BaseModel):
    """Message in a dialogue with an LLM."""

    role: MessageRole
    response_items: list[dict] | None = Field(default=None, repr=False)
    content: str = ""
    tool_call_id: str | None = Field(
        default=None,
        description="Call ID (for TOOL messages)",
    )
    tool_calls: list[ToolCall] | None = Field(
        default=None,
        description="Tool calls (for ASSISTANT messages)",
    )
    name: str | None = Field(
        default=None,
        description="Sending agent name (optional)",
    )
    reasoning_content: str | None = Field(
        default=None,
        description="Thinking content (DeepSeek V4 Pro thinking mode)",
    )


# ------------------------------------------------------------------
# Tool definitions
# ------------------------------------------------------------------


class ToolDef(BaseModel):
    """Tool definition in OpenAI function calling format."""

    name: str = Field(description="Unique tool name")
    description: str = Field(description="Description of what the tool does")
    parameters: dict = Field(
        default_factory=dict,
        description="JSON Schema of parameters",
    )


def make_tool_params(props: dict, required: list[str] | None = None) -> dict:
    """Build JSON Schema parameters dict for ToolDef."""
    return {"type": "object", "properties": props, "required": required or []}


# ------------------------------------------------------------------
# LLM response
# ------------------------------------------------------------------


class LLMUsage(BaseModel):
    """Token usage information."""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0


class LLMResponse(BaseModel):
    """Response from an LLM provider."""

    content: str | None = Field(
        default=None,
        description="Text response (may be None when tool_calls are present)",
    )
    response_items: list[dict] | None = Field(default=None, repr=False)
    tool_calls: list[ToolCall] | None = Field(
        default=None,
        description="Tool calls requested by the model",
    )
    usage: LLMUsage = Field(default_factory=LLMUsage)
    tool_trace: list[dict] | None = Field(
        default=None,
        description=(
            "The compressed sequence of tool calls the provider observed "
            "while producing this response — one {name, purpose, result} "
            "entry per call, result being 'ok'/'error' (COM-228). Filled by "
            "a provider whose stream reports them (ClaudeCodeProvider in "
            "stream-json mode, COM-229) and None for one that cannot tell; "
            "src.llm.gateway puts it on the attempt's run-log line. Not the "
            "same thing as tool_calls above: those are calls the model is "
            "*asking the caller* to make, these are calls that already "
            "happened inside the provider."
        ),
    )
    transport_retry: int = Field(
        default=0,
        description="Immediate transport retries this call needed (COM-1391).",
    )
    reasoning_content: str | None = Field(
        default=None, description="Thinking content (DeepSeek V4 Pro)"
    )
    cost_usd: float | None = Field(
        default=None,
        description=(
            "Authoritative provider-reported cost for this call, when the "
            "provider itself knows the real figure (e.g. ClaudeCodeProvider "
            "reads the Claude Code CLI's own total_cost_usd) instead of "
            "estimating it from a static price table. None when the "
            "provider has no such figure — the normal case — in which "
            "callers fall back to src.providers.pricing.PriceTable "
            "estimation (see src/agents/base.py). Not yet consumed by that "
            "estimation path itself; today it is informational/for direct "
            "callers and tests only."
        ),
    )


# ------------------------------------------------------------------
# Abstract provider
# ------------------------------------------------------------------


class LLMProvider(ABC):
    """Abstract LLM provider.

    Implementations: LiteLLMProvider, and in the future — direct adapters
    for specific APIs.
    """

    @abstractmethod
    async def complete(
        self,
        messages: list[Message],
        tools: list[ToolDef] | None = None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
    ) -> LLMResponse:
        """Send a request to the LLM and get a response.

        Args:
            messages: dialogue history
            tools: available tools (function calling)
            temperature: generation temperature
            max_tokens: maximum number of tokens in the response

        Returns:
            LLMResponse with text and/or tool calls
        """
        ...

    @abstractmethod
    def supports_tools(self) -> bool:
        """Whether the provider supports function calling (tool use)."""
        ...

    # ------------------------------------------------------------------
    # Session continuation — the same shape as the coding providers'
    # ``session_id``/``resume_session`` (COM-362): a caller that wants a
    # follow-up turn in the SAME model conversation, instead of a fresh call
    # carrying the whole history again, opens a session, reads the id the
    # last call left and resumes it. A backend with no session of its own
    # keeps these no-ops: ``open_session`` answers ``False``, ``session_id``
    # stays ``""``, and the caller goes on sending full, fresh calls.

    # ------------------------------------------------------------------

    @implements("COM-533")
    def open_session(self) -> bool:
        """Keep the conversation of this provider's next calls resumable.

        ``True`` when the backend can; ``False`` (the default) when it has
        no session to keep.
        """
        return False

    @property
    def session_id(self) -> str:
        """The session the last call of an open session left, ``""`` when
        there is none to resume."""
        return ""

    def resume_session(self, session_id: str) -> None:
        """Make the next call a new turn of ``session_id``: its messages are
        only that turn, the conversation before it is the backend's.

        No-op by default — a backend with no session never reports an id to
        resume in the first place.
        """
        return None

    @implements("COM-3123", "COM-3123.fork_provider_session")
    def fork_provider_session(self, session_id: str) -> bool:
        """Prepare the next call as a non-mutating fork of ``session_id``.

        Returns ``True`` when the provider supports non-mutating session
        forking and armed the next call; ``False`` (the default) when the
        provider lacks session fork or resume support so callers fall back
        cleanly to a fresh cold session.
        """
        return False

    def close_session(self) -> None:
        """Stop keeping the session; later calls are stateless again."""
        return None
