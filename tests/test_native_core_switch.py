"""Native selection, one element store and one install outcome per loop start."""

import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import textwrap
import types
from pathlib import Path

import pytest

from src import tracing
from src.journal import store
from src.tracing import implements_module, resolve_native_core, verifies

implements_module("COM-1537", "COM-1976", "COM-1999", "COM-2000")


ROOT = Path(__file__).resolve().parents[1]
OUTCOMES = [
    "native-core/installed",
    "native-core/error",
    "native-core/skipped",
    "native-core/refused",
    "native-core/absent",
]


def _project(tmp_path, body="native_core: [model]\n"):
    (tmp_path / "local.yaml").write_text(body)
    return tmp_path


def _receipt_build(tmp_path, project, receipt_revision="r", build_revision="r"):
    import hashlib

    build = tmp_path / "build"
    build.mkdir(exist_ok=True)
    module = build / "module.py"
    module.write_text("# receiving build\n")
    (build / ".blue-revision.json").write_text(json.dumps({"revision": build_revision}))
    (build / tracing.NATIVE_CORE_RECEIPT).write_text(
        json.dumps(
            {
                "version": 1,
                "revision": receipt_revision,
                "build_root": str(build.resolve()),
                "project": {"path": str(project.resolve())},
                "modules": {
                    "module": {
                        "path": "module.py",
                        "sha256": hashlib.sha256(module.read_bytes()).hexdigest(),
                    }
                },
            }
        )
    )
    return build


def _fake_control(tmp_path, monkeypatch, install=None):
    _project(tmp_path)
    build = _receipt_build(tmp_path, tmp_path)
    monkeypatch.setattr(tracing, "_native_core_build_root", lambda: build)
    monkeypatch.setattr(tracing, "_native_core_journaled", set())
    monkeypatch.setattr(tracing, "_native_core_selected", {})
    bridge = types.ModuleType("spec_editor_core_bridge")
    bridge.__spec__ = importlib.machinery.ModuleSpec(bridge.__name__, None)
    bridge.install_core = install or (
        lambda selected, **kwargs: {
            "installed": sorted(selected),
            "replaced": ["refresh_if_changed"],
            "refused_by_guard": [],
        }
    )
    monkeypatch.setitem(sys.modules, bridge.__name__, bridge)
    return build


def test_nothing_selected_does_not_import_bridge(tmp_path, monkeypatch):
    import builtins
    import threading

    main_tid = threading.get_ident()
    imports = []
    real_import = builtins.__import__

    def track(name, *args, **kwargs):
        if threading.get_ident() == main_tid:
            imports.append(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", track)
    assert resolve_native_core(_project(tmp_path, ""), env={}) == frozenset()
    assert not any(name.startswith("spec_editor_core") for name in imports)
    assert not store.load_events(tmp_path, kinds=OUTCOMES)


@pytest.mark.parametrize("bad", ["all", "journal-cache", "1", "true", "yes", "nope"])
def test_unsafe_env_value_refused(tmp_path, bad):
    with pytest.raises(ValueError, match="allowed: model"):
        resolve_native_core(_project(tmp_path), env={"SPEC_EDITOR_NATIVE_CORE": bad})


def test_unsafe_local_yaml_value_refused(tmp_path):
    with pytest.raises(ValueError, match="allowed: model"):
        resolve_native_core(_project(tmp_path, "native_core: [all]\n"), env={})


def test_env_overrides_local_yaml(tmp_path):
    with pytest.raises(ValueError, match="'journal-cache'"):
        resolve_native_core(
            _project(tmp_path, "native_core: [all]\n"),
            env={"SPEC_EDITOR_NATIVE_CORE": "journal-cache"},
        )


@pytest.mark.parametrize("control", [None, False])
@pytest.mark.parametrize("selection", ["", "native_core: [model]\n"])
def test_preclaim_journals_nothing(tmp_path, monkeypatch, control, selection):
    _fake_control(
        tmp_path, monkeypatch, lambda *a, **kw: pytest.fail("pre-claim installed")
    )
    _project(tmp_path, selection)
    for _ in range(2):
        assert resolve_native_core(tmp_path, env={}, control=control) == frozenset()
    assert not store.load_events(tmp_path, kinds=OUTCOMES)


def test_one_install_outcome_per_start(tmp_path, monkeypatch):
    calls = []

    def install(selected, *, confirm_live=False, build_receipt=None, extra_catalogs=()):
        calls.append((selected, confirm_live, build_receipt, extra_catalogs))
        return {
            "installed": ["model"],
            "replaced": ["refresh_if_changed"],
            "refused_by_guard": [],
        }

    build = _fake_control(tmp_path, monkeypatch, install)
    resolve_native_core(tmp_path, env={}, control=False)
    for _ in range(2):
        assert resolve_native_core(tmp_path, env={}, control=True) == {"model"}
    assert calls == [
        (frozenset({"model"}), True, build / tracing.NATIVE_CORE_RECEIPT, ())
    ]
    events = store.load_events(tmp_path, kinds=OUTCOMES)
    assert [e.kind for e in events] == ["native-core/installed"]
    assert events[0].payload["revision"] == "r"
    assert events[0].payload["replaced"] == ["refresh_if_changed"]
    assert tracing.native_core_state(tmp_path)["active"] is True


@pytest.mark.parametrize(
    "failure",
    [
        "receipt",
        "import",
        "activation",
        "signature",
        "exception",
        "empty",
        "unreported",
        "component",
    ],
)
def test_install_failure_is_one_error(tmp_path, monkeypatch, failure):
    def install(selected, *, confirm_live=False, build_receipt=None):
        if failure == "activation":
            raise RuntimeError("native-core activation refused: no access")
        if failure == "exception":
            raise OSError("cannot load index")
        if failure == "unreported":
            return None
        return {
            "installed": [] if failure == "component" else ["model"],
            "replaced": [] if failure == "empty" else ["read_element"],
        }

    build = _fake_control(tmp_path, monkeypatch, install)
    if failure == "receipt":
        (build / ".blue-revision.json").write_text('{"revision": "other"}')
    elif failure == "import":
        monkeypatch.setitem(sys.modules, "spec_editor_core_bridge", None)
    elif failure == "signature":
        sys.modules["spec_editor_core_bridge"].install_core = lambda selected: None
    for _ in range(2):
        assert resolve_native_core(tmp_path, env={}, control=True) == frozenset()
    events = store.load_events(tmp_path, kinds=OUTCOMES)
    assert [e.kind for e in events] == ["native-core/error"]
    assert events[0].payload["error"]


def _child(tmp_path, body):
    """Run the actual wheel/bridge and checkout in a fresh isolated process."""
    _project(tmp_path)
    (tmp_path / "project.yaml").write_text(
        "key: tst\nid: native-core-parity-isolated-copy\n"
    )
    (tmp_path / ".native-core-copy.json").write_text("{}\n")
    build = _receipt_build(tmp_path, tmp_path)
    env = {
        **os.environ,
        "SPEC_EDITOR_PROJECT": str(tmp_path),
        "SPEC_EDITOR_HOME": str(tmp_path / "home"),
        "SPEC_EDITOR_LOOP_STATE_DIR": str(tmp_path / "loop-state"),
        "SPEC_EDITOR_QUEUE_URL": f"file://{tmp_path / 'queue'}",
        "SPEC_EDITOR_NATIVE_CORE": "model",
        "PYTHONPATH": str(ROOT),
    }
    header, _, body = body.partition("\n")
    script = (
        textwrap.dedent("""
        import sys
        from pathlib import Path
        from unittest.mock import patch
        from src import tracing
        from src.journal import store
        from src.journal.writer import JournalWriter
        root = Path(sys.argv[1]).resolve()
        tracing.bind_process_project(root)
        tracing._native_core_build_root = lambda: root / 'build'
    """)
        + header
        + "\n"
        + textwrap.dedent(body)
    )
    result = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result


@verifies("REQ-501")
def test_model_install_rollback_keeps_python_store(tmp_path):
    """A failed conversion reports one error and leaves the prior store usable."""
    for module in ("spec_editor_core", "spec_editor_core_bridge"):
        if importlib.util.find_spec(module) is None:
            pytest.skip(
                f"missing {module} native wheel; build crates/se-core-py with maturin"
            )
    _child(
        tmp_path,
        "NATIVE = True\n"
        + """
        from src.storage import filesystem
        from spec_editor_core_bridge import contracts, model
        storage = filesystem.shared_storage(root)
        real_publish = model._publish
        def fail(storage, delta):
            real_publish(storage, delta)
            raise RuntimeError('publication failed')
        with (
            patch.object(contracts, 'verify_declarations', lambda *a, **kw: None),
            patch.object(contracts, 'allows', lambda *a, **kw: True),
            patch.object(model, '_publish', side_effect=fail),
        ):
            assert tracing.resolve_native_core(root, env={}, control=True) == set()
        assert isinstance(storage._index, dict)
        assert isinstance(storage._summary_cache, dict)
        assert not hasattr(storage, '_native_model')
        assert not model._INDEXES
        storage._rebuild_index()
        assert storage.count_all() == 0
        event, = store.load_events(root, kinds=['native-core/error', 'native-core/installed'])
        assert event.kind == 'native-core/error' and event.payload['error'] == 'publication failed', event.payload
    """,
    )


def _make_current_bridge(calls):
    def current(selected, *, confirm_live=False, build_receipt=None, extra_catalogs=()):
        calls.append((selected, confirm_live, build_receipt, extra_catalogs))
        return _reported(selected)

    return current


def _make_without_catalogs_bridge(calls):
    def without_catalogs(selected, *, confirm_live=False, build_receipt=None):
        calls.append((selected, confirm_live, build_receipt))
        return _reported(selected)

    return without_catalogs


def _bridge_signatures():
    return [_make_current_bridge, _make_without_catalogs_bridge]


def _reported(selected):
    return {
        "installed": sorted(selected),
        "replaced": ["read_element"],
        "refused_by_guard": [],
    }


@pytest.mark.parametrize(
    "make_bridge",
    _bridge_signatures(),
    ids=["current", "without_catalogs"],
)
@verifies(
    "COM-1623", note="the control process installs through each real bridge signature."
)
def test_control_only_install_real_bridge_signatures(
    tmp_path, monkeypatch, make_bridge
):
    """Each supported real bridge signature receives confirm_live=True and a Path build_receipt."""
    calls = []
    install = make_bridge(calls)
    build = _fake_control(tmp_path, monkeypatch, install)
    assert resolve_native_core(tmp_path, env={}, control=True) == {"model"}
    (call,) = calls
    selected, confirm_live, build_receipt = call[0], call[1], call[2]
    assert selected == frozenset({"model"})
    assert confirm_live is True
    assert isinstance(build_receipt, Path)
    assert build_receipt == build / tracing.NATIVE_CORE_RECEIPT
    assert [e.kind for e in store.load_events(tmp_path, kinds=OUTCOMES)] == [
        "native-core/installed"
    ]


@verifies(
    "COM-1623", note="a receipt revision differing from the build root names both."
)
def test_control_only_install_receipt_revision_mismatch(tmp_path, monkeypatch):
    """"""
    _fake_control(
        tmp_path,
        monkeypatch,
        lambda *a, **kw: pytest.fail("installed with a bad receipt"),
    )
    _receipt_build(
        tmp_path, tmp_path, receipt_revision="r-receipt", build_revision="r-build"
    )
    assert resolve_native_core(tmp_path, env={}, control=True) == frozenset()
    (event,) = store.load_events(tmp_path, kinds=OUTCOMES)
    assert event.kind == "native-core/error"
    assert "r-receipt" in event.payload["error"] and "r-build" in event.payload["error"]


@verifies("COM-1623", note="a CLI process neither installs nor fails nor journals.")
def test_control_only_install_cli_process_stays_python(tmp_path, monkeypatch):
    """"""
    _fake_control(tmp_path, monkeypatch, lambda *a, **kw: pytest.fail("CLI installed"))
    assert resolve_native_core(tmp_path, env={}, control=False) == frozenset()
    assert not store.load_events(tmp_path, kinds=OUTCOMES)


@verifies("COM-3070")
def test_dual_backend_parity_and_cutover():
    from src.native_parity import (
        CONTRACT_CATEGORIES,
        DEFAULT_CONTRACT_SUITE,
        evaluate_phase_cutover,
        resolve_contract_targets,
        run_dual_backend_parity,
    )

    # E4: black-box HTTP, JSON-RPC, storage, journal, traces, queue, slot, and done_gate contracts exist first.
    assert set(CONTRACT_CATEGORIES) == {
        "http",
        "json_rpc",
        "storage",
        "journal",
        "traces",
        "queue",
        "slot",
        "done_gate",
    }
    resolved = resolve_contract_targets(
        DEFAULT_CONTRACT_SUITE, root=ROOT, require_existing=True
    )
    assert resolved
    incomplete = {k: v for k, v in DEFAULT_CONTRACT_SUITE.items() if k != "queue"}
    with pytest.raises(ValueError, match="queue"):
        run_dual_backend_parity("rust", contract_tests=incomplete)
    with pytest.raises(FileNotFoundError, match="missing_contract.py"):
        run_dual_backend_parity(
            "rust",
            contract_tests={
                **DEFAULT_CONTRACT_SUITE,
                "queue": ("tests/missing_contract.py",),
            },
            root=ROOT,
            require_existing=True,
        )

    # E5: exact same contract suite runs against --backend=python and --backend=rust.
    invocations: list[tuple[list[str], str]] = []

    def fake_runner(cmd: list[str], env: dict[str, str]) -> int:
        invocations.append((cmd, env["SPEC_EDITOR_PARITY_BACKEND"]))
        return 0 if env["SPEC_EDITOR_PARITY_BACKEND"] == "python" else 1

    py_rc = run_dual_backend_parity("python", runner=fake_runner, root=ROOT)
    rs_rc = run_dual_backend_parity("--backend=rust", runner=fake_runner, root=ROOT)
    assert py_rc == 0
    assert rs_rc == 1
    assert len(invocations) == 2
    (py_cmd, py_env), (rs_cmd, rs_env) = invocations
    assert py_env == "python" and rs_env == "rust"
    assert "--backend=python" in py_cmd
    assert "--backend=rust" in rs_cmd
    assert [a for a in py_cmd if not a.startswith("--backend=")] == [
        a for a in rs_cmd if not a.startswith("--backend=")
    ]
    assert py_cmd[-len(resolved) :] == resolved
    with pytest.raises(ValueError, match="unsupported backend"):
        run_dual_backend_parity("native", runner=fake_runner)

    # E6: phase cutover requires 100% parity + RSS, p90 latency, and 24-32 core concurrency.
    passing_server = {
        "phase": "se-server",
        "rss_mb": 210.0,
        "baseline_rss_mb": 6120.0,
        "p90_latency_ms": 18.5,
        "baseline_p90_latency_ms": 20.0,
        "concurrency_cores": 24,
        "concurrency_passed": True,
        "real_data": True,
        "parity_pass_rate": 1.0,
        "failed_requests": 0,
    }
    assert evaluate_phase_cutover(True, passing_server) is True
    assert evaluate_phase_cutover(False, passing_server) is False
    assert (
        evaluate_phase_cutover(True, {**passing_server, "parity_pass_rate": 0.99})
        is False
    )
    assert evaluate_phase_cutover(True, {**passing_server, "rss_mb": 300.0}) is False
    assert (
        evaluate_phase_cutover(True, {**passing_server, "p90_latency_ms": 120.0})
        is False
    )
    assert (
        evaluate_phase_cutover(True, {**passing_server, "p90_latency_ms": 22.0})
        is False
    )
    assert (
        evaluate_phase_cutover(True, {**passing_server, "concurrency_cores": 16})
        is False
    )
    assert (
        evaluate_phase_cutover(True, {**passing_server, "concurrency_cores": 32})
        is True
    )
    assert (
        evaluate_phase_cutover(True, {**passing_server, "concurrency_passed": False})
        is False
    )
    assert evaluate_phase_cutover(True, {**passing_server, "real_data": False}) is False
    assert (
        evaluate_phase_cutover(True, {**passing_server, "failed_requests": 1}) is False
    )
    assert evaluate_phase_cutover(True, {}) is False

    passing_loop = {
        "phase": "se-loop",
        "rss_mb": 110.0,
        "p90_latency_ms": 15.0,
        "concurrency_cores": 32,
        "concurrency_passed": True,
        "cpu_pct": 3.2,
        "real_data": True,
    }
    assert evaluate_phase_cutover(True, passing_loop) is True
    assert evaluate_phase_cutover(True, {**passing_loop, "rss_mb": 155.0}) is False
    assert evaluate_phase_cutover(True, {**passing_loop, "cpu_pct": 5.5}) is False


@verifies("COM-3070")
def test_se_server_parity_and_cutover_gate():
    from src.native_parity import (
        CONTRACT_CATEGORIES,
        DEFAULT_CONTRACT_SUITE,
        SE_SERVER_CATEGORIES,
        evaluate_phase_cutover,
        resolve_contract_targets,
        run_dual_backend_parity,
    )

    assert set(SE_SERVER_CATEGORIES) == {
        "http",
        "json_rpc",
        "storage",
        "journal",
        "traces",
    }
    assert set(SE_SERVER_CATEGORIES).issubset(CONTRACT_CATEGORIES)
    resolved = resolve_contract_targets(
        DEFAULT_CONTRACT_SUITE,
        categories=SE_SERVER_CATEGORIES,
        root=ROOT,
        require_existing=True,
    )
    assert DEFAULT_CONTRACT_SUITE["traces"][0] in resolved

    missing_traces = {k: v for k, v in DEFAULT_CONTRACT_SUITE.items() if k != "traces"}
    with pytest.raises(ValueError, match="traces"):
        run_dual_backend_parity(
            "rust",
            contract_tests=missing_traces,
            categories=SE_SERVER_CATEGORIES,
        )

    invocations: list[tuple[list[str], str]] = []

    def fake_runner(cmd: list[str], env: dict[str, str]) -> int:
        invocations.append((cmd, env["SPEC_EDITOR_PARITY_BACKEND"]))
        return 0

    assert (
        run_dual_backend_parity(
            "python",
            categories=SE_SERVER_CATEGORIES,
            runner=fake_runner,
            root=ROOT,
            require_existing=True,
        )
        == 0
    )
    assert (
        run_dual_backend_parity(
            "rust",
            categories=SE_SERVER_CATEGORIES,
            runner=fake_runner,
            root=ROOT,
            require_existing=True,
        )
        == 0
    )
    (py_cmd, py_env), (rs_cmd, rs_env) = invocations
    assert py_env == "python" and rs_env == "rust"
    assert [a for a in py_cmd if not a.startswith("--backend=")] == [
        a for a in rs_cmd if not a.startswith("--backend=")
    ]
    assert py_cmd[-len(resolved) :] == resolved

    passing = {
        "phase": "se-server",
        "rss_mb": 240.0,
        "p90_latency_ms": 19.0,
        "concurrency_cores": 24,
        "concurrency_passed": True,
        "real_data": True,
        "parity_pass_rate": 1.0,
        "failed_requests": 0,
        "parity_categories": SE_SERVER_CATEGORIES,
    }
    assert evaluate_phase_cutover(True, passing) is True
    assert evaluate_phase_cutover(False, passing) is False
    assert evaluate_phase_cutover(True, {**passing, "rss_mb": 300.0}) is False
    assert evaluate_phase_cutover(True, {**passing, "real_data": False}) is False
    without_real_data = {k: v for k, v in passing.items() if k != "real_data"}
    assert evaluate_phase_cutover(True, without_real_data) is False
    assert (
        evaluate_phase_cutover(
            True,
            {
                **passing,
                "parity_categories": ("http", "json_rpc", "storage", "journal"),
            },
        )
        is False
    )


@verifies("COM-3070")
def test_se_loop_parity_and_cutover_gate():
    from src.native_parity import (
        CONTRACT_CATEGORIES,
        DEFAULT_CONTRACT_SUITE,
        SE_LOOP_CATEGORIES,
        evaluate_phase_cutover,
        resolve_contract_targets,
        run_dual_backend_parity,
    )

    assert set(SE_LOOP_CATEGORIES) == {"queue", "slot", "done_gate"}
    assert set(SE_LOOP_CATEGORIES).issubset(CONTRACT_CATEGORIES)
    resolved = resolve_contract_targets(
        DEFAULT_CONTRACT_SUITE,
        categories=SE_LOOP_CATEGORIES,
        root=ROOT,
        require_existing=True,
    )
    for cat in SE_LOOP_CATEGORIES:
        assert DEFAULT_CONTRACT_SUITE[cat][0] in resolved

    for missing_cat in ("slot", "done_gate"):
        incomplete = {
            k: v for k, v in DEFAULT_CONTRACT_SUITE.items() if k != missing_cat
        }
        with pytest.raises(ValueError, match=missing_cat):
            run_dual_backend_parity(
                "rust",
                contract_tests=incomplete,
                categories=SE_LOOP_CATEGORIES,
            )

    invocations: list[tuple[list[str], str]] = []

    def fake_runner(cmd: list[str], env: dict[str, str]) -> int:
        invocations.append((cmd, env["SPEC_EDITOR_PARITY_BACKEND"]))
        return 0

    assert (
        run_dual_backend_parity(
            "python",
            categories=SE_LOOP_CATEGORIES,
            runner=fake_runner,
            root=ROOT,
            require_existing=True,
        )
        == 0
    )
    assert (
        run_dual_backend_parity(
            "rust",
            categories=SE_LOOP_CATEGORIES,
            runner=fake_runner,
            root=ROOT,
            require_existing=True,
        )
        == 0
    )
    (py_cmd, py_env), (rs_cmd, rs_env) = invocations
    assert py_env == "python" and rs_env == "rust"
    assert [a for a in py_cmd if not a.startswith("--backend=")] == [
        a for a in rs_cmd if not a.startswith("--backend=")
    ]
    assert py_cmd[-len(resolved) :] == resolved

    passing = {
        "phase": "se-loop",
        "rss_mb": 110.0,
        "cpu_pct": 3.2,
        "p90_latency_ms": 15.0,
        "slots": 24,
        "concurrency_passed": True,
        "real_data": True,
        "parity_pass_rate": 1.0,
        "parity_categories": SE_LOOP_CATEGORIES,
    }
    assert evaluate_phase_cutover(True, passing) is True
    assert evaluate_phase_cutover(True, {**passing, "slots": 32}) is True
    assert evaluate_phase_cutover(False, passing) is False
    assert evaluate_phase_cutover(True, {**passing, "rss_mb": 150.0}) is False
    assert evaluate_phase_cutover(True, {**passing, "cpu_pct": 5.0}) is False
    without_cpu = {k: v for k, v in passing.items() if k != "cpu_pct"}
    assert evaluate_phase_cutover(True, without_cpu) is False
    assert evaluate_phase_cutover(True, {**passing, "slots": 16}) is False
    assert evaluate_phase_cutover(True, {**passing, "slots": 40}) is False
    assert (
        evaluate_phase_cutover(
            True, {**passing, "parity_categories": ("queue", "slot")}
        )
        is False
    )


@pytest.mark.parametrize(
    "case",
    ["control_installs", "module_hash_mismatch", "revision_mismatch", "cli_process"],
)
@verifies("COM-1623")
def test_control_only_install(tmp_path, monkeypatch, case):
    """Control-loop install verifies receipt hashes/revision; CLI stays on Python without raising."""
    import hashlib

    if case == "control_installs":
        calls = []
        install = _make_current_bridge(calls)
        build = _fake_control(tmp_path, monkeypatch, install)
        receipt_path = build / tracing.NATIVE_CORE_RECEIPT
        receipt_data = json.loads(receipt_path.read_text())
        expected_sha = hashlib.sha256((build / "module.py").read_bytes()).hexdigest()
        assert receipt_data["modules"]["module"]["sha256"] == expected_sha

        assert resolve_native_core(tmp_path, env={}, control=True) == frozenset(
            {"model"}
        )
        assert calls == [(frozenset({"model"}), True, receipt_path, ())]
        assert isinstance(calls[0][2], Path)
        (installed_event,) = store.load_events(tmp_path, kinds=OUTCOMES)
        assert installed_event.kind == "native-core/installed"
        assert installed_event.payload["components"] == ["model"]
        assert installed_event.payload["revision"] == "r"
        assert installed_event.payload["replaced"] == ["read_element"]
    elif case == "module_hash_mismatch":
        build = _fake_control(
            tmp_path,
            monkeypatch,
            lambda selected, *, confirm_live=False, build_receipt=None: pytest.fail(
                "installed despite module hash mismatch"
            ),
        )
        (build / "module.py").write_text("# modified after receipt\n")
        assert resolve_native_core(tmp_path, env={}, control=True) == frozenset()
        (hash_err,) = store.load_events(tmp_path, kinds=OUTCOMES)
        assert hash_err.kind == "native-core/error"
        assert (
            "module" in hash_err.payload["error"]
            and "differs" in hash_err.payload["error"]
        )
    elif case == "revision_mismatch":
        _fake_control(
            tmp_path,
            monkeypatch,
            lambda selected, *, confirm_live=False, build_receipt=None: pytest.fail(
                "installed despite revision mismatch"
            ),
        )
        _receipt_build(
            tmp_path,
            tmp_path,
            receipt_revision="rev-receipt",
            build_revision="rev-build",
        )
        assert resolve_native_core(tmp_path, env={}, control=True) == frozenset()
        (rev_err,) = store.load_events(tmp_path, kinds=OUTCOMES)
        assert rev_err.kind == "native-core/error"
        assert "rev-receipt" in rev_err.payload["error"]
        assert "rev-build" in rev_err.payload["error"]
    else:
        _fake_control(
            tmp_path,
            monkeypatch,
            lambda selected, *, confirm_live=False, build_receipt=None: pytest.fail(
                "CLI process must not invoke install_core"
            ),
        )
        assert resolve_native_core(tmp_path, env={}, control=False) == frozenset()
        assert resolve_native_core(tmp_path, env={}, control=None) == frozenset()
        assert tracing.native_core_state(tmp_path)["active"] is False
        assert not store.load_events(tmp_path, kinds=OUTCOMES)


@pytest.mark.parametrize(
    "variant",
    ["current", "without_catalogs", "selection_only", "unsupported_third"],
)
@verifies("COM-1623")
def test_real_bridge_signatures(tmp_path, monkeypatch, variant):
    """Fakes with real signatures (no *args/**kwargs stub): supported ones install, unsupported journal TypeError and fall back to Python."""
    import inspect

    real_install_path = (
        ROOT / "crates/se-core-py/python/spec_editor_core_bridge/install.py"
    )
    real_spec = importlib.util.spec_from_file_location(
        "_real_bridge_install_sig", real_install_path
    )
    real_mod = importlib.util.module_from_spec(real_spec)
    real_spec.loader.exec_module(real_mod)

    if variant == "current":
        calls = []
        current_fn = _make_current_bridge(calls)
        assert inspect.signature(current_fn) == inspect.signature(real_mod.install_core)
        build = _fake_control(tmp_path, monkeypatch, current_fn)
        assert resolve_native_core(tmp_path, env={}, control=True) == frozenset(
            {"model"}
        )
        assert calls == [
            (frozenset({"model"}), True, build / tracing.NATIVE_CORE_RECEIPT, ())
        ]
        assert isinstance(calls[0][2], Path)
        (ev_current,) = store.load_events(tmp_path, kinds=OUTCOMES)
        assert ev_current.kind == "native-core/installed"
        assert ev_current.payload["components"] == ["model"]
        assert ev_current.payload["replaced"] == ["read_element"]
    elif variant == "without_catalogs":
        calls = []
        task18_fn = _make_without_catalogs_bridge(calls)
        build = _fake_control(tmp_path, monkeypatch, task18_fn)
        assert resolve_native_core(tmp_path, env={}, control=True) == frozenset(
            {"model"}
        )
        assert calls == [
            (frozenset({"model"}), True, build / tracing.NATIVE_CORE_RECEIPT)
        ]
        assert isinstance(calls[0][2], Path)
        (ev_task18,) = store.load_events(tmp_path, kinds=OUTCOMES)
        assert ev_task18.kind == "native-core/installed"
    else:

        def selection_only(selected):
            return _reported(selected)

        def unsupported_third(selected, *, required_unknown_flag):
            return _reported(selected)

        unsupported_fn = (
            selection_only if variant == "selection_only" else unsupported_third
        )
        build = _fake_control(tmp_path, monkeypatch, unsupported_fn)
        receipt = build / tracing.NATIVE_CORE_RECEIPT
        with pytest.raises(TypeError, match="unexpected keyword argument"):
            unsupported_fn(
                frozenset({"model"}), confirm_live=True, build_receipt=receipt
            )
        assert resolve_native_core(tmp_path, env={}, control=True) == frozenset()
        assert tracing.native_core_state(tmp_path)["active"] is False
        (err_event,) = store.load_events(tmp_path, kinds=OUTCOMES)
        assert err_event.kind == "native-core/error"
        assert err_event.payload["exception"] == "TypeError"
        assert "unexpected keyword argument" in err_event.payload["error"]


@verifies("COM-1623", "COM-1623.install_core_in_control_process")
def test_com_1623_install_core_emits_live_observation_mark(tmp_path, monkeypatch):
    """COM-1623.install_core_in_control_process is registered and emits one live observation mark before disarming."""
    address = "COM-1623.install_core_in_control_process"
    assert resolve_native_core.__emits_op_events__ is True
    fp = tracing.current_code_fingerprint(address)
    assert fp is not None and fp != ""
    assert address in tracing._point_index

    _fake_control(tmp_path, monkeypatch)
    monkeypatch.setenv("SPEC_EDITOR_EVENT_ORIGIN", "live")
    monkeypatch.setattr(tracing, "_process_project", tmp_path)
    monkeypatch.setattr(tracing, "_armed_marks", None)

    recorded: list[tuple[str, dict]] = []
    real_emit = tracing.emit_op_event

    def capture_emit(event, level, message, payload=None, **fields):
        if event == "op/finished" and fields.get("address") == address:
            recorded.append(
                (
                    event,
                    {
                        **fields,
                        "level": level,
                        "origin": tracing.stamp_event_origin(
                            fields.get("operation", ""), {}
                        ),
                    },
                )
            )
        return real_emit(event, level, message, payload, **fields)

    monkeypatch.setattr(tracing, "emit_op_event", capture_emit)

    ok_index = tracing._point_index[address] + tracing._OK
    prev_armed = tracing._armed_state[ok_index]
    tracing._armed_state[ok_index] = 1
    try:
        assert resolve_native_core(tmp_path, env={}, control=True) == frozenset(
            {"model"}
        )
        assert tracing.read_armed_state(ok_index) == 0
        # Second call does not emit again because the live point is disarmed.
        assert resolve_native_core(tmp_path, env={}, control=True) == frozenset(
            {"model"}
        )
    finally:
        tracing._armed_state[ok_index] = prev_armed

    matching = [
        fields
        for _event, fields in recorded
        if fields.get("operation") == "install_core_in_control_process"
    ]
    assert len(matching) == 1, recorded
    assert matching[0]["outcome"] == "ok"
    assert matching[0]["origin"] == "live"
