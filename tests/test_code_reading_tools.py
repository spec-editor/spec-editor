import asyncio
import sys
import types
from pathlib import Path

import pytest

from src.code_index import semantic_search, symbol_search
from src.code_index.folder_guard import (
    CodeReadRefusedError,
    guard_code_folder_read,
    may_read,
)
from src.code_index.reading_tools import supply_code_reading_tools
from src.config.project_registry import register_project, registry_home
from src.mcp.server import MCPHandler
from src.providers.mcp_access import build_mcp_access
from src.tracing import verifies


@verifies("COM-2826")
def test_secret_and_outside_refused(tmp_path: Path):
    """"""
    code_dir = tmp_path / "code"
    code_dir.mkdir()
    (tmp_path / "outside.py").write_text("OUTSIDE\n")
    (code_dir / "app.py").write_text("APP\n")
    secrets = [".env", "server.key", "ca.crt", "cert.pem"]
    for name in secrets:
        (code_dir / name).write_text("SECRET\n")
        (code_dir / f"link_to_{name.lstrip('.')}.txt").symlink_to(code_dir / name)
    (code_dir / "link_out.py").symlink_to(tmp_path / "outside.py")

    with pytest.raises(CodeReadRefusedError):
        guard_code_folder_read(code_dir, "../outside.py")
    with pytest.raises(CodeReadRefusedError):
        guard_code_folder_read(code_dir, ".env")

    # What a walking tool (search, symbols) would open holds nothing refused.
    read = [p.read_text() for p in code_dir.iterdir() if may_read(code_dir, p.name)]
    assert read == ["APP\n"]


@verifies("COM-2827")
def test_semantic_extra(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """"""
    code_dir = tmp_path / "code"
    code_dir.mkdir()
    (code_dir / "shop.py").write_text(
        "def process_payment(order):\n    return order\n\n\nclass Mailer:\n    pass\n"
    )
    (code_dir / ".env").write_text("def payment_secret(): pass\n")
    (code_dir / "leak.py").symlink_to(code_dir / ".env")
    (tmp_path / "outside.py").write_text("def payment_outside(): pass\n")
    (code_dir / "out.py").symlink_to(tmp_path / "outside.py")

    # Without the extra: one line, no exception.
    monkeypatch.setattr(semantic_search, "_extra_installed", lambda: False)
    answer = semantic_search.answer_semantic_search(code_dir, "payment")
    assert answer["status"] == "not_installed"
    assert answer["results"] == []
    assert "not installed" in answer["message"]
    assert "\n" not in answer["message"]

    # With it: a stand-in model, so nothing is downloaded.
    class FakeModel:
        def __init__(self, **kwargs):
            pass

        def embed(self, texts):
            return [[1.0, 0.0] if "payment" in t else [0.0, 1.0] for t in texts]

    fake = types.ModuleType("fastembed")
    fake.TextEmbedding = FakeModel
    monkeypatch.setitem(sys.modules, "fastembed", fake)
    monkeypatch.setattr(semantic_search, "_model", None)
    monkeypatch.setattr(semantic_search, "_extra_installed", lambda: True)

    answer = semantic_search.answer_semantic_search(code_dir, "payment", top_k=5)
    assert answer["status"] == "ok"
    assert answer["chunks_total"] == 2
    [match] = answer["results"]
    assert (match["rel_path"], match["symbol"], match["line"]) == (
        "shop.py",
        "process_payment",
        1,
    )
    assert match["kind"] == "function"
    assert match["score"] == 1.0


def _fixture_code(tmp_path: Path) -> Path:
    code_dir = tmp_path / "code"
    (code_dir / "pkg").mkdir(parents=True)
    (code_dir / "pkg" / "shop.py").write_text(
        "def process_payment(order):\n    return order\n"
    )
    (code_dir / "web").mkdir()
    (code_dir / "web" / "cart.ts").write_text(
        "export function addToCart(item: string): string {\n  return item;\n}\n"
    )
    (code_dir / ".env").write_text("process_payment=secret\n")
    (code_dir / "node_modules").mkdir()
    (code_dir / "node_modules" / "dep.js").write_text("process_payment\n")
    return code_dir


@pytest.fixture
def _fresh_symbols():
    symbol_search._clear_symbol_cache()
    yield
    symbol_search._clear_symbol_cache()


@verifies("COM-2825")
def test_core_only_reading_tools(tmp_path: Path, _fresh_symbols):
    """"""
    code_dir = _fixture_code(tmp_path)
    tools = supply_code_reading_tools(str(tmp_path), code_dir, plugins=[])
    assert set(tools) == {"get_file_tree", "search_code", "read_file", "search_symbol"}

    tree = asyncio.run(tools["get_file_tree"]())
    assert tree["files"] == [".env", "pkg/shop.py", "web/cart.ts"]
    assert tree["count"] == 3

    found = asyncio.run(tools["search_code"]("process_payment"))
    assert found["lines"] == [
        f"{code_dir.resolve()}/pkg/shop.py:1:def process_payment(order):"
    ]
    assert (found["matches"], found["total_matches"], found["truncated"]) == (
        1,
        1,
        False,
    )
    assert asyncio.run(tools["search_code"]("item", path="web"))["matches"] == 2
    assert asyncio.run(tools["search_code"]("item", path="web", offset=1))["lines"] == [
        f"{code_dir.resolve()}/web/cart.ts:2:  return item;"
    ]
    assert "error" in asyncio.run(tools["search_code"]("x", path=".."))

    excerpt = asyncio.run(tools["read_file"]("pkg/shop.py", start_line=2, end_line=2))
    assert excerpt["content"] == "    return order"
    assert (excerpt["start_line"], excerpt["end_line"], excerpt["total_lines"]) == (
        2,
        2,
        3,
    )
    assert asyncio.run(tools["read_file"](".env"))["content"] == ""
    assert asyncio.run(tools["read_file"]("../outside.py"))["content"] == ""

    symbols = asyncio.run(tools["search_symbol"]("process_payment"))["symbols"]
    assert [(s["name"], s["file"], s["line"]) for s in symbols] == [
        ("process_payment", "pkg/shop.py", 1)
    ]


@verifies("COM-2825")
def test_symbol_fixtures_python_and_typescript(tmp_path: Path, _fresh_symbols):
    """"""
    code_dir = _fixture_code(tmp_path)
    search = supply_code_reading_tools(str(tmp_path), code_dir, plugins=[])[
        "search_symbol"
    ]
    py = asyncio.run(search("process_payment"))["symbols"]
    ts = asyncio.run(search("addToCart"))["symbols"]
    assert [(s["name"], s["kind"], s["language"]) for s in py] == [
        ("process_payment", "function", "python")
    ]
    assert [(s["name"], s["file"], s["line"], s["language"]) for s in ts] == [
        ("addToCart", "web/cart.ts", 1, "typescript")
    ]


@verifies("COM-2825")
def test_plugin_precedence_over_core_tools(tmp_path: Path):
    """"""

    async def plugin_search(query: str) -> dict:
        return {"symbols": [{"name": "from-plugin"}]}

    class Plugin:
        def __init__(self, supplied):
            self.supplied = supplied
            self.calls: list[tuple[str, str]] = []

        def build_reengineer_tools(self, project_path: str, code_dir: str):
            self.calls.append((project_path, code_dir))
            return self.supplied

    code_dir = _fixture_code(tmp_path)
    silent, giving = Plugin(None), Plugin({"search_symbol": plugin_search})
    tools = supply_code_reading_tools(str(tmp_path), code_dir, plugins=[silent, giving])
    assert tools["search_symbol"] is plugin_search
    assert giving.calls == [(str(tmp_path), str(code_dir))]
    # The core keeps the tools the plugin did not supply.
    assert asyncio.run(tools["get_file_tree"]())["count"] == 3


@verifies("COM-1954")
def test_oss_tool_list_boundary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """"""
    monkeypatch.setenv("SPEC_EDITOR_PROFILE", "oss")
    monkeypatch.setenv("SPEC_EDITOR_HOME", str(tmp_path / "home"))
    project = tmp_path / "project"
    project.mkdir()
    (project / "project.yaml").write_text("key: shop\n")
    register_project(registry_home(), "shop", project)

    plugin_only = {
        "search_code",
        "read_file",
        "search_symbol",
        "code_at",
        "get_context_for_file",
        "annotate_code",
        "read_lints",
        "search_semantic",
    }
    for writable in (True, False):
        handler = MCPHandler(writable=writable)
        listed = {t["name"] for t in handler.handle_request("tools/list")["tools"]}
        assert not listed & plugin_only

    # The boundary is that list only: a run's allowlist keeps the code readers.
    def allowed(role: str) -> set[str]:
        access = build_mcp_access(project, role=role, http_probe=lambda url: True)
        return {*access.allowed_tools, *access.extra_allowed_tools}

    assert {
        "get_file_tree",
        "search_code",
        "read_file",
        "search_symbol",
        "search_semantic",
    } <= allowed("reengineer")
    assert {"search_code", "read_file", "search_semantic", "Read"} <= allowed("analyst")
    assert "Read" in allowed("coder")
