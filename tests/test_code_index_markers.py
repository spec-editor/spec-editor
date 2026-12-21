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


@verifies("COM-3158")
def test_multilang_static_bindings(tmp_path):
    from src.code_index.bindings import _file_bindings, element_bindings
    from src.code_index.markers import DEFAULT_FILE_TYPES

    for ext in (".ts", ".tsx", ".js", ".jsx", ".rs", ".go", ".java", ".cs"):
        assert ext in DEFAULT_FILE_TYPES

    samples = {
        "service.ts": (
            "// @implements COM-101\n"
            "export abstract class OrderService {\n"
            "  // @implements COM-102.fetch\n"
            "  public async fetchOrder(id: string): Promise<void> {\n"
            '    const ignored = "@implements COM-999";\n'
            "  }\n"
            "}\n",
            [
                ("COM-101", "OrderService", "typescript"),
                ("COM-102.fetch", "fetchOrder", "typescript"),
            ],
        ),
        "Panel.tsx": (
            'export function Panel() {\n  return <div data-spec-id="UI-103" />;\n}\n',
            [("UI-103", "Panel", "tsx")],
        ),
        "helpers.js": (
            "/* @implements COM-104 */\n"
            "export const computeTotal = (items) => items.length;\n",
            [("COM-104", "computeTotal", "javascript")],
        ),
        "Widget.jsx": (
            "export function Widget() {\n"
            '  return <section data-spec-id="UI-105" />;\n'
            "}\n",
            [("UI-105", "Widget", "javascript")],
        ),
        "handler.rs": (
            "/// @implements COM-106\n"
            "#[derive(Debug)]\n"
            "pub struct OrderBook;\n"
            "// @implements COM-107\n"
            "pub async fn process_order(id: &str) {\n"
            "    // @implements COM-108\n"
            "    let _ = id;\n"
            "}\n"
            "// @implements COM-109\n"
            "impl Handler for OrderBook {}\n"
            "// @implements SRC-999\n",
            [
                ("COM-106", "OrderBook", "rust"),
                ("COM-107", "process_order", "rust"),
                ("COM-108", "process_order", "rust"),
                ("COM-109", "OrderBook", "rust"),
            ],
        ),
        "server.go": (
            "// @implements COM-110\n"
            "type Server struct{}\n"
            "// @implements COM-111\n"
            "func (s *Server) HandleRequest() {}\n"
            "// @implements COM-112\n"
            "func Start() {}\n",
            [
                ("COM-110", "Server", "go"),
                ("COM-111", "HandleRequest", "go"),
                ("COM-112", "Start", "go"),
            ],
        ),
        "OrderService.java": (
            "/**\n"
            " * @implements COM-113\n"
            " */\n"
            "public class OrderService {\n"
            "    // @implements COM-114\n"
            "    @Override\n"
            "    public static String findOrder(String id) {\n"
            "        return id;\n"
            "    }\n"
            "}\n",
            [
                ("COM-113", "OrderService", "java"),
                ("COM-114", "findOrder", "java"),
            ],
        ),
        "BillingController.cs": (
            "/// @implements COM-115\n"
            "public sealed class BillingController {\n"
            "    // @implements COM-116\n"
            "    [HttpGet]\n"
            "    public async Task<string> GetInvoiceAsync(int id) {\n"
            "        return id.ToString();\n"
            "    }\n"
            "}\n",
            [
                ("COM-115", "BillingController", "csharp"),
                ("COM-116", "GetInvoiceAsync", "csharp"),
            ],
        ),
        "native.py": (
            "from src.tracing import implements, implements_module\n"
            'implements_module("MOD-117")\n'
            '@implements("COM-118")\n'
            "def run():\n"
            "    pass\n",
            [("MOD-117", "", "python"), ("COM-118", "run", "python")],
        ),
    }

    index = {}
    known = set()
    for filename, (source, expected) in samples.items():
        path = tmp_path / filename
        path.write_text(source, encoding="utf-8")
        bindings = _file_bindings(path, tmp_path)
        assert [(b.element_id, b.symbol) for b in bindings] == [
            (eid, sym) for eid, sym, _ in expected
        ], filename
        for b in bindings:
            index.setdefault(b.element_id, []).append(b)
        for eid, sym, lang in expected:
            known.add(eid.split(".")[0])
            res = element_bindings(eid, index, known)
            assert res["bindings"] == [
                {
                    "element_id": eid,
                    "path": filename,
                    "line": index[eid][0].line,
                    "symbol": sym,
                    "language": lang,
                    "drift": "marker_present",
                }
            ]

    # Top-level unattached comment resolves to module level (None)
    assert resolve_marker_symbol("// @implements COM-200\n\npackage main\n", 1) is None


@verifies("COM-3161")
def test_phase1_python_multilang_bindings(tmp_path):
    from src.code_index.bindings import _file_bindings, element_bindings
    from src.code_index.markers import DEFAULT_FILE_TYPES

    for ext in (".ts", ".tsx", ".js", ".mjs", ".cjs", ".rs", ".go"):
        assert ext in DEFAULT_FILE_TYPES

    samples = {
        "client.ts": (
            "// @implements COM-301\n"
            "export class ApiClient {\n"
            "  // @implements COM-302.send\n"
            "  public async send(url: string): Promise<void> {\n"
            '    const literal = "@implements COM-999";\n'
            "  }\n"
            "}\n"
            "// @implements SRC-900\n",
            [
                ("COM-301", "ApiClient", "typescript"),
                ("COM-302.send", "send", "typescript"),
            ],
        ),
        "Badge.tsx": (
            'export const Badge = () => (\n  <span data-spec-id="UI-303" />\n);\n',
            [("UI-303", "Badge", "tsx")],
        ),
        "util.js": (
            "/* @implements COM-304 */\nexport function normalize(v) { return v; }\n",
            [("COM-304", "normalize", "javascript")],
        ),
        "loader.mjs": (
            "// @implements COM-305\n"
            "export async function loadConfig() { return {}; }\n",
            [("COM-305", "loadConfig", "javascript")],
        ),
        "legacy.cjs": (
            "// @implements COM-306\nfunction formatRow(row) { return String(row); }\n",
            [("COM-306", "formatRow", "javascript")],
        ),
        "engine.rs": (
            "/// @implements COM-307\n"
            "#[derive(Clone)]\n"
            "pub struct Engine;\n"
            "// @implements COM-308\n"
            "impl Runner for Engine {\n"
            "    // @implements COM-309\n"
            "    pub fn execute(&self) {}\n"
            "}\n"
            "// @implements SRC-901\n",
            [
                ("COM-307", "Engine", "rust"),
                ("COM-308", "Engine", "rust"),
                ("COM-309", "execute", "rust"),
            ],
        ),
        "worker.go": (
            "// @implements COM-310\n"
            "type Worker struct{}\n"
            "// @implements COM-311\n"
            "func (w *Worker) Run() {}\n"
            "// @implements COM-312\n"
            "func NewWorker() *Worker { return &Worker{} }\n"
            "// @implements COM-313\n"
            "const DefaultRetries = 3\n",
            [
                ("COM-310", "Worker", "go"),
                ("COM-311", "Run", "go"),
                ("COM-312", "NewWorker", "go"),
                ("COM-313", "DefaultRetries", "go"),
            ],
        ),
    }

    index = {}
    known = set()
    for filename, (source, expected) in samples.items():
        path = tmp_path / filename
        path.write_text(source, encoding="utf-8")
        bindings = _file_bindings(path, tmp_path)
        assert [(b.element_id, b.symbol) for b in bindings] == [
            (eid, sym) for eid, sym, _ in expected
        ], filename
        for b in bindings:
            index.setdefault(b.element_id, []).append(b)
        for eid, sym, lang in expected:
            known.add(eid.split(".")[0])
            res = element_bindings(eid, index, known)
            assert res["bindings"] == [
                {
                    "element_id": eid,
                    "path": filename,
                    "line": index[eid][0].line,
                    "symbol": sym,
                    "language": lang,
                    "drift": "marker_present",
                }
            ]

    assert resolve_marker_symbol("// @implements COM-399\n\npackage main\n", 1) is None


@verifies("COM-3164")
def test_phase2_jvm_dotnet_code_bindings(tmp_path):
    from src.code_index.bindings import _file_bindings, element_bindings
    from src.code_index.markers import DEFAULT_FILE_TYPES

    for ext in (".java", ".cs"):
        assert ext in DEFAULT_FILE_TYPES

    samples = {
        "SampleService.java": (
            "/**\n"
            " * @implements COM-401\n"
            " */\n"
            "public final class SampleService {\n"
            "    // @implements COM-402\n"
            "    @Override\n"
            "    public String lookup(String id) {\n"
            '        String ignored = "@implements COM-999";\n'
            "        return id;\n"
            "    }\n"
            "}\n"
            "// @implements SRC-902\n",
            [
                ("COM-401", "SampleService", "java"),
                ("COM-402", "lookup", "java"),
            ],
        ),
        "SampleController.cs": (
            "/// @implements COM-403\n"
            "public sealed class SampleController {\n"
            "    // @implements COM-404\n"
            "    [HttpGet]\n"
            "    public async Task<string> FetchAsync(int id) {\n"
            '        var ignored = "@implements COM-998";\n'
            "        return id.ToString();\n"
            "    }\n"
            "}\n"
            "// @implements SRC-903\n",
            [
                ("COM-403", "SampleController", "csharp"),
                ("COM-404", "FetchAsync", "csharp"),
            ],
        ),
    }

    index = {}
    known = set()
    for filename, (source, expected) in samples.items():
        path = tmp_path / filename
        path.write_text(source, encoding="utf-8")
        bindings = _file_bindings(path, tmp_path)
        assert [(b.element_id, b.symbol) for b in bindings] == [
            (eid, sym) for eid, sym, _ in expected
        ], filename
        for b in bindings:
            index.setdefault(b.element_id, []).append(b)
        for eid, sym, lang in expected:
            known.add(eid.split(".")[0])
            res = element_bindings(eid, index, known)
            assert res["bindings"] == [
                {
                    "element_id": eid,
                    "path": filename,
                    "line": index[eid][0].line,
                    "symbol": sym,
                    "language": lang,
                    "drift": "marker_present",
                }
            ]


@verifies("COM-3158")
def test_multilang_annotations_wrappers_and_data_files(tmp_path):
    from src.code_index.bindings import _file_bindings, element_bindings
    from src.code_index.markers import scan_multilang_bindings

    samples = {
        "order.ts": (
            "implementsModule('COM-501');\n"
            "export class OrderService {\n"
            "  @implementsDecorator('COM-502.fetch')\n"
            "  public async fetchOrder(id: string): Promise<void> {\n"
            '    const a = "// @implements COM-999";\n'
            "    const b = '<div data-spec-id=\"UI-998\" />';\n"
            "    const c = `implementsElement('COM-997', fn)`;\n"
            "  }\n"
            "}\n",
            [
                ("COM-501", 1, "", "typescript"),
                ("COM-502.fetch", 3, "fetchOrder", "typescript"),
            ],
        ),
        "Panel.tsx": (
            "export function Panel() {\n"
            "  const fake = '<div data-spec-id=\"UI-996\" />';\n"
            '  return <div data-spec-id="UI-503" />;\n'
            "}\n",
            [("UI-503", 3, "Panel", "tsx")],
        ),
        "helpers.js": (
            'export const computeTotal = implementsElement("COM-504", (items) => items.length);\n'
            "/* @implements COM-505 */\n"
            "export function formatTotal(n) {\n"
            "  return \"implementsElement('COM-995', fn)\";\n"
            "}\n",
            [
                ("COM-504", 1, "computeTotal", "javascript"),
                ("COM-505", 2, "formatTotal", "javascript"),
            ],
        ),
        "loader.mjs": (
            "// @implements COM-506\n"
            "export async function loadConfig() { return {}; }\n",
            [("COM-506", 1, "loadConfig", "javascript")],
        ),
        "legacy.cjs": (
            "/* @implements COM-507 */\n"
            "function formatRow(row) { return String(row); }\n",
            [("COM-507", 1, "formatRow", "javascript")],
        ),
        "engine.rs": (
            'se_trace_sdk::implements_module!("COM-508");\n'
            '#[implements("COM-509")]\n'
            "pub async fn process_order(id: &str) {\n"
            '    let _raw = r#"// @implements COM-994"#;\n'
            '    let _ = tracer.implements("COM-510", "step", || id);\n'
            "}\n",
            [
                ("COM-508", 1, "", "rust"),
                ("COM-509", 2, "process_order", "rust"),
                ("COM-510", 5, "process_order", "rust"),
            ],
        ),
        "server.go": (
            "// @implements COM-511\n"
            "type Server struct{}\n"
            "func (s *Server) Start() {\n"
            '    tracer.ImplementsModule("COM-512")\n'
            "    _ = `// @implements COM-993`\n"
            "}\n",
            [
                ("COM-511", 1, "Server", "go"),
                ("COM-512", 4, "Start", "go"),
            ],
        ),
        "OrderService.java": (
            '@Implements("COM-513")\n'
            "public class OrderService {\n"
            '    @Implements(value = "COM-514")\n'
            "    public static String findOrder(String id) {\n"
            '        String ignored = "@Implements(\\"COM-992\\")";\n'
            "        return id;\n"
            "    }\n"
            "}\n",
            [
                ("COM-513", 1, "OrderService", "java"),
                ("COM-514", 3, "findOrder", "java"),
            ],
        ),
        "BillingController.cs": (
            '[Implements("COM-515")]\n'
            "public sealed class BillingController {\n"
            '    [Implements("COM-516")]\n'
            "    public async Task<string> GetInvoiceAsync(int id) {\n"
            '        var ignored = @"// @implements COM-991";\n'
            "        return id.ToString();\n"
            "    }\n"
            "}\n",
            [
                ("COM-515", 1, "BillingController", "csharp"),
                ("COM-516", 3, "GetInvoiceAsync", "csharp"),
            ],
        ),
    }

    index = {}
    known = set()
    for filename, (source, expected) in samples.items():
        path = tmp_path / filename
        path.write_text(source, encoding="utf-8")
        direct = scan_multilang_bindings(source, str(path))
        via_scan = scan_markers(source, str(path))
        assert direct == via_scan, filename
        bindings = _file_bindings(path, tmp_path)
        assert [(b.element_id, b.line, b.symbol) for b in bindings] == [
            (eid, line, sym) for eid, line, sym, _ in expected
        ], filename
        for b in bindings:
            index.setdefault(b.element_id, []).append(b)
        for eid, line, sym, lang in expected:
            known.add(eid.split(".")[0])
            res = element_bindings(eid, index, known)
            assert res["bindings"] == [
                {
                    "element_id": eid,
                    "path": filename,
                    "line": line,
                    "symbol": sym,
                    "language": lang,
                    "drift": "marker_present",
                }
            ]

    data_samples = {
        "fixture.json": '{"html": "<div data-spec-id=\\"UI-801\\" />", "note": "// @implements COM-801"}',
        "config.yaml": 'marker: "// @implements COM-802"\nhtml: \'<div data-spec-id="UI-802" />\'\n',
        "settings.toml": 'note = "// @implements COM-803"\n',
        "rows.csv": 'id,html\n1,"<div data-spec-id=""UI-804"" />"\n',
        "seed.sql": "-- @implements COM-805\nINSERT INTO t VALUES ('<div data-spec-id=\"UI-805\" />');\n",
        "notes.md": '<!-- @implements COM-806 -->\n<div data-spec-id="UI-806" />\n',
    }
    for filename, source in data_samples.items():
        assert scan_multilang_bindings(source, filename) == [], filename
        assert scan_markers(source, filename) == [], filename


@verifies("COM-3158")
def test_multilang_python_jsx_non_regression(tmp_path):
    from src.code_index.bindings import _file_bindings, element_bindings
    from src.code_index.markers import scan_multilang_bindings

    py_source = (
        "from src.tracing import implements, implements_module, verifies\n"
        'implements_module("MOD-600", "SRC-600")\n'
        '@implements("COM-601", "COM-601.run")\n'
        "def run_job():\n"
        '    """@implements COM-999"""\n'
        "    return 1\n"
        '@verifies("COM-601")\n'
        "def test_run_job():\n"
        "    assert run_job() == 1\n"
    )
    py_markers = [
        (m.element_id, m.line, m.form) for m in scan_markers(py_source, "job.py")
    ]
    assert py_markers == [
        ("MOD-600", 2, "module"),
        ("COM-601", 3, "decorator"),
        ("COM-601.run", 3, "decorator"),
        ("COM-601", 7, "verifies"),
    ]
    py_path = tmp_path / "job.py"
    py_path.write_text(py_source, encoding="utf-8")
    py_bindings = _file_bindings(py_path, tmp_path)
    assert [(b.element_id, b.line, b.symbol) for b in py_bindings] == [
        ("MOD-600", 2, ""),
        ("COM-601", 3, "run_job"),
        ("COM-601.run", 3, "run_job"),
    ]

    jsx_source = (
        "export function Card() {\n"
        "  const example = '<div data-spec-id=\"UI-999\" />';\n"
        '  return <article data-spec-id="UI-602"><span data-spec-id="SRC-603" /></article>;\n'
        "}\n"
    )
    assert [
        (m.element_id, m.line, m.form)
        for m in scan_multilang_bindings(jsx_source, "Card.tsx")
    ] == [("UI-602", 3, "jsx")]
    assert [m.element_id for m in scan_markers(jsx_source)] == ["UI-602"]

    jsx_path = tmp_path / "Card.tsx"
    jsx_path.write_text(jsx_source, encoding="utf-8")
    jsx_bindings = _file_bindings(jsx_path, tmp_path)
    index = {}
    for b in (*py_bindings, *jsx_bindings):
        index.setdefault(b.element_id, []).append(b)
    res = element_bindings("UI-602", index, {"UI-602"})
    assert res["bindings"] == [
        {
            "element_id": "UI-602",
            "path": "Card.tsx",
            "line": 3,
            "symbol": "Card",
            "language": "tsx",
            "drift": "marker_present",
        }
    ]
