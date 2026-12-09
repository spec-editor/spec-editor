"""The analyst checks the model with spec-editor's tools before proposing
(COM-154): :data:`src.providers.mcp_access.MODEL_CHECK_PROMPT`.

Two halves, matching the requirement's two halves:

- *The prompt says so.* The block every agent role's system prompt embeds
  must declare the pasted text context a starting point, mandate
  ``search_elements``/``list_aspect`` then ``read_element`` then
  ``find_related``, forbid creating anything a search hasn't proved
  missing, and require each create to name that search.
- *An analyst following it actually calls the tools.* :class:`FakeSpecEditorMcp`
  is a spec-editor MCP fixture — the real read-only tool set
  (:data:`~src.providers.mcp_access.READ_ONLY_TOOLS`) over a tiny model,
  recording every call in order. :class:`PromptDrivenAnalyst` is an agent
  stand-in that takes its behaviour FROM the prompt block rather than from
  a hardcoded script: it calls the tools the block names, in the order the
  block names them, and only then emits its proposal. Strip the mandate
  out of the prompt and the stand-in stops calling anything, which is what
  makes ``test_search_elements_called_before_proposal`` a test of the
  prompt and not of its own fixture.
"""

from __future__ import annotations

import re

import pytest

from src.providers.mcp_access import (
    MCP_SERVER_NAME,
    MODEL_CHECK_PROMPT,
    READ_ONLY_TOOLS,
    McpAccess,
    build_mcp_access,
    model_check_prompt,
)
from src.tracing import verifies

# ======================================================================
# The spec-editor MCP fixture
# ======================================================================


class FakeSpecEditorMcp:
    """In-process stand-in for the spec-editor MCP server.

    Serves exactly :data:`READ_ONLY_TOOLS` over a handful of elements and
    records ``(tool, argument)`` for every call, so a test can assert both
    *that* a tool was called and *when* relative to the other calls.
    """

    ELEMENTS = {
        "COM-152": {
            "id": "COM-152",
            "aspect": "modules",
            "title": "spec-editor MCP for agent roles in the claude-code provider",
            "content": 'The provider passes --mcp-config instead of --tools "".',
            "related": ["MOD-002", "COM-153"],
        },
        "COM-154": {
            "id": "COM-154",
            "aspect": "modules",
            "title": "The prompt mandates checking the model before proposing",
            "content": "The text context excerpt is a starting point only.",
            "related": ["MOD-002"],
        },
    }

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    # -- the tool surface --------------------------------------------

    def call(self, tool: str, argument: str = "") -> object:
        if tool not in READ_ONLY_TOOLS:
            raise AssertionError(f"{tool!r} is not in the read-only allowlist")
        self.calls.append((tool, argument))
        return getattr(self, f"_{tool}")(argument)

    def _search_elements(self, query: str) -> list[dict]:
        # Short words ("of", "for") would match everything; a fixture that
        # always finds something could never exercise the create path.
        words = [w for w in re.split(r"\W+", query.lower()) if len(w) >= 4]
        return [
            el
            for el in self.ELEMENTS.values()
            if any(w in (el["title"] + " " + el["content"]).lower() for w in words)
        ]

    def _list_aspect(self, aspect: str) -> list[dict]:
        return [el for el in self.ELEMENTS.values() if el["aspect"] == aspect]

    def _list_all_elements(self, _argument: str) -> list[dict]:
        return list(self.ELEMENTS.values())

    def _read_element(self, element_id: str) -> dict:
        return dict(self.ELEMENTS[element_id])

    def _find_related(self, element_id: str) -> list[str]:
        return list(self.ELEMENTS[element_id]["related"])

    def _run_validate(self, _argument: str) -> dict:
        return {"errors": []}

    def _journal_query(self, _argument: str) -> list[dict]:
        return []

    # -- assertions helpers ------------------------------------------

    @property
    def tools_called(self) -> list[str]:
        return [tool for tool, _ in self.calls]

    def index_of(self, tool: str) -> int:
        """Position of the first ``tool`` call, or ``-1`` when never called."""
        names = self.tools_called
        return names.index(tool) if tool in names else -1


# ======================================================================
# An analyst that does what the prompt block tells it to
# ======================================================================

#: Tool names the prompt block names in backticks, e.g. ``search_elements``.
_PROMPTED_TOOL_RE = re.compile(r"`([a-z_]+)`")


def tools_mandated_by(prompt: str) -> list[str]:
    """Allowlisted tool names the ``prompt`` names, first mention first."""
    ordered: list[str] = []
    for name in _PROMPTED_TOOL_RE.findall(prompt):
        if name in READ_ONLY_TOOLS and name not in ordered:
            ordered.append(name)
    return ordered


class PromptDrivenAnalyst:
    """Agent stand-in whose tool use comes from the system prompt itself.

    It reads the mandated tools out of ``system_prompt`` (see
    :func:`tools_mandated_by`) and calls each of them on the MCP fixture
    before returning a proposal — never a fixed script, so the prompt
    losing its mandate makes the calls disappear.
    """

    def __init__(self, mcp: FakeSpecEditorMcp, system_prompt: str) -> None:
        self._mcp = mcp
        self._system_prompt = system_prompt
        #: Index into ``mcp.calls`` at the moment the proposal was emitted.
        self.calls_before_proposal: int | None = None

    def propose(self, topic: str) -> dict:
        found: list[dict] = []
        for tool in tools_mandated_by(self._system_prompt):
            if tool == "search_elements":
                found = self._mcp.call(tool, topic)
            elif tool == "list_aspect":
                self._mcp.call(tool, "modules")
            elif tool == "read_element" and found:
                for element in found:
                    self._mcp.call(tool, element["id"])
            elif tool == "find_related" and found:
                self._mcp.call(tool, found[0]["id"])

        self.calls_before_proposal = len(self._mcp.calls)
        if found:
            return {
                "action": "edit",
                "id": found[0]["id"],
                "reason": f'search_elements("{topic}") -> {len(found)} hits, '
                f"editing {found[0]['id']} instead of creating",
            }
        return {
            "action": "create",
            "reason": f'search_elements("{topic}") -> 0 hits, no existing '
            "element covers this",
        }


@pytest.fixture()
def mcp() -> FakeSpecEditorMcp:
    return FakeSpecEditorMcp()


@pytest.fixture()
def analyst(mcp: FakeSpecEditorMcp) -> PromptDrivenAnalyst:
    """An analyst launched with the shared agent-role system prompt."""
    return PromptDrivenAnalyst(mcp, MODEL_CHECK_PROMPT)


# ======================================================================
# The analyst reaches for the model before it proposes
# ======================================================================


class TestAnalystUsesModelTools:
    def test_search_elements_called_before_proposal(
        self, analyst: PromptDrivenAnalyst, mcp: FakeSpecEditorMcp
    ) -> None:
        """search_elements + read_element, both before anything is proposed."""
        proposal = analyst.propose("spec-editor MCP for agent roles")

        assert "search_elements" in mcp.tools_called
        assert "read_element" in mcp.tools_called
        # Searched first, read what the search found second.
        assert mcp.index_of("search_elements") < mcp.index_of("read_element")
        # Every one of those calls happened before the proposal existed.
        assert analyst.calls_before_proposal == len(mcp.calls)
        assert mcp.index_of("read_element") < analyst.calls_before_proposal
        assert proposal["action"] == "edit"

    def test_existing_element_is_edited_not_recreated(
        self, analyst: PromptDrivenAnalyst, mcp: FakeSpecEditorMcp
    ) -> None:
        proposal = analyst.propose("mcp-config provider")

        assert proposal["action"] == "edit"
        assert proposal["id"] == "COM-152"
        assert ("read_element", "COM-152") in mcp.calls

    def test_links_and_modules_are_checked_before_touching_an_element(
        self, analyst: PromptDrivenAnalyst, mcp: FakeSpecEditorMcp
    ) -> None:
        analyst.propose("mcp-config provider")

        assert ("find_related", "COM-152") in mcp.calls

    def test_a_create_names_the_search_that_proved_the_absence(
        self, analyst: PromptDrivenAnalyst, mcp: FakeSpecEditorMcp
    ) -> None:
        proposal = analyst.propose("quantum teleportation of widgets")

        assert proposal["action"] == "create"
        assert "search_elements" in proposal["reason"]
        assert "0 hits" in proposal["reason"]
        # The search really was run, and really came back empty.
        assert mcp.index_of("search_elements") == 0

    def test_an_analyst_without_the_mandate_never_touches_the_model(
        self, mcp: FakeSpecEditorMcp
    ) -> None:
        """The guard on the two tests above: the calls come from the prompt.

        A prompt that only pastes the text context — no model-check block —
        produces an analyst that proposes straight from the excerpt, which
        is exactly the behaviour COM-154 exists to stop.
        """
        bare = PromptDrivenAnalyst(mcp, "Here is the source text. Propose a fix.")

        bare.propose("mcp-config provider")

        assert mcp.calls == []


# ======================================================================
# The rendered prompt carries the pre-create confirmation requirement
# ======================================================================


def flat(prompt: str) -> str:
    """Lower-cased, single-spaced — so a rewrap never breaks an assertion."""
    return " ".join(prompt.split()).lower()


class TestModelCheckPromptContent:
    def test_text_context_is_declared_a_starting_point_only(self) -> None:
        prompt = flat(MODEL_CHECK_PROMPT)

        assert "starting point" in prompt
        assert "not the source of truth" in prompt

    def test_prompt_mandates_search_read_and_link_check(self) -> None:
        mandated = tools_mandated_by(MODEL_CHECK_PROMPT)

        for tool in ("search_elements", "list_aspect", "read_element", "find_related"):
            assert tool in mandated, f"{tool} is not named in the prompt"
        # Search for it, then read it, then check what it is linked to.
        assert mandated.index("search_elements") < mandated.index("read_element")
        assert mandated.index("read_element") < mandated.index("find_related")

    def test_prompt_forbids_creating_without_a_confirming_search(self) -> None:
        prompt = flat(MODEL_CHECK_PROMPT)

        assert "must not create a new element" in prompt
        assert "must not introduce a new catalogue" in prompt
        assert "unless a search you actually ran came back without" in prompt

    def test_prompt_requires_every_create_to_name_its_search(self) -> None:
        prompt = flat(MODEL_CHECK_PROMPT)

        assert "for every create you propose" in prompt
        assert "which search proved the absence" in prompt
        # Tool, query and result -- not just "I searched".
        assert "the tool you called, the query you passed it" in prompt
        assert "names no such search is not an acceptable proposal" in prompt

    def test_prompt_lists_only_read_only_tools(self) -> None:
        """The block can only ever advertise the allowlist it is built from."""
        rendered = model_check_prompt(("read_element", "search_elements"))

        assert rendered.endswith("read_element, search_elements")
        assert MODEL_CHECK_PROMPT.endswith(", ".join(READ_ONLY_TOOLS))
        for tool in tools_mandated_by(MODEL_CHECK_PROMPT):
            assert tool in READ_ONLY_TOOLS


# ======================================================================
# The mandate matches what the role is actually launched with (COM-152)
# ======================================================================


class TestMandateMatchesTheLaunchedAllowlist:
    def test_every_mandated_tool_is_reachable_by_the_analyst_role(
        self, bound_project, monkeypatch
    ) -> None:
        from tests.registry_stub import register_engine

        register_engine(monkeypatch, bound_project, "t", bound_project)
        access = build_mcp_access(
            bound_project,
            role="analyst",
            http_probe=lambda _url: True,
        )

        assert isinstance(access, McpAccess)
        names = access.tool_names()
        for tool in tools_mandated_by(MODEL_CHECK_PROMPT):
            assert f"mcp__{MCP_SERVER_NAME}__{tool}" in names


@verifies("COM-1306")
def test_validate_reports_live_child_of_deprecated_parent(tmp_path) -> None:
    """"""
    from src.storage.models import ElementStatus
    from tests.test_validator_requirement_form import _element, _run

    report = _run(
        tmp_path,
        _element(
            id="MOD-001",
            element_type="module",
            title="Old",
            status=ElementStatus.DEPRECATED,
        ),
        _element(id="COM-001", title="Live", parent="MOD-001"),
        _element(
            id="COM-002",
            title="Gone",
            parent="MOD-001",
            status=ElementStatus.DEPRECATED,
        ),
    )
    hits = [e for e in report.errors if "live_child_of_deprecated_parent" in e.message]
    assert [e.element_id for e in hits] == ["COM-001"]
    assert "MOD-001" in hits[0].message


@pytest.mark.usefixtures("identified_tool_caller")
@verifies("COM-1306.check_live_children")
async def test_live_child_of_deprecated_parent_refuses_write(tmp_path) -> None:
    """"""
    from src.agents.tools import build_all_handlers
    from src.config.methodology import load_methodology
    from tests.test_validator_requirement_form import _element

    storage = _live_child_project(tmp_path)
    storage.write_element(_element(id="COM-002", title="Second", parent="MOD-001"))
    handlers = build_all_handlers(
        storage, load_methodology(tmp_path / "methodology.yaml")
    )
    before = _live_child_files(tmp_path)
    result = await handlers["write_element"](
        id="MOD-001", intent="update", status="deprecated"
    )
    assert result["status"] == "error"
    assert result["error_type"] == "live_child_of_deprecated_parent"
    assert set(result["live_children"]["MOD-001"]) == {"COM-001", "COM-002"}
    assert all(child in result["message"] for child in ("COM-001", "COM-002"))
    assert _live_child_files(tmp_path) == before


def _live_child_project(tmp_path):
    from src.storage.filesystem import FilesystemStorage
    from tests.test_validator_requirement_form import _element, _methodology

    _methodology(tmp_path)
    storage = FilesystemStorage(tmp_path)
    storage.write_element(_element(id="MOD-001", element_type="module", title="P"))
    storage.write_element(_element(id="COM-001", title="Live", parent="MOD-001"))
    return storage


def _live_child_files(project):
    return {
        str(path.relative_to(project)): path.read_bytes()
        for path in (project / "aspects").rglob("*.md")
    }


@pytest.mark.usefixtures("identified_tool_caller")
@verifies("COM-1306.check_live_children")
async def test_live_child_of_deprecated_parent_same_change_batch_refused(
    tmp_path,
) -> None:
    """"""
    from src.agents.tools import write_elements_tool
    from src.config.methodology import load_methodology
    from src.journal.context import run_context
    from tests.test_validator_requirement_form import _element

    storage = _live_child_project(tmp_path)
    storage.write_element(_element(id="COM-002", title="Second", parent="MOD-001"))
    before = _live_child_files(tmp_path)
    with run_context(agent="agent:analyst"):
        result = await write_elements_tool(
            storage,
            load_methodology(tmp_path / "methodology.yaml"),
            elements=[
                {"id": "COM-001", "intent": "update", "status": "deprecated"},
                {"id": "MOD-001", "intent": "update", "status": "deprecated"},
            ],
        )
    assert result["status"] == "error"
    assert result["error_type"] == "live_child_of_deprecated_parent"
    assert result["written"] == 0
    assert result["live_children"] == {"MOD-001": ["COM-002"]}
    assert _live_child_files(tmp_path) == before


@pytest.mark.usefixtures("identified_tool_caller")
@pytest.mark.parametrize("parent_first", [True, False])
@pytest.mark.parametrize(
    "child_change", [{"status": "deprecated"}, {"parent": "MOD-002"}]
)
@verifies("COM-1306.check_live_children")
async def test_live_child_of_deprecated_parent_same_change_checks_whole_batch(
    tmp_path,
    parent_first,
    child_change,
) -> None:
    """"""
    from src.agents.tools import write_elements_tool
    from src.config.methodology import load_methodology
    from src.journal.context import run_context
    from src.storage.models import ElementStatus
    from tests.test_validator_requirement_form import _element

    storage = _live_child_project(tmp_path)
    storage.write_element(_element(id="MOD-002", element_type="module", title="New"))
    items = [
        {"id": "MOD-001", "intent": "update", "status": "deprecated"},
        {"id": "COM-001", "intent": "update", **child_change},
    ]
    if not parent_first:
        items.reverse()
    with run_context(agent="agent:analyst"):
        result = await write_elements_tool(
            storage, load_methodology(tmp_path / "methodology.yaml"), elements=items
        )
    assert result["status"] == "ok", result
    assert result["written"] == 2
    assert storage.read_element("MOD-001").status == ElementStatus.DEPRECATED
    child = storage.read_element("COM-001")
    assert child.status == ElementStatus.DEPRECATED or child.parent == "MOD-002"


@pytest.mark.usefixtures("identified_tool_caller")
@pytest.mark.parametrize("child_id", ["COM-002", ""])
@verifies("COM-1306.check_live_children")
async def test_live_child_of_deprecated_parent_same_change_refuses_new_child(
    tmp_path,
    child_id,
) -> None:
    """"""
    from src.agents.tools import write_elements_tool
    from src.config.methodology import load_methodology
    from src.journal.context import run_context

    storage = _live_child_project(tmp_path)
    before = _live_child_files(tmp_path)
    items = [
        {"id": "MOD-001", "intent": "update", "status": "deprecated"},
        {"id": "COM-001", "intent": "update", "status": "deprecated"},
        {
            "id": child_id,
            "intent": "create",
            "aspect": "modules",
            "element_type": "component",
            "title": "New live child",
            "parent": "MOD-001",
        },
    ]
    with run_context(agent="agent:analyst"):
        result = await write_elements_tool(
            storage, load_methodology(tmp_path / "methodology.yaml"), elements=items
        )
    assert result["status"] == "error", result
    assert result["error_type"] == "live_child_of_deprecated_parent"
    assert result["written"] == 0
    assert result["live_children"]["MOD-001"]
    if child_id:
        assert child_id in result["message"]
    assert _live_child_files(tmp_path) == before


@pytest.mark.parametrize("tool_name", ["write_element", "write_elements"])
@verifies("COM-1306.check_live_children")
def test_live_child_of_deprecated_parent_dispatch_returns_error(tmp_path, tool_name):
    """"""
    import json

    from src.journal.context import run_context
    from src.mcp.server import MCPHandler

    _live_child_project(tmp_path)
    before = _live_child_files(tmp_path)
    handler = MCPHandler(project_path=tmp_path, writable=True)
    item = {"id": "MOD-001", "intent": "update", "status": "deprecated"}
    arguments = item if tool_name == "write_element" else {"elements": [item]}
    with run_context(agent="agent:analyst"):
        result = handler.handle_request(
            "tools/call", {"name": tool_name, "arguments": arguments}
        )
    assert result.get("isError") is True, result
    data = json.loads(result["content"][0]["text"])
    assert data["error_type"] == "live_child_of_deprecated_parent", data
    assert "COM-001" in data["message"]
    assert _live_child_files(tmp_path) == before


@pytest.mark.usefixtures("identified_tool_caller")
@pytest.mark.parametrize(
    "bad_child",
    [
        {"attributes": {"unknown": "value"}},
        {"intent": "create"},
        {"status": "unknown"},
        {"from_actor": "human:bogus"},
    ],
)
@verifies("COM-1306.check_live_children")
async def test_live_child_of_deprecated_parent_same_change_refuses_invalid_child_update(
    tmp_path, bad_child
):
    """A refused child update cannot make a parent deprecation safe."""
    from src.agents.tools import write_elements_tool
    from src.config.methodology import load_methodology
    from src.journal.context import run_context

    storage = _live_child_project(tmp_path)
    before = _live_child_files(tmp_path)
    with run_context(agent="agent:analyst"):
        result = await write_elements_tool(
            storage,
            load_methodology(tmp_path / "methodology.yaml"),
            elements=[
                {"id": "MOD-001", "intent": "update", "status": "deprecated"},
                {
                    "id": "COM-001",
                    "intent": "update",
                    "status": "deprecated",
                    **bad_child,
                },
            ],
        )
    assert result["status"] == "error", result
    assert result["error_type"] == "live_child_of_deprecated_parent"
    assert result["live_children"] == {"MOD-001": ["COM-001"]}
    assert result["written"] == 0
    assert _live_child_files(tmp_path) == before


@pytest.mark.usefixtures("identified_tool_caller")
@verifies("COM-1306.check_live_children")
async def test_live_child_of_deprecated_parent_same_change_accepts_new_replacement_and_repeated_update(
    tmp_path,
):
    """"""
    from src.agents.tools import write_elements_tool
    from src.config.methodology import load_methodology
    from src.journal.context import run_context
    from src.storage.models import ElementStatus

    storage = _live_child_project(tmp_path)
    with run_context(agent="agent:analyst"):
        result = await write_elements_tool(
            storage,
            load_methodology(tmp_path / "methodology.yaml"),
            elements=[
                {"id": "MOD-001", "intent": "update", "status": "deprecated"},
                {"id": "COM-001", "intent": "update", "parent": "MOD-002"},
                {"id": "COM-001", "intent": "update", "title": "Moved"},
                {
                    "id": "MOD-002",
                    "intent": "create",
                    "aspect": "modules",
                    "element_type": "module",
                    "title": "Replacement",
                },
            ],
        )
    assert result["status"] == "ok", result
    assert storage.read_element("MOD-001").status == ElementStatus.DEPRECATED
    child = storage.read_element("COM-001")
    assert child.title == "Moved"
    assert child.parent == "MOD-002"


@pytest.mark.usefixtures("identified_tool_caller")
@verifies("COM-1306.check_live_children")
async def test_live_child_of_deprecated_parent_refuses_create_under_deprecated_parent(
    tmp_path,
):
    """"""
    from src.agents.tools import write_element_tool
    from src.config.methodology import load_methodology
    from src.storage.models import ElementStatus

    storage = _live_child_project(tmp_path)
    for element_id in ("COM-001", "MOD-001"):
        element = storage.read_element(element_id)
        element.status = ElementStatus.DEPRECATED
        storage.write_element(element, actor="agent:analyst")
    before = _live_child_files(tmp_path)
    result = await write_element_tool(
        storage,
        load_methodology(tmp_path / "methodology.yaml"),
        intent="create",
        aspect="modules",
        element_type="component",
        title="Live child",
        parent="MOD-001",
    )
    assert result["status"] == "error", result
    assert result["error_type"] == "live_child_of_deprecated_parent"
    assert _live_child_files(tmp_path) == before


@verifies("COM-1306.check_live_children")
def test_validate_live_child_of_deprecated_parent_flags_fixture_children(
    tmp_path,
) -> None:
    """

    WID-013/CON-004, WID-099/CON-041/CON-042 and WID-041/CON-113: all four
    live children of deprecated widgets are flagged, each naming its parent.
    """
    from src.storage.models import ElementStatus
    from tests.test_validator_requirement_form import _element, _run

    dep = ElementStatus.DEPRECATED
    report = _run(
        tmp_path,
        _element(id="WID-013", element_type="module", title="A", status=dep),
        _element(id="CON-004", title="A1", parent="WID-013"),
        _element(id="WID-099", element_type="module", title="B", status=dep),
        _element(id="CON-041", title="B1", parent="WID-099"),
        _element(id="CON-042", title="B2", parent="WID-099"),
        _element(id="WID-041", element_type="module", title="C", status=dep),
        _element(id="CON-113", title="C1", parent="WID-041"),
    )
    hits = {
        e.element_id: e.message
        for e in report.errors
        if "live_child_of_deprecated_parent" in e.message
    }
    assert set(hits) == {"CON-004", "CON-041", "CON-042", "CON-113"}
    assert "WID-013" in hits["CON-004"]
    assert "WID-099" in hits["CON-041"]
    assert "WID-041" in hits["CON-113"]


@verifies("COM-1306.check_live_children")
def test_validate_live_child_of_deprecated_parent_flags_none_when_all_live(
    tmp_path,
) -> None:
    """"""
    from tests.test_validator_requirement_form import _element, _run

    report = _run(
        tmp_path,
        _element(id="WID-013", element_type="module", title="A"),
        _element(id="CON-004", title="A1", parent="WID-013"),
        _element(id="CON-041", title="B1", parent="WID-013"),
    )
    assert not [
        e for e in report.errors if "live_child_of_deprecated_parent" in e.message
    ]
