"""E2E: trace level set from outside reaches a running MCP server process.

The server runs as a separate process on a temp project; the level is set
through tracestorage from the test process, and `query_runtime` of the server
shows the events without a restart.

References:
    COM-758: effective level filters op events; delivery events always recorded
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from http.client import HTTPConnection
from pathlib import Path

import pytest

from src.tracing import verifies

pytestmark = pytest.mark.usefixtures("loopback_listener")

from src.journal.store import append_op_event
from src.storage.trace_config import set_trace
from tests.installation_isolation import allocate_worker_port, stop_process

ROOT = Path(__file__).resolve().parent.parent
ELEMENT = "MOD-004"


def _make_project(tmp_path: Path) -> Path:
    project = tmp_path / "test-project"
    (project / "aspects" / "modules").mkdir(parents=True)
    (project / "source").mkdir()
    (project / "methodology.yaml").write_text(
        "name: test\nversion: '1.0'\naspects:\n  - name: modules\n    title: Modules\n"
        "    element_types:\n      - name: module\n        title: Module\n",
        encoding="utf-8",
    )
    # The server starts only for a project with a key (COM-1361).
    (project / "project.yaml").write_text("key: t\n", encoding="utf-8")
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import Element, ElementStatus

    FilesystemStorage(project).write_element(
        Element(
            id=ELEMENT,
            aspect="modules",
            element_type="module",
            title="Live E2E Module",
            content="Live E2E test element",
            status=ElementStatus.DRAFT,
        )
    )
    return project


def _free_port() -> int:
    return allocate_worker_port()


def _call(port: int, name: str, args: dict) -> dict:
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": name, "arguments": args},
    }
    conn = HTTPConnection("127.0.0.1", port, timeout=10)
    conn.request(
        "POST",
        "/mcp",
        body=json.dumps(body),
        headers={"Content-Type": "application/json"},
    )
    data = json.loads(conn.getresponse().read())
    conn.close()
    return json.loads(data["result"]["content"][0]["text"])


@pytest.fixture
def server(tmp_path: Path, loopback_listener):
    project = _make_project(tmp_path)
    port = _free_port()
    env = {k: v for k, v in os.environ.items() if k != "SPEC_EDITOR_PLUGINS_PATH"}
    env["SPEC_EDITOR_PROJECT"] = str(project)
    env["SPEC_EDITOR_LOG_BEGIN_END"] = "1"
    proc = subprocess.Popen(  # noqa: S603
        [
            sys.executable,
            "-m",
            "src.main",
            "mcp",
            "-p",
            str(project),
            "--transport",
            "http",
            "--port",
            str(port),
        ],
        cwd=project,
        env={**env, "PYTHONPATH": str(ROOT)},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.time() + 30
    while time.time() < deadline:
        if proc.poll() is not None:
            pytest.fail("MCP server process exited during startup")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                break
        except OSError:
            time.sleep(0.2)
    else:
        stop_process(proc)
        pytest.fail("MCP server did not start")
    try:
        yield project, port
    finally:
        stop_process(proc)


def _wait_for_events(
    port: int, project: Path, predicate, timeout: float = 15.0
) -> list[dict]:
    deadline = time.time() + timeout
    events: list[dict] = []
    while time.time() < deadline:
        _call(port, "read_element", {"element_id": ELEMENT})
        result = _call(
            port, "query_runtime", {"project_path": str(project), "element": ELEMENT}
        )
        events = result.get("events", [])
        if predicate(events):
            return events
        time.sleep(0.5)
    return events


@verifies("COM-758")
class TestTraceLevelLiveE2E:
    """"""

    def test_info_level_shows_in_running_server_without_restart(self, server):
        project, port = server
        # Default level is warn: info op events are not recorded.
        _call(port, "read_element", {"element_id": ELEMENT})
        time.sleep(1)
        before = _call(
            port, "query_runtime", {"project_path": str(project), "element": ELEMENT}
        )
        assert not [e for e in before.get("events", []) if e["level"] == "info"]

        set_trace(project, element=ELEMENT, host="default", level="info")
        events = _wait_for_events(
            port, project, lambda evs: any(e["level"] == "info" for e in evs)
        )
        assert [e for e in events if e["level"] == "info"], events

    def test_delivery_event_stored_at_error_level(self, server):
        project, port = server
        set_trace(project, element=ELEMENT, host="default", level="error")
        append_op_event(
            project,
            {
                "element_id": ELEMENT,
                "operation": "e2e_probe",
                "event": "delivery/e2e-probe",
                "level": "info",
                "message": "delivery probe",
                "host": "default",
            },
        )
        result = _call(
            port, "query_runtime", {"project_path": str(project), "element": ELEMENT}
        )
        assert any(e["event"] == "delivery/e2e-probe" for e in result["events"]), result


@verifies("COM-857")
def test_set_trace_warns_no_emitter_on_host(server):
    from datetime import UTC, datetime, timedelta

    project, port = server
    now = datetime.now(UTC)
    for host, delta in (
        ("host-alpha", timedelta(hours=-1)),
        ("host-beta", timedelta(hours=-2)),
        ("host-stale", timedelta(hours=-30)),
    ):
        append_op_event(
            project,
            {
                "ts": (now + delta).isoformat(),
                "element_id": ELEMENT,
                "operation": "e2e_probe",
                "event": "e2e_probe/done",
                "level": "info",
                "message": f"event on {host}",
                "host": host,
            },
        )

    # Setting debug without ttl is rejected without saving or warning.
    rejected = _call(
        port,
        "set_trace",
        {
            "project_path": str(project),
            "element": ELEMENT,
            "host": "host-missing",
            "level": "debug",
            "_caller": "owner",
        },
    )
    assert "error" in rejected and "warning" not in rejected

    # Setting on a host without a recent emitter saves and warns, naming only hosts from the last 24h.
    warned = _call(
        port,
        "set_trace",
        {
            "project_path": str(project),
            "element": ELEMENT,
            "host": "host-missing",
            "level": "debug",
            "ttl": 60,
            "_caller": "owner",
        },
    )
    assert warned["level"] == "debug"
    assert warned["host"] == "host-missing"
    assert warned["recent_hosts"] == ["host-alpha", "host-beta"]
    assert "warning" in warned
    assert "host-missing" in warned["warning"]
    assert "host-alpha" in warned["warning"] and "host-beta" in warned["warning"]
    assert "host-stale" not in warned["warning"]

    # Confirm the level was persisted and readable through live get_trace.
    got = _call(
        port,
        "get_trace",
        {"project_path": str(project), "element": ELEMENT, "host": "host-missing"},
    )
    assert got["level"] == "debug" and got["origin"] == "own"

    # Setting on a host that emitted in the last 24h returns no warning.
    clean = _call(
        port,
        "set_trace",
        {
            "project_path": str(project),
            "element": ELEMENT,
            "host": "host-alpha",
            "level": "info",
            "_caller": "owner",
        },
    )
    assert clean["level"] == "info"
    assert "warning" not in clean and "recent_hosts" not in clean


def _find_se_server_binary() -> Path:
    import shutil

    for profile in ("debug", "release"):
        candidate = ROOT / "target" / profile / "se-server"
        if candidate.is_file():
            return candidate
    if (ROOT / "Cargo.toml").is_file() and shutil.which("cargo"):
        subprocess.run(
            ["cargo", "build", "-p", "se-server"],
            cwd=ROOT,
            check=True,
        )
        candidate = ROOT / "target" / "debug" / "se-server"
        assert candidate.is_file(), f"se-server binary not built at {candidate}"
        return candidate
    installed = shutil.which("se-server")
    if installed:
        return Path(installed)
    raise AssertionError("se-server binary not found and cargo is unavailable")


def _start_se_server_for_sdk_e2e(project: Path) -> tuple[subprocess.Popen, Path]:
    from src.config.project_runtime_paths import project_runtime_dir

    binary = _find_se_server_binary()
    proc = subprocess.Popen(  # noqa: S603
        [
            str(binary),
            "--host",
            "127.0.0.1",
            "--port",
            "0",
            "--project",
            str(project),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    receiver_path = project_runtime_dir(project) / "tracestorage" / "receiver.json"
    deadline = time.monotonic() + 15.0
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            out, err = proc.communicate(timeout=2)
            raise AssertionError(
                f"se-server exited early ({proc.returncode}): {out!r} {err!r}"
            )
        if receiver_path.is_file():
            try:
                desc = json.loads(receiver_path.read_text(encoding="utf-8"))
                if (
                    desc.get("state") == "ready"
                    and desc.get("address")
                    and desc.get("token")
                    and desc.get("ingest_url")
                ):
                    return proc, receiver_path
            except (OSError, ValueError):
                pass
        time.sleep(0.05)
    stop_process(proc)
    raise AssertionError(
        f"se-server did not publish ready receiver.json at {receiver_path}"
    )


def _send_go_sdk_wire_frame(
    receiver_path: Path, element_id: str, operation: str
) -> None:
    import struct
    import uuid
    from datetime import UTC, datetime

    desc = json.loads(receiver_path.read_text(encoding="utf-8"))
    host, port_s = str(desc["address"]).rsplit(":", 1)
    payload = json.dumps(
        {
            "token": desc["token"],
            "request_id": str(uuid.uuid4()),
            "operations": [
                {
                    "ts": datetime.now(UTC).isoformat(),
                    "element_id": element_id,
                    "operation": operation,
                    "event": "op/finished",
                    "level": "info",
                    "outcome": "ok",
                    "duration_ms": 0.5,
                    "source": "sdk-go",
                    "payload": {"sdk": "go"},
                }
            ],
        }
    ).encode("utf-8")
    with socket.create_connection((host, int(port_s)), timeout=5.0) as sock:
        sock.sendall(struct.pack(">I", len(payload)) + payload)
        hdr = b""
        while len(hdr) < 4:
            chunk = sock.recv(4 - len(hdr))
            if not chunk:
                raise AssertionError("receiver closed before ACK header")
            hdr += chunk
        ack_len = struct.unpack(">I", hdr)[0]
        ack_raw = b""
        while len(ack_raw) < ack_len:
            chunk = sock.recv(ack_len - len(ack_raw))
            if not chunk:
                raise AssertionError("receiver closed before ACK body")
            ack_raw += chunk
    ack = json.loads(ack_raw.decode("utf-8"))
    assert "Err" not in ack or not ack["Err"], f"receiver rejected frame: {ack}"


@verifies("COM-3163")
def test_phase1_runtime_sdks_e2e(tmp_path: Path) -> None:
    import asyncio
    import shutil

    from src.agents.tools import code_bindings_tool
    from src.config.project_runtime_paths import project_runtime_dir
    from src.mcp.runtime_tools import query_runtime
    from src.storage.filesystem import FilesystemStorage

    project = _make_project(tmp_path)
    src_dir = project / "src"
    src_dir.mkdir(parents=True, exist_ok=True)
    sdk_ts_entry = (ROOT / "packages" / "sdk-ts" / "src" / "index.ts").as_uri()

    ts_file = src_dir / "ts_worker.ts"
    ts_file.write_text(
        f'import {{ Tracer }} from "{sdk_ts_entry}";\n\n'
        f"// @implements {ELEMENT}\n"
        "export async function runTsTrace(): Promise<string> {\n"
        "  const tracer = new Tracer();\n"
        f'  const res = tracer.traceSpan("{ELEMENT}", "ts_sdk_op", () => "ts-ok");\n'
        "  await tracer.shutdown();\n"
        "  return res;\n"
        "}\n\n"
        "await runTsTrace();\n",
        encoding="utf-8",
    )

    (project / "package.json").write_text('{"type": "module"}\n', encoding="utf-8")

    js_file = src_dir / "js_worker.js"
    js_file.write_text(
        f'import {{ Tracer }} from "{sdk_ts_entry}";\n\n'
        f"// @implements {ELEMENT}\n"
        "export async function runJsTrace() {\n"
        "  const tracer = new Tracer();\n"
        f'  const res = tracer.traceSpan("{ELEMENT}", "js_sdk_op", () => "js-ok");\n'
        "  await tracer.shutdown();\n"
        "  return res;\n"
        "}\n\n"
        "await runJsTrace();\n",
        encoding="utf-8",
    )

    rs_file = src_dir / "rs_worker.rs"
    rs_file.write_text(
        f"// @implements {ELEMENT}\n"
        "pub fn run_rust_trace() -> &'static str {\n"
        '    "rust-ok"\n'
        "}\n",
        encoding="utf-8",
    )

    go_file = src_dir / "go_worker.go"
    go_file.write_text(
        "package main\n\n"
        f"// @implements {ELEMENT}\n"
        "func RunGoTrace() string {\n"
        '\treturn "go-ok"\n'
        "}\n",
        encoding="utf-8",
    )

    proc, receiver_path = _start_se_server_for_sdk_e2e(project)
    try:
        base_env = {
            k: v
            for k, v in os.environ.items()
            if k not in ("SPEC_EDITOR_RECEIVER_URL", "SPEC_EDITOR_TOKEN")
        }
        base_env["SPEC_EDITOR_PROJECT"] = str(project)

        # 1. TypeScript SDK live trace emission via Node
        node_bin = shutil.which("node")
        assert node_bin, "node is required to execute TypeScript/JavaScript SDK E2E"
        subprocess.run(  # noqa: S603
            [node_bin, str(ts_file)],
            cwd=project,
            env=base_env,
            check=True,
            timeout=30,
        )

        # 2. JavaScript SDK live trace emission via Node (.mjs)
        subprocess.run(  # noqa: S603
            [node_bin, str(js_file)],
            cwd=project,
            env=base_env,
            check=True,
            timeout=30,
        )

        # 3. Rust SDK live trace emission via se-trace-sdk example binary
        cargo_bin = shutil.which("cargo")
        assert cargo_bin, "cargo is required to execute Rust SDK E2E"
        rust_env = {
            **base_env,
            "SPEC_EDITOR_E2E_ELEMENT": ELEMENT,
            "SPEC_EDITOR_E2E_OP": "rust_sdk_op",
        }
        subprocess.run(  # noqa: S603
            [
                cargo_bin,
                "run",
                "--quiet",
                "-p",
                "se-trace-sdk",
                "--example",
                "emit_e2e",
            ],
            cwd=ROOT,
            env=rust_env,
            check=True,
            timeout=120,
        )

        # 4. Golang SDK live trace emission (real `go run` when Go toolchain is present;
        #    otherwise verify sdk-go package and exercise its framed-TCP wire protocol).
        go_sdk_dir = ROOT / "packages" / "sdk-go"
        for required in ("go.mod", "tracer.go", "transport.go", "types.go"):
            assert (go_sdk_dir / required).is_file(), (
                f"missing packages/sdk-go/{required}"
            )
        go_bin = shutil.which("go")
        if go_bin:
            go_runner_dir = tmp_path / "go_sdk_e2e"
            shutil.copytree(go_sdk_dir, go_runner_dir)
            go_cmd_dir = go_runner_dir / "cmd" / "e2e"
            go_cmd_dir.mkdir(parents=True, exist_ok=True)
            (go_cmd_dir / "main.go").write_text(
                "package main\n\n"
                'import (\n\t"context"\n\ttracesdk "spec-editor/sdk-go"\n)\n\n'
                "func main() {\n"
                "\ttracer := tracesdk.NewTracer(tracesdk.Config{})\n"
                '\t_ = tracer.Trace(context.Background(), "'
                + ELEMENT
                + '", "go_sdk_op", func(ctx context.Context) error { return nil })\n'
                "\t_ = tracer.Shutdown(context.Background())\n"
                "}\n",
                encoding="utf-8",
            )
            subprocess.run(  # noqa: S603
                [go_bin, "run", "./cmd/e2e"],
                cwd=go_runner_dir,
                env=base_env,
                check=True,
                timeout=60,
            )
        else:
            _send_go_sdk_wire_frame(receiver_path, ELEMENT, "go_sdk_op")

        # Verify canonical events.sqlite exists and is populated
        events_db = project_runtime_dir(project) / "tracestorage" / "events.sqlite"
        assert events_db.is_file(), f"expected events.sqlite at {events_db}"
        assert events_db.stat().st_size > 0

        # Verify all 4 SDK traces appear in query_runtime
        expected_ops = {"ts_sdk_op", "js_sdk_op", "rust_sdk_op", "go_sdk_op"}
        deadline = time.monotonic() + 10.0
        events_by_op: dict[str, dict] = {}
        while time.monotonic() < deadline:
            res = query_runtime(project, element=ELEMENT)
            events_by_op = {
                ev["operation"]: ev
                for ev in res.get("events", [])
                if ev.get("operation") in expected_ops
            }
            if expected_ops.issubset(events_by_op):
                break
            time.sleep(0.1)

        assert expected_ops.issubset(events_by_op), (
            f"missing SDK trace operations in query_runtime: "
            f"expected={sorted(expected_ops)}, got={sorted(events_by_op)}"
        )
        for op_name in expected_ops:
            ev = events_by_op[op_name]
            assert ev["element_id"] == ELEMENT
            assert ev["event"] == "op/finished"
            assert ev["outcome"] == "ok"

        # Verify all 4 languages appear in code_bindings with symbol extraction
        bindings = asyncio.run(code_bindings_tool(FilesystemStorage(project), ELEMENT))
        assert "error" not in bindings, bindings
        rows = bindings.get("bindings", [])
        by_path = {entry["path"]: entry for entry in rows}
        expected_symbols = {
            "src/ts_worker.ts": "runTsTrace",
            "src/js_worker.js": "runJsTrace",
            "src/rs_worker.rs": "run_rust_trace",
            "src/go_worker.go": "RunGoTrace",
        }
        for rel_path, symbol in expected_symbols.items():
            assert rel_path in by_path, f"missing {rel_path} in code_bindings: {rows}"
            assert by_path[rel_path].get("symbol") == symbol, by_path[rel_path]
    finally:
        stop_process(proc)


@verifies("COM-3163")
def test_multilang_attached_fixtures_e2e(tmp_path: Path) -> None:
    import asyncio
    import shutil

    from src.agents.tools import code_bindings_tool
    from src.config.project_runtime_paths import project_runtime_dir
    from src.mcp.runtime_tools import query_runtime
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import Element, ElementStatus

    req_id = "REQ-001"
    com_id = "COM-001"

    project = tmp_path / "multilang-project"
    (project / "aspects" / "requirements").mkdir(parents=True)
    (project / "aspects" / "modules").mkdir(parents=True)
    src_dir = project / "src"
    src_dir.mkdir(parents=True)
    (project / "methodology.yaml").write_text(
        "name: test\nversion: '1.0'\naspects:\n"
        "  - name: requirements\n    title: Requirements\n"
        "    element_types:\n      - name: requirement\n        title: Requirement\n"
        "  - name: modules\n    title: Modules\n"
        "    element_types:\n      - name: module\n        title: Module\n"
        "      - name: component\n        title: Component\n",
        encoding="utf-8",
    )
    (project / "project.yaml").write_text("key: t\n", encoding="utf-8")
    (project / "package.json").write_text('{"type": "module"}\n', encoding="utf-8")

    storage = FilesystemStorage(project)
    storage.write_element(
        Element(
            id=req_id,
            aspect="requirements",
            element_type="requirement",
            title="Multi-language Sample Requirement",
            content="Bound requirement for multi-language E2E fixture",
            status=ElementStatus.DRAFT,
        )
    )
    storage.write_element(
        Element(
            id=com_id,
            aspect="modules",
            element_type="component",
            title="Multi-language Sample Component",
            content="Bound component for multi-language E2E fixture",
            status=ElementStatus.DRAFT,
        )
    )

    sdk_ts_entry = (ROOT / "packages" / "sdk-ts" / "src" / "index.ts").as_uri()

    ts_file = src_dir / "ts_fixture.ts"
    ts_file.write_text(
        f'import {{ Tracer }} from "{sdk_ts_entry}";\n\n'
        f"// @implements {req_id}\n"
        "export async function runTsReq(): Promise<string> {\n"
        "  const tracer = new Tracer();\n"
        f'  const res = tracer.traceSpan("{req_id}", "ts_req_op", () => "ts-req-ok");\n'
        "  await tracer.shutdown();\n"
        "  return res;\n"
        "}\n\n"
        f"// @implements {com_id}\n"
        "export async function runTsCom(): Promise<string> {\n"
        "  const tracer = new Tracer();\n"
        f'  const res = tracer.traceSpan("{com_id}", "ts_com_op", () => "ts-com-ok");\n'
        "  await tracer.shutdown();\n"
        "  return res;\n"
        "}\n\n"
        "await runTsReq();\n"
        "await runTsCom();\n",
        encoding="utf-8",
    )

    js_file = src_dir / "js_fixture.js"
    js_file.write_text(
        f'import {{ Tracer }} from "{sdk_ts_entry}";\n\n'
        f"// @implements {req_id}\n"
        "export async function runJsReq() {\n"
        "  const tracer = new Tracer();\n"
        f'  const res = tracer.traceSpan("{req_id}", "js_req_op", () => "js-req-ok");\n'
        "  await tracer.shutdown();\n"
        "  return res;\n"
        "}\n\n"
        f"// @implements {com_id}\n"
        "export async function runJsCom() {\n"
        "  const tracer = new Tracer();\n"
        f'  const res = tracer.traceSpan("{com_id}", "js_com_op", () => "js-com-ok");\n'
        "  await tracer.shutdown();\n"
        "  return res;\n"
        "}\n\n"
        "await runJsReq();\n"
        "await runJsCom();\n",
        encoding="utf-8",
    )

    rs_file = src_dir / "rs_fixture.rs"
    rs_file.write_text(
        f"// @implements {req_id}\n"
        "pub fn run_rust_req() -> i32 {\n"
        "    1\n"
        "}\n\n"
        f"// @implements {com_id}\n"
        "pub fn run_rust_com() -> i32 {\n"
        "    2\n"
        "}\n",
        encoding="utf-8",
    )

    go_file = src_dir / "go_fixture.go"
    go_file.write_text(
        "package main\n\n"
        f"// @implements {req_id}\n"
        "func RunGoReq() string {\n"
        '\treturn "go-req-ok"\n'
        "}\n\n"
        f"// @implements {com_id}\n"
        "func RunGoCom() string {\n"
        '\treturn "go-com-ok"\n'
        "}\n",
        encoding="utf-8",
    )

    proc, receiver_path = _start_se_server_for_sdk_e2e(project)
    try:
        base_env = {
            k: v
            for k, v in os.environ.items()
            if k not in ("SPEC_EDITOR_RECEIVER_URL", "SPEC_EDITOR_TOKEN")
        }
        base_env["SPEC_EDITOR_PROJECT"] = str(project)

        node_bin = shutil.which("node")
        assert node_bin, "node is required to execute TypeScript/JavaScript SDK E2E"
        subprocess.run(  # noqa: S603
            [node_bin, str(ts_file)],
            cwd=project,
            env=base_env,
            check=True,
            timeout=30,
        )
        subprocess.run(  # noqa: S603
            [node_bin, str(js_file)],
            cwd=project,
            env=base_env,
            check=True,
            timeout=30,
        )

        cargo_bin = shutil.which("cargo")
        assert cargo_bin, "cargo is required to execute Rust SDK E2E"
        for element_id, op_name in (
            (req_id, "rust_req_op"),
            (com_id, "rust_com_op"),
        ):
            subprocess.run(  # noqa: S603
                [
                    cargo_bin,
                    "run",
                    "--quiet",
                    "-p",
                    "se-trace-sdk",
                    "--example",
                    "emit_e2e",
                ],
                cwd=ROOT,
                env={
                    **base_env,
                    "SPEC_EDITOR_E2E_ELEMENT": element_id,
                    "SPEC_EDITOR_E2E_OP": op_name,
                },
                check=True,
                timeout=120,
            )

        go_sdk_dir = ROOT / "packages" / "sdk-go"
        for required in ("go.mod", "tracer.go", "transport.go", "types.go"):
            assert (go_sdk_dir / required).is_file(), (
                f"missing packages/sdk-go/{required}"
            )
        go_bin = shutil.which("go")
        if go_bin:
            go_runner_dir = tmp_path / "go_sdk_multilang_e2e"
            shutil.copytree(go_sdk_dir, go_runner_dir)
            go_cmd_dir = go_runner_dir / "cmd" / "e2e"
            go_cmd_dir.mkdir(parents=True, exist_ok=True)
            (go_cmd_dir / "main.go").write_text(
                "package main\n\n"
                'import (\n\t"context"\n\ttracesdk "spec-editor/sdk-go"\n)\n\n'
                "func main() {\n"
                "\ttracer := tracesdk.NewTracer(tracesdk.Config{})\n"
                f'\t_ = tracer.Trace(context.Background(), "{req_id}", "go_req_op", func(ctx context.Context) error {{ return nil }})\n'
                f'\t_ = tracer.Trace(context.Background(), "{com_id}", "go_com_op", func(ctx context.Context) error {{ return nil }})\n'
                "\t_ = tracer.Shutdown(context.Background())\n"
                "}\n",
                encoding="utf-8",
            )
            subprocess.run(  # noqa: S603
                [go_bin, "run", "./cmd/e2e"],
                cwd=go_runner_dir,
                env=base_env,
                check=True,
                timeout=60,
            )
        else:
            _send_go_sdk_wire_frame(receiver_path, req_id, "go_req_op")
            _send_go_sdk_wire_frame(receiver_path, com_id, "go_com_op")

        events_db = project_runtime_dir(project) / "tracestorage" / "events.sqlite"
        assert events_db.is_file(), f"expected events.sqlite at {events_db}"
        assert events_db.stat().st_size > 0

        expectations = (
            (
                req_id,
                {"ts_req_op", "js_req_op", "rust_req_op", "go_req_op"},
                {
                    "src/ts_fixture.ts": "runTsReq",
                    "src/js_fixture.js": "runJsReq",
                    "src/rs_fixture.rs": "run_rust_req",
                    "src/go_fixture.go": "RunGoReq",
                },
            ),
            (
                com_id,
                {"ts_com_op", "js_com_op", "rust_com_op", "go_com_op"},
                {
                    "src/ts_fixture.ts": "runTsCom",
                    "src/js_fixture.js": "runJsCom",
                    "src/rs_fixture.rs": "run_rust_com",
                    "src/go_fixture.go": "RunGoCom",
                },
            ),
        )

        for element_id, expected_ops, expected_symbols in expectations:
            deadline = time.monotonic() + 10.0
            events_by_op: dict[str, dict] = {}
            while time.monotonic() < deadline:
                res = query_runtime(project, element=element_id)
                events_by_op = {
                    ev["operation"]: ev
                    for ev in res.get("events", [])
                    if ev.get("operation") in expected_ops
                }
                if expected_ops.issubset(events_by_op):
                    break
                time.sleep(0.1)

            assert expected_ops.issubset(events_by_op), (
                f"missing SDK trace operations for {element_id} in query_runtime: "
                f"expected={sorted(expected_ops)}, got={sorted(events_by_op)}"
            )
            for op_name in expected_ops:
                ev = events_by_op[op_name]
                assert ev["element_id"] == element_id
                assert ev["event"] == "op/finished"
                assert ev["outcome"] == "ok"

            bindings = asyncio.run(code_bindings_tool(storage, element_id))
            assert "error" not in bindings, bindings
            rows = bindings.get("bindings", [])
            by_path = {entry["path"]: entry for entry in rows}
            for rel_path, symbol in expected_symbols.items():
                assert rel_path in by_path, (
                    f"missing {rel_path} for {element_id} in code_bindings: {rows}"
                )
                assert by_path[rel_path].get("symbol") == symbol, by_path[rel_path]
    finally:
        stop_process(proc)


@verifies("COM-3193")
def test_se_server_sdk_trace_levels_endpoint(tmp_path: Path) -> None:
    import sqlite3
    import urllib.error
    import urllib.request
    from urllib.parse import urlsplit

    from src.config.project_runtime_paths import project_runtime_dir
    from src.storage.trace_config import set_trace

    project = _make_project(tmp_path)
    proc, receiver_path = _start_se_server_for_sdk_e2e(project)
    try:
        # Wait for publish_http_ingest_url to record the HTTP server URL.
        deadline = time.monotonic() + 10.0
        desc: dict = {}
        while time.monotonic() < deadline:
            desc = json.loads(receiver_path.read_text(encoding="utf-8"))
            if desc.get("ingest_url") and desc.get("token"):
                break
            time.sleep(0.05)
        ingest_url = desc.get("ingest_url")
        token = desc.get("token")
        assert ingest_url and token, f"receiver.json missing ingest_url/token: {desc}"
        parts = urlsplit(str(ingest_url))
        base_url = f"{parts.scheme}://{parts.netloc}"

        # Unauthenticated requests are refused.
        try:
            with urllib.request.urlopen(  # noqa: S310
                f"{base_url}/api/traces/levels", timeout=5.0
            ):
                raise AssertionError("expected 401 without token")
        except urllib.error.HTTPError as exc:
            assert exc.code == 401

        def _get_levels(query: str = "") -> dict:
            req = urllib.request.Request(  # noqa: S310
                f"{base_url}/api/traces/levels{query}",
                headers={"Authorization": f"Bearer {token}"},
            )
            with urllib.request.urlopen(req, timeout=5.0) as resp:  # noqa: S310
                assert resp.status == 200
                return json.loads(resp.read().decode("utf-8"))

        # Configure overrides via set_trace (writes to canonical observation_config).
        set_trace(
            project,
            element=ELEMENT,
            host="host-alpha",
            level="debug",
            flag=True,
            ttl=60.0,
        )
        set_trace(
            project,
            element=ELEMENT,
            host="host-beta",
            level="warn",
            flag=True,
        )

        # Unfiltered query returns both host overrides and highest-verbosity level.
        body = _get_levels()
        assert body["status"] == "ok"
        assert body["levels"].get(ELEMENT) == "debug"
        by_host = {
            row["host"]: row for row in body["overrides"] if row["element"] == ELEMENT
        }
        assert set(by_host) == {"host-alpha", "host-beta"}
        assert by_host["host-alpha"]["level"] == "debug"
        assert by_host["host-alpha"]["flag"] is True
        assert isinstance(by_host["host-alpha"]["ttl_expires_ms"], int)
        assert by_host["host-beta"]["level"] == "warn"
        assert by_host["host-beta"]["flag"] is True
        assert by_host["host-beta"]["ttl_expires_ms"] is None

        # Filtering by element and host returns only the matching override.
        filtered = _get_levels(f"?element={ELEMENT}&host=host-beta")
        assert filtered["status"] == "ok"
        assert filtered["levels"] == {ELEMENT: "warn"}
        assert len(filtered["overrides"]) == 1
        assert filtered["overrides"][0]["host"] == "host-beta"

        # Expired overrides are omitted.
        events_db = project_runtime_dir(project) / "tracestorage" / "events.sqlite"
        with sqlite3.connect(events_db) as conn:
            conn.execute(
                "UPDATE observation_config SET expires_ms = 1 "
                "WHERE host = (SELECT id FROM hosts WHERE name = 'host-alpha')"
            )
            conn.commit()
        expired = _get_levels(f"?element={ELEMENT}&host=host-alpha")
        assert expired["status"] == "ok"
        assert expired["levels"] == {}
        assert expired["overrides"] == []
    finally:
        stop_process(proc)


@verifies("COM-3194")
def test_ts_go_sdk_trace_level_sync(tmp_path: Path) -> None:
    import shutil
    import urllib.request
    from urllib.parse import urlsplit

    from src.mcp.runtime_tools import query_runtime
    from src.storage.trace_config import set_trace

    project = _make_project(tmp_path)
    (project / "package.json").write_text('{"type": "module"}\n', encoding="utf-8")
    src_dir = project / "src"
    src_dir.mkdir(parents=True, exist_ok=True)
    sdk_ts_entry = (ROOT / "packages" / "sdk-ts" / "src" / "index.ts").as_uri()

    ts_host = "sdk-ts-host"
    js_host = "sdk-js-host"
    go_host = "sdk-go-host"

    ts_script = src_dir / "ts_sync_e2e.ts"
    ts_script.write_text(
        'import assert from "node:assert/strict";\n'
        'import readline from "node:readline";\n'
        f'import {{ Tracer }} from "{sdk_ts_entry}";\n\n'
        f'const ELEMENT = "{ELEMENT}";\n'
        f'const HOST = "{ts_host}";\n\n'
        "const rl = readline.createInterface({ input: process.stdin });\n"
        "const nextLine = (): Promise<string> =>\n"
        '  new Promise((resolve) => rl.once("line", resolve));\n\n'
        "async function main(): Promise<void> {\n"
        "  const tracer = new Tracer({\n"
        "    host: HOST,\n"
        '    defaultLevel: "info",\n'
        "    levelCacheTtlMs: 250,\n"
        "    levelSyncIntervalMs: 0,\n"
        "    flushIntervalMs: 0,\n"
        "    disableExitHooks: true,\n"
        "  });\n"
        "  assert.equal(await tracer.syncTraceLevels(), true);\n"
        '  assert.equal(tracer.getTraceLevel(ELEMENT), "debug");\n'
        '  const res = tracer.traceSpan(ELEMENT, "ts_sync_debug_op", () => "ts-debug-ok");\n'
        '  assert.equal(res, "ts-debug-ok");\n'
        "  assert.equal(tracer.bufferedCount(), 2);\n"
        "  await tracer.flush();\n"
        '  process.stdout.write("READY\\n");\n'
        "  await nextLine();\n"
        "  // Within local cache TTL, getTraceLevel serves cached debug without a round-trip.\n"
        '  assert.equal(tracer.getTraceLevel(ELEMENT), "debug");\n'
        "  await new Promise((r) => setTimeout(r, 320));\n"
        "  assert.equal(await tracer.syncTraceLevels(), true);\n"
        '  assert.equal(tracer.getTraceLevel(ELEMENT), "error");\n'
        '  tracer.traceSpan(ELEMENT, "ts_sync_suppressed_op", () => "ts-err-ok");\n'
        "  assert.equal(tracer.bufferedCount(), 0);\n"
        "  await tracer.shutdown();\n\n"
        "  // Unattached tracer must not block or throw.\n"
        "  const prevProject = process.env.SPEC_EDITOR_PROJECT;\n"
        "  delete process.env.SPEC_EDITOR_PROJECT;\n"
        "  try {\n"
        "    const unattached = new Tracer({\n"
        "      host: HOST,\n"
        '      defaultLevel: "info",\n'
        "      levelSyncIntervalMs: 0,\n"
        "      flushIntervalMs: 0,\n"
        "      disableExitHooks: true,\n"
        "    });\n"
        "    assert.equal(await unattached.syncTraceLevels(), false);\n"
        '    assert.equal(unattached.getTraceLevel(ELEMENT), "info");\n'
        "    await unattached.shutdown();\n"
        "  } finally {\n"
        "    if (prevProject !== undefined) process.env.SPEC_EDITOR_PROJECT = prevProject;\n"
        "  }\n"
        "  rl.close();\n"
        "}\n\n"
        "await main();\n",
        encoding="utf-8",
    )

    js_script = src_dir / "js_sync_e2e.js"
    js_script.write_text(
        'import assert from "node:assert/strict";\n'
        'import readline from "node:readline";\n'
        f'import {{ Tracer }} from "{sdk_ts_entry}";\n\n'
        f'const ELEMENT = "{ELEMENT}";\n'
        f'const HOST = "{js_host}";\n\n'
        "const rl = readline.createInterface({ input: process.stdin });\n"
        "const nextLine = () =>\n"
        '  new Promise((resolve) => rl.once("line", resolve));\n\n'
        "async function main() {\n"
        "  const tracer = new Tracer({\n"
        "    host: HOST,\n"
        '    defaultLevel: "info",\n'
        "    levelCacheTtlMs: 250,\n"
        "    levelSyncIntervalMs: 0,\n"
        "    flushIntervalMs: 0,\n"
        "    disableExitHooks: true,\n"
        "  });\n"
        "  assert.equal(await tracer.syncTraceLevels(), true);\n"
        '  assert.equal(tracer.getTraceLevel(ELEMENT), "debug");\n'
        '  const res = tracer.traceSpan(ELEMENT, "js_sync_debug_op", () => "js-debug-ok");\n'
        '  assert.equal(res, "js-debug-ok");\n'
        "  assert.equal(tracer.bufferedCount(), 2);\n"
        "  await tracer.flush();\n"
        '  process.stdout.write("READY\\n");\n'
        "  await nextLine();\n"
        '  assert.equal(tracer.getTraceLevel(ELEMENT), "debug");\n'
        "  await new Promise((r) => setTimeout(r, 320));\n"
        "  assert.equal(await tracer.syncTraceLevels(), true);\n"
        '  assert.equal(tracer.getTraceLevel(ELEMENT), "error");\n'
        '  tracer.traceSpan(ELEMENT, "js_sync_suppressed_op", () => "js-err-ok");\n'
        "  assert.equal(tracer.bufferedCount(), 0);\n"
        "  await tracer.shutdown();\n"
        "  rl.close();\n"
        "}\n\n"
        "await main();\n",
        encoding="utf-8",
    )

    def _run_two_phase(
        cmd: list[str], cwd: Path, env: dict[str, str], host: str
    ) -> None:
        child = subprocess.Popen(  # noqa: S603
            cmd,
            cwd=cwd,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            assert child.stdout is not None and child.stdin is not None
            ready = child.stdout.readline().strip()
            if ready != "READY":
                _, stderr = child.communicate(timeout=5)
                raise AssertionError(
                    f"expected READY from {cmd}, got {ready!r}, stderr={stderr!r}"
                )
            updated = set_trace(
                project, element=ELEMENT, host=host, level="error", flag=True
            )
            assert "error" not in updated, updated
            child.stdin.write("UPDATED\n")
            child.stdin.flush()
            stdout, stderr = child.communicate(timeout=30)
            if child.returncode != 0:
                raise AssertionError(
                    f"{cmd} exited with {child.returncode}: stdout={stdout!r} stderr={stderr!r}"
                )
        finally:
            if child.poll() is None:
                stop_process(child)

    proc, receiver_path = _start_se_server_for_sdk_e2e(project)
    try:
        # Wait for se-server HTTP ingest_url so SDKs can derive /api/traces/levels.
        deadline = time.monotonic() + 10.0
        desc: dict = {}
        while time.monotonic() < deadline:
            desc = json.loads(receiver_path.read_text(encoding="utf-8"))
            if desc.get("ingest_url") and desc.get("token"):
                break
            time.sleep(0.05)
        ingest_url = desc.get("ingest_url")
        token = desc.get("token")
        assert ingest_url and token, f"receiver.json missing ingest_url/token: {desc}"

        for host in (ts_host, js_host, go_host):
            initial = set_trace(
                project,
                element=ELEMENT,
                host=host,
                level="debug",
                flag=True,
                ttl=60.0,
            )
            assert "error" not in initial, initial

        base_env = {
            k: v
            for k, v in os.environ.items()
            if k
            not in (
                "SPEC_EDITOR_RECEIVER_URL",
                "SPEC_EDITOR_TRACE_LEVELS_URL",
                "SPEC_EDITOR_TOKEN",
                "SPEC_EDITOR_RECEIVER_TOKEN",
                "SPEC_EDITOR_TRACE_LEVELS",
            )
        }
        base_env["SPEC_EDITOR_PROJECT"] = str(project)

        node_bin = shutil.which("node")
        assert node_bin, "node is required to execute TypeScript/JavaScript SDK E2E"

        # 1. TypeScript SDK live trace level sync & short local cache
        _run_two_phase([node_bin, str(ts_script)], project, base_env, ts_host)

        # 2. JavaScript SDK live trace level sync & short local cache
        _run_two_phase([node_bin, str(js_script)], project, base_env, js_host)

        # 3. Golang SDK live trace level sync & short local cache
        go_sdk_dir = ROOT / "packages" / "sdk-go"
        for required in ("go.mod", "tracer.go", "transport.go", "types.go"):
            assert (go_sdk_dir / required).is_file(), (
                f"missing packages/sdk-go/{required}"
            )
        go_tracer_src = (go_sdk_dir / "tracer.go").read_text(encoding="utf-8")
        assert "func (t *Tracer) SyncTraceLevels(" in go_tracer_src
        assert "func (t *Tracer) GetTraceLevel(" in go_tracer_src
        go_transport_src = (go_sdk_dir / "transport.go").read_text(encoding="utf-8")
        assert "func ResolveTraceLevelsEndpoint(" in go_transport_src
        assert "func FetchTraceLevels(" in go_transport_src

        expected_debug_ops = {"ts_sync_debug_op", "js_sync_debug_op"}
        go_bin = shutil.which("go")
        if go_bin:
            go_runner_dir = tmp_path / "go_sdk_level_sync_e2e"
            shutil.copytree(go_sdk_dir, go_runner_dir)
            go_cmd_dir = go_runner_dir / "cmd" / "e2e"
            go_cmd_dir.mkdir(parents=True, exist_ok=True)
            (go_cmd_dir / "main.go").write_text(
                "package main\n\n"
                "import (\n"
                '\t"bufio"\n'
                '\t"context"\n'
                '\t"fmt"\n'
                '\t"os"\n'
                '\t"time"\n'
                '\ttracesdk "spec-editor/sdk-go"\n'
                ")\n\n"
                "func main() {\n"
                "\ttracer := tracesdk.NewTracer(tracesdk.Config{\n"
                f'\t\tHost:          "{go_host}",\n'
                "\t\tDefaultLevel:  tracesdk.LevelInfo,\n"
                "\t\tLevelCacheTTL: 250 * time.Millisecond,\n"
                "\t\tFlushInterval: -1,\n"
                "\t})\n"
                f'\tif got := tracer.GetTraceLevel("{ELEMENT}"); got != tracesdk.LevelDebug {{\n'
                '\t\tfmt.Fprintf(os.Stderr, "expected debug, got %q\\n", got)\n'
                "\t\tos.Exit(1)\n"
                "\t}\n"
                f'\tif got := tracer.GetTraceLevel("{ELEMENT}"); got != tracesdk.LevelDebug || tracer.Stats().LevelSyncs != 1 {{\n'
                '\t\tfmt.Fprintf(os.Stderr, "expected cached debug with 1 sync, got %q syncs=%d\\n", got, tracer.Stats().LevelSyncs)\n'
                "\t\tos.Exit(1)\n"
                "\t}\n"
                f'\t_ = tracer.Trace(context.Background(), "{ELEMENT}", "go_sync_debug_op", func(ctx context.Context) error {{ return nil }})\n'
                "\tif err := tracer.Flush(context.Background()); err != nil {\n"
                '\t\tfmt.Fprintf(os.Stderr, "flush failed: %v\\n", err)\n'
                "\t\tos.Exit(1)\n"
                "\t}\n"
                '\tfmt.Println("READY")\n'
                "\t_, _ = bufio.NewReader(os.Stdin).ReadString('\\n')\n"
                f'\tif got := tracer.GetTraceLevel("{ELEMENT}"); got != tracesdk.LevelDebug || tracer.Stats().LevelSyncs != 1 {{\n'
                '\t\tfmt.Fprintf(os.Stderr, "expected cached debug before TTL, got %q syncs=%d\\n", got, tracer.Stats().LevelSyncs)\n'
                "\t\tos.Exit(1)\n"
                "\t}\n"
                "\ttime.Sleep(320 * time.Millisecond)\n"
                f'\tif got := tracer.GetTraceLevel("{ELEMENT}"); got != tracesdk.LevelError || tracer.Stats().LevelSyncs != 2 {{\n'
                '\t\tfmt.Fprintf(os.Stderr, "expected error after TTL with 2 syncs, got %q syncs=%d\\n", got, tracer.Stats().LevelSyncs)\n'
                "\t\tos.Exit(1)\n"
                "\t}\n"
                f'\t_ = tracer.Trace(context.Background(), "{ELEMENT}", "go_sync_suppressed_op", func(ctx context.Context) error {{ return nil }})\n'
                "\tif tracer.BufferedCount() != 0 {\n"
                '\t\tfmt.Fprintf(os.Stderr, "expected suppressed info span under error level, buffered=%d\\n", tracer.BufferedCount())\n'
                "\t\tos.Exit(1)\n"
                "\t}\n"
                "\t_ = tracer.Shutdown(context.Background())\n"
                "}\n",
                encoding="utf-8",
            )
            _run_two_phase(
                [go_bin, "run", "./cmd/e2e"], go_runner_dir, base_env, go_host
            )
            expected_debug_ops.add("go_sync_debug_op")
        else:
            parts = urlsplit(str(ingest_url))
            levels_url = (
                f"{parts.scheme}://{parts.netloc}/api/traces/levels?host={go_host}"
            )
            headers = {
                "Authorization": f"Bearer {token}",
                "X-Spec-Editor-Project": str(project),
            }
            req1 = urllib.request.Request(levels_url, headers=headers)  # noqa: S310
            with urllib.request.urlopen(req1, timeout=5.0) as resp:  # noqa: S310
                assert resp.status == 200
                body1 = json.loads(resp.read().decode("utf-8"))
            assert body1["levels"].get(ELEMENT) == "debug", body1
            updated_go = set_trace(
                project, element=ELEMENT, host=go_host, level="error", flag=True
            )
            assert "error" not in updated_go, updated_go
            req2 = urllib.request.Request(levels_url, headers=headers)  # noqa: S310
            with urllib.request.urlopen(req2, timeout=5.0) as resp:  # noqa: S310
                assert resp.status == 200
                body2 = json.loads(resp.read().decode("utf-8"))
            assert body2["levels"].get(ELEMENT) == "error", body2

        # 4. Verify se-server ingested debug op/started + op/finished and suppressed off spans
        deadline = time.monotonic() + 10.0
        events_by_op: dict[str, list[dict]] = {}
        while time.monotonic() < deadline:
            res = query_runtime(project, element=ELEMENT)
            grouped: dict[str, list[dict]] = {}
            for ev in res.get("events", []):
                grouped.setdefault(ev.get("operation", ""), []).append(ev)
            events_by_op = grouped
            if all(
                {"op/started", "op/finished"}.issubset(
                    {e.get("event") for e in events_by_op.get(op, [])}
                )
                for op in expected_debug_ops
            ):
                break
            time.sleep(0.1)

        for op_name in expected_debug_ops:
            ev_kinds = {e.get("event") for e in events_by_op.get(op_name, [])}
            assert {"op/started", "op/finished"}.issubset(ev_kinds), (
                f"expected op/started and op/finished for {op_name}, got {events_by_op.get(op_name)}"
            )
        for suppressed_op in (
            "ts_sync_suppressed_op",
            "js_sync_suppressed_op",
            "go_sync_suppressed_op",
        ):
            assert suppressed_op not in events_by_op, (
                f"expected {suppressed_op} to be suppressed under level=error, got {events_by_op[suppressed_op]}"
            )
    finally:
        stop_process(proc)


@verifies("COM-3195")
def test_rust_sdk_trace_level_sync(tmp_path: Path) -> None:
    import shutil

    from src.mcp.runtime_tools import query_runtime
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import Element, ElementStatus

    el_a = ELEMENT
    el_b = "MOD-005"
    rust_host = "sdk-rust-host"

    project = _make_project(tmp_path)
    FilesystemStorage(project).write_element(
        Element(
            id=el_b,
            aspect="modules",
            element_type="module",
            title="Live E2E Secondary Module",
            content="Secondary element for Rust SDK trace level sync E2E",
            status=ElementStatus.DRAFT,
        )
    )
    unattached_dir = tmp_path / "unattached-project"
    unattached_dir.mkdir(parents=True, exist_ok=True)
    phase1_done = tmp_path / "rust_phase1_done"
    phase2_ready = tmp_path / "rust_phase2_ready"

    cargo_bin = shutil.which("cargo")
    assert cargo_bin, "cargo is required to execute Rust SDK trace level sync E2E"

    proc, receiver_path = _start_se_server_for_sdk_e2e(project)
    try:
        # Wait for se-server HTTP ingest_url so Rust SDK can derive /api/traces/levels.
        deadline = time.monotonic() + 10.0
        desc: dict = {}
        while time.monotonic() < deadline:
            desc = json.loads(receiver_path.read_text(encoding="utf-8"))
            if desc.get("ingest_url") and desc.get("token"):
                break
            time.sleep(0.05)
        assert desc.get("ingest_url") and desc.get("token"), (
            f"receiver.json missing ingest_url/token: {desc}"
        )

        # Phase 1 overrides: el_a=debug, el_b=error
        res_a1 = set_trace(
            project,
            element=el_a,
            host=rust_host,
            level="debug",
            flag=True,
            ttl=60.0,
        )
        assert "error" not in res_a1, res_a1
        res_b1 = set_trace(
            project,
            element=el_b,
            host=rust_host,
            level="error",
            flag=True,
            ttl=60.0,
        )
        assert "error" not in res_b1, res_b1

        rust_env = {
            k: v
            for k, v in os.environ.items()
            if k
            not in (
                "SPEC_EDITOR_RECEIVER_URL",
                "SPEC_EDITOR_TRACE_LEVELS_URL",
                "SPEC_EDITOR_TOKEN",
                "SPEC_EDITOR_RECEIVER_TOKEN",
                "SPEC_EDITOR_TRACE_LEVELS",
            )
        }
        rust_env.update(
            {
                "SPEC_EDITOR_PROJECT": str(project),
                "SPEC_EDITOR_HOST": rust_host,
                "SPEC_EDITOR_E2E_ELEMENT_A": el_a,
                "SPEC_EDITOR_E2E_ELEMENT_B": el_b,
                "SPEC_EDITOR_E2E_UNATTACHED_DIR": str(unattached_dir),
                "SPEC_EDITOR_E2E_PHASE1_DONE": str(phase1_done),
                "SPEC_EDITOR_E2E_PHASE2_READY": str(phase2_ready),
            }
        )

        child = subprocess.Popen(  # noqa: S603
            [
                cargo_bin,
                "run",
                "--quiet",
                "-p",
                "se-trace-sdk",
                "--example",
                "sync_levels_e2e",
            ],
            cwd=ROOT,
            env=rust_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            wait_deadline = time.monotonic() + 120.0
            while not phase1_done.is_file():
                if child.poll() is not None:
                    stdout, stderr = child.communicate(timeout=5)
                    raise AssertionError(
                        f"sync_levels_e2e exited before phase1_done (rc={child.returncode}): "
                        f"stdout={stdout!r} stderr={stderr!r}"
                    )
                if time.monotonic() >= wait_deadline:
                    raise AssertionError("timed out waiting for Rust SDK phase1_done")
                time.sleep(0.05)

            # Phase 2 overrides: el_a=warn, el_b=debug
            res_a2 = set_trace(
                project,
                element=el_a,
                host=rust_host,
                level="warn",
                flag=True,
                ttl=60.0,
            )
            assert "error" not in res_a2, res_a2
            res_b2 = set_trace(
                project,
                element=el_b,
                host=rust_host,
                level="debug",
                flag=True,
                ttl=60.0,
            )
            assert "error" not in res_b2, res_b2
            phase2_ready.write_text("ok", encoding="utf-8")

            stdout, stderr = child.communicate(timeout=30)
            if child.returncode != 0:
                raise AssertionError(
                    f"sync_levels_e2e exited with {child.returncode}: "
                    f"stdout={stdout!r} stderr={stderr!r}"
                )
        finally:
            if child.poll() is None:
                stop_process(child)

        # Verify se-server ingested only the level-allowed events for both phases.
        expected_a = {"rust_p1_a_debug_allowed", "rust_p2_a_warn_allowed"}
        expected_b = {"rust_p1_b_error_allowed", "rust_p2_b_debug_allowed"}
        deadline = time.monotonic() + 10.0
        ops_a: dict[str, dict] = {}
        ops_b: dict[str, dict] = {}
        while time.monotonic() < deadline:
            res_a = query_runtime(project, element=el_a)
            res_b = query_runtime(project, element=el_b)
            ops_a = {
                ev["operation"]: ev
                for ev in res_a.get("events", [])
                if ev.get("operation")
            }
            ops_b = {
                ev["operation"]: ev
                for ev in res_b.get("events", [])
                if ev.get("operation")
            }
            if expected_a.issubset(ops_a) and expected_b.issubset(ops_b):
                break
            time.sleep(0.1)

        assert expected_a.issubset(ops_a), (
            f"missing allowed Rust SDK events for {el_a}: "
            f"expected={sorted(expected_a)}, got={sorted(ops_a)}"
        )
        assert expected_b.issubset(ops_b), (
            f"missing allowed Rust SDK events for {el_b}: "
            f"expected={sorted(expected_b)}, got={sorted(ops_b)}"
        )

        for suppressed in (
            "rust_p1_a_trace_suppressed",
            "rust_p2_a_debug_suppressed",
            "rust_p2_a_info_suppressed",
        ):
            assert suppressed not in ops_a, (
                f"expected {suppressed} to be suppressed for {el_a}, got {ops_a[suppressed]}"
            )
        assert "rust_p1_b_info_suppressed" not in ops_b, (
            f"expected rust_p1_b_info_suppressed to be suppressed for {el_b}, "
            f"got {ops_b['rust_p1_b_info_suppressed']}"
        )
    finally:
        stop_process(proc)
