"""Read-only sweep of an element's description text against the code."""

from __future__ import annotations

from pathlib import Path

from data.description_code_check import check_description_against_code
from src.tracing import verifies


def _write(root: Path, rel: str, content: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def test_stale_reference_is_reported(tmp_path: Path) -> None:
    _write(tmp_path, "src/foo.py", "def bar():\n    pass\n")
    text = "\u0422\u0435\u043a\u0443\u0449\u0430\u044f \u043b\u043e\u0433\u0438\u043a\u0430: \u0441\u043c. src/foo.py, \u0444\u0443\u043d\u043a\u0446\u0438\u044f baz \u0440\u0435\u0430\u043b\u0438\u0437\u0443\u0435\u0442 \u043e\u0431\u0440\u0430\u0431\u043e\u0442\u043a\u0443.\n"

    defects = check_description_against_code(text, tmp_path)

    assert any(d.kind == "missing_symbol" and "baz" in d.reference for d in defects)


def test_missing_path_is_reported(tmp_path: Path) -> None:
    text = "\u0426\u0435\u043b\u0435\u0432\u0430\u044f \u043b\u043e\u0433\u0438\u043a\u0430: \u0438\u0437\u043c\u0435\u043d\u0438\u0442\u044c src/does_not_exist.py, \u0444\u0443\u043d\u043a\u0446\u0438\u044f run.\n"

    defects = check_description_against_code(text, tmp_path)

    assert any(d.kind == "missing_path" for d in defects)


def test_correct_description_has_no_defects(tmp_path: Path) -> None:
    _write(tmp_path, "src/foo.py", "def bar():\n    pass\n")
    text = "\u0422\u0435\u043a\u0443\u0449\u0430\u044f \u043b\u043e\u0433\u0438\u043a\u0430: \u0441\u043c. src/foo.py, \u0444\u0443\u043d\u043a\u0446\u0438\u044f bar \u0440\u0435\u0430\u043b\u0438\u0437\u0443\u0435\u0442 \u043e\u0431\u0440\u0430\u0431\u043e\u0442\u043a\u0443.\n"

    assert check_description_against_code(text, tmp_path) == []


def test_dot_directory_path_resolves_inside_a_package(tmp_path: Path) -> None:
    """REQ-243: ``.github/workflows/x.yml`` matches a template keeping its dot directory."""
    _write(
        tmp_path, "plugins/p/runs/.github/workflows/x.yml", "on: workflow_dispatch\n"
    )
    _write(tmp_path, "plugins/p/github/workflows/y.yml", "on: workflow_dispatch\n")

    assert (
        check_description_against_code("Holds .github/workflows/x.yml.\n", tmp_path)
        == []
    )
    assert [
        d.reference
        for d in check_description_against_code(
            "Holds .github/workflows/y.yml.\n", tmp_path
        )
    ] == [".github/workflows/y.yml"]


def test_no_code_change_required_skips_the_sweep(tmp_path: Path) -> None:
    text = "\u0426\u0435\u043b\u0435\u0432\u0430\u044f \u043b\u043e\u0433\u0438\u043a\u0430: \u0438\u0437\u043c\u0435\u043d\u0438\u0442\u044c src/does_not_exist.py, \u0444\u0443\u043d\u043a\u0446\u0438\u044f run.\n"

    defects = check_description_against_code(text, tmp_path, code_change_required=False)

    assert defects == []


def test_field_path_is_not_a_file_reference(tmp_path: Path) -> None:
    """COM-213, COM-233: ``task/failed.error`` is a record field, not a file."""
    text = (
        "The extracted line is written to task/failed.error and substituted "
        "into the question text.\n"
    )

    assert check_description_against_code(text, tmp_path) == []


@verifies("COM-713", note="``runtime/engine_cursor.json`` is runtime state.")
def test_runtime_state_path_is_not_a_code_reference(tmp_path: Path) -> None:
    """"""
    text = (
        "The engine keeps `runtime/engine_cursor.json` and processes events "
        "from the cursor; see src/runner.py.\n"
    )

    defects = check_description_against_code(text, tmp_path)

    assert [d.reference for d in defects if d.kind == "missing_path"] == [
        "src/runner.py"
    ]


@verifies("COM-1341", note="``ui/frontend_dist/index.html`` is release build output.")
def test_release_frontend_copy_is_not_a_code_reference(tmp_path: Path) -> None:
    """"""
    text = (
        "The release build copies the export into src/ui/frontend_dist. A release "
        "check fails the release when the built wheel has no ui/frontend_dist/index.html.\n"
    )

    assert check_description_against_code(text, tmp_path) == []


@verifies("COM-360", note="a removal requirement names the deleted files.")
def test_path_stated_as_removed_is_not_a_defect(tmp_path: Path) -> None:
    """"""
    text = (
        "The graph implementation is removed entirely: files src/agents/supervisor_graph.py "
        "and src/agents/langgraph_agent.py. Entry points work through src/runner.py.\n"
    )

    defects = check_description_against_code(text, tmp_path)

    assert [d.reference for d in defects if d.kind == "missing_path"] == [
        "src/runner.py"
    ]


@verifies(
    "COM-470",
    note='"\\u043d\\u0435 \\u043e\\u0441\\u0442\\u0430\\u0451\\u0442\\u0441\\u044f \\u043d\\u0438 X, \\u043d\\u0438 Y" claims X and Y are gone.',
)
def test_path_stated_as_no_longer_present_is_not_a_defect(tmp_path: Path) -> None:
    """"""
    text = (
        "\u041f\u043e\u0441\u043b\u0435 \u043f\u0435\u0440\u0435\u043d\u043e\u0441\u0430 \u043f\u043e\u0432\u0435\u0434\u0435\u043d\u0438\u0439 \u0432 \u0436\u0438\u0432\u043e\u0439 \u0434\u0432\u0438\u0436\u043e\u043a \u043f\u043b\u0430\u0433\u0438\u043d\u0430 \u0432 \u043f\u0443\u0431\u043b\u0438\u0447\u043d\u043e\u043c \u044f\u0434\u0440\u0435 "
        "\u043d\u0435 \u043e\u0441\u0442\u0430\u0451\u0442\u0441\u044f \u043d\u0438 `src/"
        "delivery/manager.py`, \u043d\u0438 `src/"
        "delivery/__init__.py`. "
        "\u041a\u043e\u043d\u0441\u0442\u0430\u043d\u0442\u044b \u0436\u0438\u0432\u0443\u0442 \u0432 src/live.py.\n"
    )

    defects = check_description_against_code(text, tmp_path)

    assert [d.reference for d in defects if d.kind == "missing_path"] == ["src/live.py"]


@verifies("COM-1000", note="a file the code never writes is not where")
def test_never_created_path_is_not_the_referenced_code(tmp_path: Path) -> None:
    """
    the named function lives, whether or not a stale copy is on disk."""
    _write(tmp_path, "src/ext.ts", "async function _ensureMcpJson() {}\n")
    text = (
        "In code it is the extension function `_ensureMcpJson`.\n"
        "- It never creates or rewrites `.vscode/mcp.json` when `.mcp.json` "
        "already defines `specEditor`.\n"
    )

    assert check_description_against_code(text, tmp_path) == []
    _write(tmp_path, ".vscode/mcp.json", '{"servers": {}}\n')
    assert check_description_against_code(text, tmp_path) == []


@verifies("COM-1325", note="client config files named by the adapters")
def test_client_config_paths_are_not_working_tree_paths(tmp_path: Path) -> None:
    """
    live in the user's project or home, not in this repository."""
    text = (
        "- Cursor, source: Cursor's MCP docs -- `.cursor/mcp.json`, key `mcpServers`.\n"
        "- Windsurf, source: Windsurf's MCP docs -- "
        "`~/.codeium/windsurf/mcp_config.json`, key `mcpServers`.\n"
        "See src/runner.py.\n"
    )

    defects = check_description_against_code(text, tmp_path)

    assert [d.reference for d in defects if d.kind == "missing_path"] == [
        "src/runner.py"
    ]


@verifies("COM-1322", note="the Codex CLI and Gemini CLI adapters name")
def test_home_client_config_paths_are_not_working_tree_paths(tmp_path: Path) -> None:
    """
    files in the user's home directory, not in this repository."""
    text = (
        "- Codex CLI, source: OpenAI's Codex CLI configuration docs -- "
        "`~/.codex/config.toml`, table `mcp_servers`.\n"
        "- Gemini CLI, source: Google's Gemini CLI configuration docs -- "
        "`~/.gemini/settings.json`, key `mcpServers`.\n"
        "Without the home prefix: `.codex/config.toml`, `.gemini/settings.json`.\n"
    )

    assert check_description_against_code(text, tmp_path) == []


@verifies("COM-1137", note='"The function exists in code" names no symbol')
def test_verb_after_function_is_not_a_symbol(tmp_path: Path) -> None:
    """
    ``exists``; a backticked name is still checked."""
    _write(tmp_path, "src/refusal.py", "def report_refused_status_write():\n    pass\n")
    text = (
        "Operation `report_refused_status_write` of the delivery plugin. "
        "The function exists in code (src/refusal.py, called from the delivery "
        "manager) and is not yet named by any model element.\n"
    )

    assert check_description_against_code(text, tmp_path) == []

    defects = check_description_against_code(
        "See src/refusal.py, the function `exists` reports it.\n", tmp_path
    )
    assert [d.reference for d in defects if d.kind == "missing_symbol"] == ["exists"]


@verifies("COM-1100", note='"Neither function calls an MCP tool" names no')
def test_calls_after_function_is_not_a_symbol(tmp_path: Path) -> None:
    """
    symbol ``calls``."""
    _write(tmp_path, "graph/connectRules.ts", "export function allowedRelTypes() {}\n")
    text = (
        "The function `allowedRelTypes` in `graph/connectRules.ts`. "
        "Neither function calls an MCP tool.\n"
    )

    assert check_description_against_code(text, tmp_path) == []


@verifies("COM-1298", note='"a UML class box", "the class type" name no')
def test_noun_after_class_is_not_a_symbol(tmp_path: Path) -> None:
    """
    class ``box``/``type``; a CapWords or backticked class is still checked."""
    _write(
        tmp_path,
        "src/config/diagram-types.json",
        '{"id": "class", "notation": "uml-class"}\n',
    )
    text = (
        "On the class type each node is a UML class box; the `class` entry of "
        "config/diagram-types.json carries notation uml-class.\n"
    )

    assert check_description_against_code(text, tmp_path) == []

    defects = check_description_against_code(
        "See config/diagram-types.json, class Order and class `box`.\n", tmp_path
    )
    assert [d.reference for d in defects if d.kind == "missing_symbol"] == [
        "Order",
        "box",
    ]


@verifies("COM-247", note="an example of a made-up file the description")
def test_made_up_example_path_is_not_a_stale_reference(tmp_path: Path) -> None:
    """
    says is rejected must not exist; a plain missing path still fails."""
    text = (
        "A renamed real path or a made-up file (for example src/nowhere/x.py) "
        "is still rejected.\n"
    )

    assert check_description_against_code(text, tmp_path) == []
    defects = check_description_against_code("Edit src/nowhere/x.py.\n", tmp_path)
    assert [d.kind for d in defects] == ["missing_path"]


@verifies(
    "REQ-474",
    note="``result/timing.txt`` is runner job output, not a working-tree file.",
)
def test_runner_result_output_path_is_not_a_code_reference(tmp_path: Path) -> None:
    _write(tmp_path, "scripts/test-sn1.sh", "#!/usr/bin/env bash\n")
    text = (
        "A verification on the runner records the version of the python of its job "
        "environment: the runner job writes it to result/timing.txt and "
        "scripts/test-sn1.sh writes it to the python-version file of its output directory.\n"
    )

    assert check_description_against_code(text, tmp_path) == []
