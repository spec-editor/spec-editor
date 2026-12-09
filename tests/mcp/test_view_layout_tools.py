"""get_view_layout / set_view_layout (COM-1107)."""

from src.mcp import server
from src.mcp.view_layout_tools import get_view_layout, set_view_layout


def test_roundtrip_and_validation(tmp_path):
    assert get_view_layout(tmp_path, profile="flow", scope="all")["layout"] is None
    assert set_view_layout(
        tmp_path, profile="flow", scope="all", layout={"a": {"x": 1}}
    )["saved"]
    assert (tmp_path / "visual/layouts/flow/all.json").is_file()
    assert get_view_layout(tmp_path, profile="flow", scope="all")["layout"] == {
        "a": {"x": 1}
    }
    assert "error" in set_view_layout(tmp_path, profile="../x", scope="all", layout={})
    assert "error" in get_view_layout(tmp_path, profile="flow", scope="a/b")


def test_set_refused_read_only():
    assert "set_view_layout" in server._READ_ONLY_BLOCKED_TOOLS
    assert "get_view_layout" not in server._READ_ONLY_BLOCKED_TOOLS
