""" """

from src.code_index.markers import (
    resolve_marker_symbol,
    scan_comment_markers,
    scan_markers,
)
from src.tracing import implements_module, verifies

implements_module("COM-1053", "MOD-005.scan_markers")


@verifies("COM-647", note="comment and docstring forms count, captions do not.")
def test_comment_markers_exclude_captions():
    """"""
    text = (
        "// @implements COM-1.run\n"
        "# @implements COM-2\n"
        '    """@implements COM-3"""\n'
        "const inline = 1; // @implements COM-4\n"
        "const block = 1; /* @implements COM-5 */\n"
        'await present("Code panel: @implements COM-99", code);\n'
        'const caption = "@implements COM-98";\n'
    )
    assert [m.element_id for m in scan_comment_markers(text)] == [
        "COM-1.run",
        "COM-2",
        "COM-3",
        "COM-4",
        "COM-5",
    ]


def test_marker_symbol_scan_forms():
    text = (
        "# @implements COM-1, COM-2 - remark\n"
        'implements_module("MOD-3", note="module")\n'
        '@implements("COM-3", "COM-3.run", note="COM-99.fake")\n'
        "def foo():\n"
        '    """@implements COM-98"""\n'
        "    pass\n"
        '@verifies("COM-3")\n'
        "def test_foo():\n"
        "    pass\n"
    )
    got = [(m.element_id, m.line, m.form) for m in scan_markers(text, "a.py")]
    assert got == [
        ("MOD-3", 2, "module"),
        ("COM-3", 3, "decorator"),
        ("COM-3.run", 3, "decorator"),
        ("COM-3", 7, "verifies"),
    ]
    assert [
        m.element_id for m in scan_markers('<div data-spec-id="UI-4">', "a.tsx")
    ] == ["UI-4"]


def test_marker_symbol_resolution():
    text = "# @implements COM-1\ndef foo():\n    '''@implements COM-2'''\n\n# @implements COM-3\n"
    assert resolve_marker_symbol(text, 1) == "foo"
    assert resolve_marker_symbol(text, 3) == "foo"
    assert resolve_marker_symbol(text, 5) is None


@verifies("COM-2564", note="source ids cannot reach the code index, even in soft mode.")
def test_source_ids_are_never_indexed():
    """"""
    text = (
        'implements_module("SRC-1", "COM-1")\n'
        '@implements("SRC-BUG-2", "SRC-BUG-2.run", "COM-2")\n'
        "def target():\n    pass\n"
        '@verifies("SRC-3", "COM-3")\n'
        "def test_target():\n    pass\n"
    )
    assert [m.element_id for m in scan_markers(text, "a.py")] == [
        "COM-1",
        "COM-2",
        "COM-3",
    ]
    assert [
        m.element_id
        for m in scan_markers(
            '<div data-spec-id="SRC-1"><span data-spec-id="COM-1" /></div>', "a.tsx"
        )
    ] == ["COM-1"]
