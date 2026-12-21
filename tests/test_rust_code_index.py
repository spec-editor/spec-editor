"""Tests for the Rust notify-crate file watcher (COM-3101)."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import shutil
import subprocess
import sys
import time
import types
from datetime import UTC
from pathlib import Path

import pytest

from src.code_index import bindings
from src.storage.filesystem import FilesystemStorage
from src.tracing import implements_module, verifies

implements_module("COM-3101")

_REPO_ROOT = Path(__file__).resolve().parents[1]
_CACHED_NATIVE_MOD: types.ModuleType | None = None


def _cdylib_name() -> str:
    if sys.platform == "darwin":
        return "libspec_editor_core.dylib"
    if sys.platform == "win32":
        return "spec_editor_core.dll"
    return "libspec_editor_core.so"


def _latest_crate_source_mtime_ns() -> int:
    crates = [
        _REPO_ROOT / "crates" / "se-core-py",
        _REPO_ROOT / "crates" / "se-model-index",
    ]
    candidates = [
        p
        for crate_dir in crates
        for p in (crate_dir / "Cargo.toml", *(crate_dir / "src").glob("*.rs"))
    ]
    return max((p.stat().st_mtime_ns for p in candidates if p.is_file()), default=0)


def _find_or_build_native_cdylib() -> Path:
    target_root = Path(os.environ.get("CARGO_TARGET_DIR") or (_REPO_ROOT / "target"))
    lib_name = _cdylib_name()
    source_mtime = _latest_crate_source_mtime_ns()
    for profile in ("debug", "release"):
        candidate = target_root / profile / lib_name
        if candidate.is_file() and candidate.stat().st_mtime_ns >= source_mtime:
            return candidate
    cargo = shutil.which("cargo")
    if cargo is None:
        fallback_cargo = Path.home() / ".cargo" / "bin" / "cargo"
        if fallback_cargo.is_file() and os.access(fallback_cargo, os.X_OK):
            cargo = str(fallback_cargo)
    if cargo is None:
        raise RuntimeError(
            "spec_editor_core lacks watch_project_changes_native and cargo is not available to build crates/se-core-py"
        )
    env = dict(os.environ)
    cargo_bin = str(Path(cargo).parent)
    if cargo_bin not in env.get("PATH", "").split(os.pathsep):
        env["PATH"] = f"{cargo_bin}{os.pathsep}{env.get('PATH', '')}".rstrip(os.pathsep)
    if sys.platform == "darwin":
        rustflags = env.get("RUSTFLAGS", "")
        if "dynamic_lookup" not in rustflags:
            env["RUSTFLAGS"] = (
                f"{rustflags} -C link-arg=-undefined -C link-arg=dynamic_lookup"
            ).strip()
    subprocess.run(
        [cargo, "build", "-p", "se-core-py", "--features", "extension-module"],
        cwd=_REPO_ROOT,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    built = target_root / "debug" / lib_name
    if not built.is_file():
        raise RuntimeError(f"Expected compiled se-core-py library at {built}")
    return built


def _load_workspace_native() -> types.ModuleType:
    global _CACHED_NATIVE_MOD
    if _CACHED_NATIVE_MOD is not None:
        return _CACHED_NATIVE_MOD
    lib_path = _find_or_build_native_cdylib()
    loader = importlib.machinery.ExtensionFileLoader("_native", str(lib_path))
    spec = importlib.util.spec_from_loader("_native", loader)
    assert spec is not None
    native = importlib.util.module_from_spec(spec)
    loader.exec_module(native)
    _CACHED_NATIVE_MOD = native
    return native


@pytest.fixture
def native_watcher_module():
    """Ensure spec_editor_core exposes watch_project_changes_native from the Rust crate."""
    try:
        import spec_editor_core as mod
    except ImportError:
        mod = None

    if (
        mod is not None
        and hasattr(mod, "watch_project_changes_native")
        and hasattr(mod, "ProjectWatcher")
    ):
        yield mod
        return

    native = _load_workspace_native()
    created = mod is None
    if created:
        mod = types.ModuleType("spec_editor_core")
        for attr in dir(native):
            if not attr.startswith("__"):
                setattr(mod, attr, getattr(native, attr))
        sys.modules["spec_editor_core"] = mod
        saved: dict[str, object] = {}
    else:
        saved = {}
        for attr in ("ProjectWatcher", "watch_project_changes_native"):
            if hasattr(mod, attr):
                saved[attr] = getattr(mod, attr)
            setattr(mod, attr, getattr(native, attr))
    try:
        yield mod
    finally:
        if created:
            sys.modules.pop("spec_editor_core", None)
        else:
            for attr in ("ProjectWatcher", "watch_project_changes_native"):
                if attr in saved:
                    setattr(mod, attr, saved[attr])
                elif hasattr(mod, attr):
                    delattr(mod, attr)


def _wait_until(predicate, *, timeout_s: float = 4.0, step_s: float = 0.025):
    deadline = time.monotonic() + timeout_s
    last = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(step_s)
    return last


@verifies("COM-3101", "COM-3101.watch_project_changes_native")
def test_notify_watcher_no_tree_walk_bindings(
    tmp_path: Path, monkeypatch, native_watcher_module
):
    """Reading held_index with watch_project_changes_native active walks no tree,
    and editing one file re-parses only that changed file."""
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    file_a = src_dir / "alpha.py"
    file_b = src_dir / "beta.py"
    file_a.write_text(
        'from src.tracing import implements\n\n@implements("COM-9001")\ndef alpha():\n    return 1\n',
        encoding="utf-8",
    )
    file_b.write_text(
        'from src.tracing import implements\n\n@implements("COM-9002")\ndef beta():\n    return 2\n',
        encoding="utf-8",
    )

    try:
        # Initial load builds the index and starts the native notify watcher.
        initial = bindings.held_index(tmp_path)
        assert "COM-9001" in initial
        assert "COM-9002" in initial
        key = str(tmp_path.resolve())
        assert key in bindings._WATCHERS
        assert bindings._WATCHERS[key][0].is_active()

        # After the initial load, any directory walk must fail the test.
        def _forbid_walk(*args, **kwargs):
            raise AssertionError(
                "Directory tree walk must not run while watcher is active"
            )

        monkeypatch.setattr(bindings, "_files", _forbid_walk)

        # Unchanged read uses the watcher and walks no tree.
        same = bindings.held_index(tmp_path)
        assert set(same) == {"COM-9001", "COM-9002"}

        # Track which files are parsed when only alpha.py is edited.
        parsed_files: list[Path] = []
        orig_file_bindings = bindings._file_bindings

        def _spy_file_bindings(path: Path, base: Path):
            parsed_files.append(path.resolve())
            return orig_file_bindings(path, base)

        monkeypatch.setattr(bindings, "_file_bindings", _spy_file_bindings)

        file_a.write_text(
            'from src.tracing import implements\n\n@implements("COM-9001", "COM-9003")\ndef alpha():\n    return 3\n',
            encoding="utf-8",
        )

        updated = _wait_until(
            lambda: (
                idx if "COM-9003" in (idx := bindings.held_index(tmp_path)) else None
            )
        )
        assert updated is not None, (
            "Native notify watcher did not deliver alpha.py edit"
        )
        assert "COM-9002" in updated
        assert parsed_files == [file_a.resolve()]

        # Deleting beta.py drops COM-9002 without walking or re-parsing alpha.py.
        parsed_files.clear()
        file_b.unlink()
        after_delete = _wait_until(
            lambda: (
                idx
                if "COM-9002" not in (idx := bindings.held_index(tmp_path))
                else None
            )
        )
        assert after_delete is not None, (
            "Native notify watcher did not deliver beta.py delete"
        )
        assert "COM-9003" in after_delete
        assert parsed_files == []
    finally:
        bindings.stop_project_watcher(tmp_path)


@verifies("COM-3101", "COM-3101.watch_project_changes_native")
def test_notify_watcher_no_tree_walk_model_revision(
    tmp_path: Path, monkeypatch, native_watcher_module
):
    """Reading model revision (_fingerprint_aspects) with watch_project_changes_native
    active walks no tree, and editing an element file re-parses only that changed file."""
    aspects_dir = tmp_path / "aspects" / "requirements"
    aspects_dir.mkdir(parents=True)
    req1 = aspects_dir / "REQ-001.md"
    req2 = aspects_dir / "REQ-002.md"
    req1.write_text(
        "---\nid: REQ-001\naspect: requirements\nelement_type: requirement\ntitle: First\nstatus: draft\n---\nBody 1\n",
        encoding="utf-8",
    )
    req2.write_text(
        "---\nid: REQ-002\naspect: requirements\nelement_type: requirement\ntitle: Second\nstatus: draft\n---\nBody 2\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("SPEC_EDITOR_FINGERPRINT_REUSE_MS", "0")
    storage = FilesystemStorage(tmp_path)
    try:
        # Initial fingerprint starts the native notify watcher and populates stamps.
        fp_initial = storage._fingerprint_aspects()
        assert fp_initial[0] == 2
        assert storage._aspects_watcher is not None
        assert storage._aspects_watcher.is_active()
        rev_initial = storage.current_revision()
        assert rev_initial == f"{fp_initial[0]}-{fp_initial[1]}"

        # Forbid os.scandir to prove subsequent revision checks walk no tree.
        def _forbid_scandir(*args, **kwargs):
            raise AssertionError(
                "os.scandir tree walk must not run while watcher is active"
            )

        monkeypatch.setattr(os, "scandir", _forbid_scandir)

        assert storage._fingerprint_aspects() == fp_initial
        assert storage.current_revision() == rev_initial
        assert storage.model_revision() == rev_initial

        # Edit only REQ-001.md; watcher updates fingerprint and refresh_if_changed
        # parses only REQ-001.md (1 file), never REQ-002.md.
        req1.write_text(
            "---\nid: REQ-001\naspect: requirements\nelement_type: requirement\ntitle: First Updated\nstatus: draft\n---\nUpdated body 1\n",
            encoding="utf-8",
        )
        # Ensure mtime advances even on coarse filesystems.
        st = req1.stat()
        os.utime(req1, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))

        def _check_changed():
            stamps: dict[str, tuple[int, int]] = {}
            fp = storage._fingerprint_aspects(stamps=stamps)
            return (fp, stamps) if fp != fp_initial else None

        changed_fp = _wait_until(_check_changed)
        assert changed_fp is not None, (
            "Native notify watcher did not deliver REQ-001.md edit"
        )
        fp_after, stamps_after = changed_fp
        assert fp_after[0] == 2
        assert fp_after[1] > fp_initial[1]
        assert str(req1) in stamps_after
        assert str(req2) in stamps_after
        assert storage.current_revision() == f"{fp_after[0]}-{fp_after[1]}"

        # Bypass coalesced reuse interval so refresh_if_changed applies the change immediately.
        storage._last_walk = None
        storage._refresh_changed(storage._last_fingerprint, fp_after, stamps_after)
        assert storage._files_parsed == 1
        assert storage._summary_cache["REQ-001"].title == "First Updated"
        assert storage._summary_cache["REQ-002"].title == "Second"
    finally:
        storage.close_watcher()


@verifies("COM-3101", "COM-3101.watch_project_changes_native")
def test_notify_watcher_no_tree_walk_bridge_model(
    tmp_path: Path, monkeypatch, native_watcher_module
):
    """Bridge model adapter (_fingerprint_aspects and refresh_if_changed in
    crates/se-core-py/python/spec_editor_core_bridge/model.py) walks no tree once
    watch_project_changes_native is active and re-parses only the changed file."""
    aspects_dir = tmp_path / "aspects" / "requirements"
    aspects_dir.mkdir(parents=True)
    req1 = aspects_dir / "REQ-001.md"
    req2 = aspects_dir / "REQ-002.md"
    req1.write_text(
        "---\nid: REQ-001\naspect: requirements\nelement_type: requirement\ntitle: First\nstatus: draft\n---\nBody 1\n",
        encoding="utf-8",
    )
    req2.write_text(
        "---\nid: REQ-002\naspect: requirements\nelement_type: requirement\ntitle: Second\nstatus: draft\n---\nBody 2\n",
        encoding="utf-8",
    )

    bridge_dir = _REPO_ROOT / "crates/se-core-py/python/spec_editor_core_bridge"
    pkg_name = "_spec_editor_core_bridge_watcher_test"
    spec = importlib.util.spec_from_file_location(
        pkg_name,
        bridge_dir / "__init__.py",
        submodule_search_locations=[str(bridge_dir)],
    )
    assert spec is not None and spec.loader is not None
    pkg = importlib.util.module_from_spec(spec)
    sys.modules[pkg_name] = pkg
    spec.loader.exec_module(pkg)
    bridge_model = importlib.import_module(f"{pkg_name}.model")

    storage = FilesystemStorage(tmp_path)
    storage.close_watcher()
    try:
        bridge_model._rebuild_index(storage)
        key = str(tmp_path.resolve())
        assert key in bridge_model._WATCHERS
        assert bridge_model._WATCHERS[key][0].is_active()
        assert bridge_model._WATCHERS[key][1] is not None

        native = bridge_model._index(storage)
        refresh_calls: list[list[str] | None] = []

        class _NoWalkNativeProxy:
            def __init__(self, wrapped):
                self._wrapped = wrapped

            def fingerprint(self):
                raise AssertionError(
                    "native.fingerprint tree walk must not run while watcher is active"
                )

            def poll(self, *args, **kwargs):
                raise AssertionError(
                    "native.poll tree walk must not run while watcher is active"
                )

            def refresh(self, paths=None, include_records=True):
                refresh_calls.append(paths)
                return self._wrapped.refresh(paths, include_records=include_records)

            def __getattr__(self, name):
                return getattr(self._wrapped, name)

        storage._native_model = _NoWalkNativeProxy(native)

        fp_initial = bridge_model._fingerprint_aspects(storage)
        assert fp_initial[0] == 2
        assert bridge_model.refresh_if_changed(storage) is False
        assert refresh_calls == []

        req1.write_text(
            "---\nid: REQ-001\naspect: requirements\nelement_type: requirement\ntitle: Bridge Updated\nstatus: draft\n---\nUpdated\n",
            encoding="utf-8",
        )
        st = req1.stat()
        os.utime(req1, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))

        fp_after = _wait_until(
            lambda: (
                fp
                if (fp := bridge_model._fingerprint_aspects(storage)) != fp_initial
                else None
            )
        )
        assert fp_after is not None, (
            "Native notify watcher did not deliver REQ-001.md edit to bridge"
        )
        assert fp_after[0] == 2
        assert fp_after[1] > fp_initial[1]

        assert bridge_model.refresh_if_changed(storage) is True
        assert refresh_calls == [[str(req1.resolve())]]
        assert storage._files_parsed == 1
        assert storage._summary_cache["REQ-001"].title == "Bridge Updated"
        assert storage._summary_cache["REQ-002"].title == "Second"
    finally:
        bridge_model.close_watcher(tmp_path)
        for name in [
            k
            for k in list(sys.modules)
            if k == pkg_name or k.startswith(f"{pkg_name}.")
        ]:
            sys.modules.pop(name, None)


@verifies("COM-3101", "COM-3101.watch_project_changes_native")
def test_notify_watcher_no_tree_walk_native_api(tmp_path: Path, native_watcher_module):
    """Direct ProjectWatcher / watch_project_changes_native API streams changed and deleted paths."""
    code_dir = tmp_path / "code"
    aspects_dir = tmp_path / "aspects"
    code_dir.mkdir()
    aspects_dir.mkdir()

    watcher = native_watcher_module.watch_project_changes_native(
        [str(code_dir), str(aspects_dir)]
    )
    try:
        assert isinstance(watcher, native_watcher_module.ProjectWatcher)
        assert watcher.is_active()
        assert len(watcher.roots()) == 2

        target = code_dir / "sample.py"
        target.write_text("x = 1\n", encoding="utf-8")

        seen_changed: set[str] = set()

        def _poll_changed():
            batch = watcher.wait(100)
            seen_changed.update(batch["changed"])
            return str(target.resolve()) in seen_changed

        assert _wait_until(_poll_changed), (
            f"Expected {target.resolve()} in {seen_changed}"
        )

        target.unlink()
        seen_deleted: set[str] = set()

        def _poll_deleted():
            batch = watcher.wait(100)
            seen_deleted.update(batch["deleted"])
            return str(target.resolve()) in seen_deleted

        assert _wait_until(_poll_deleted), (
            f"Expected {target.resolve()} in {seen_deleted}"
        )
    finally:
        watcher.close()
        assert not watcher.is_active()


def _load_workspace_bridge():
    """Load the checked-in spec_editor_core_bridge package from crates/."""
    import importlib.util
    import sys

    bridge_dir = (
        Path(__file__).resolve().parents[1]
        / "crates/se-core-py/python/spec_editor_core_bridge"
    )
    pkg_name = "_spec_editor_core_bridge_cutover_test"
    spec = importlib.util.spec_from_file_location(
        pkg_name,
        bridge_dir / "__init__.py",
        submodule_search_locations=[str(bridge_dir)],
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[pkg_name] = module
    try:
        spec.loader.exec_module(module)
        return module
    finally:
        for name in [
            k
            for k in list(sys.modules)
            if k == pkg_name or k.startswith(f"{pkg_name}.")
        ]:
            sys.modules.pop(name, None)


@verifies("COM-3102", "COM-3102.enforce_code_index_cutover_window")
def test_python_rust_three_day_cutover(tmp_path: Path, monkeypatch):
    """COM-3102: allow Python/Rust code-index coexistence within 3 days of switch
    and refuse or flag coexistence once the 3-day window elapses."""
    import importlib.util
    from datetime import date, datetime, timedelta, timezone

    from src import tracing

    assert "code-index" in tracing.NATIVE_CORE_ALLOWED
    assert tracing.CODE_INDEX_CUTOVER_MAX_DAYS == 3

    switched = datetime(2026, 11, 20, 10, 0, 0, tzinfo=UTC)

    # Within 3 days (day 0, day 2, and exact 3-day boundary): coexistence allowed.
    for delta in (timedelta(0), timedelta(days=2), timedelta(days=3)):
        res = tracing.enforce_code_index_cutover_window(
            switched,
            now=switched + delta,
            python_present=True,
            rust_active=True,
            strict=True,
        )
        assert res["allowed"] is True
        assert res["coexisting"] is True
        assert res["expired"] is False
        assert res["retired"] is False
        assert res["max_days"] == 3
        assert res["reason"] is None
        assert res["switched_at"] == switched.isoformat()
        assert res["elapsed_days"] == pytest.approx(delta.total_seconds() / 86400.0)
        assert res["remaining_days"] == pytest.approx(
            max(0.0, 3.0 - delta.total_seconds() / 86400.0)
        )

    # ISO string with Z suffix and plain date inputs are also accepted.
    from_iso = tracing.enforce_code_index_cutover_window(
        "2026-11-20T10:00:00Z",
        now="2026-11-22T10:00:00+00:00",
        python_present=True,
        rust_active=True,
        strict=True,
    )
    assert from_iso["allowed"] is True
    assert from_iso["elapsed_days"] == pytest.approx(2.0)

    from_date = tracing.enforce_code_index_cutover_window(
        date(2026, 11, 20),
        now=datetime(2026, 11, 21, 0, 0, 0, tzinfo=UTC),
        python_present=True,
        rust_active=True,
        strict=True,
    )
    assert from_date["allowed"] is True
    assert from_date["elapsed_days"] == pytest.approx(1.0)

    # Past 3 days with both implementations present: strict raises, non-strict flags.
    after_limit = switched + timedelta(days=3, seconds=1)
    with pytest.raises(RuntimeError, match="code-index cutover window expired"):
        tracing.enforce_code_index_cutover_window(
            switched,
            now=after_limit,
            python_present=True,
            rust_active=True,
            strict=True,
        )

    flagged = tracing.enforce_code_index_cutover_window(
        switched,
        now=switched + timedelta(days=4),
        python_present=True,
        rust_active=True,
        strict=False,
    )
    assert flagged["allowed"] is False
    assert flagged["coexisting"] is True
    assert flagged["expired"] is True
    assert flagged["retired"] is False
    assert flagged["remaining_days"] == 0.0
    assert "retire Python code-index implementation" in (flagged["reason"] or "")

    # After 3 days, once Python implementation is retired, Rust continues cleanly.
    retired = tracing.enforce_code_index_cutover_window(
        switched,
        now=switched + timedelta(days=10),
        python_present=False,
        rust_active=True,
        strict=True,
    )
    assert retired["allowed"] is True
    assert retired["coexisting"] is False
    assert retired["expired"] is False
    assert retired["retired"] is True

    # Before Rust is active, no coexistence violation applies.
    py_only = tracing.enforce_code_index_cutover_window(
        switched,
        now=switched + timedelta(days=10),
        python_present=True,
        rust_active=False,
        strict=True,
    )
    assert py_only["allowed"] is True
    assert py_only["coexisting"] is False
    assert py_only["expired"] is False

    # Invalid arguments are rejected.
    with pytest.raises(ValueError, match="non-negative"):
        tracing.enforce_code_index_cutover_window(switched, now=switched, max_days=-1)
    with pytest.raises(ValueError, match="must not be empty"):
        tracing.enforce_code_index_cutover_window("   ", now=switched)

    # Native-core selection (resolve_native_core) tracks code_index_switched_at
    # from local.yaml / env and refuses expired coexistence.
    now_utc = datetime.now(UTC)
    recent_iso = (now_utc - timedelta(days=1)).isoformat()
    expired_iso = (now_utc - timedelta(days=4)).isoformat()

    proj = tmp_path / "cutover_proj"
    proj.mkdir()
    (proj / "local.yaml").write_text(
        f"native_core:\n  - code-index\ncode_index_switched_at: '{recent_iso}'\n",
        encoding="utf-8",
    )
    env_recent: dict[str, str] = {}
    assert (
        tracing.resolve_native_core(proj, env=env_recent, control=None) == frozenset()
    )
    assert env_recent[tracing.NATIVE_CORE_ENV] == "code-index"
    assert env_recent[tracing.CODE_INDEX_SWITCHED_AT_ENV] == recent_iso

    # Expired switch date in local.yaml is refused while Python code-index exists.
    (proj / "local.yaml").write_text(
        f"native_core:\n  - code-index\ncode_index_switched_at: '{expired_iso}'\n",
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="code-index cutover window expired"):
        tracing.resolve_native_core(proj, env={}, control=None)

    # Env override also enforces the cutover window.
    (proj / "local.yaml").write_text("native_core:\n  - code-index\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="code-index cutover window expired"):
        tracing.resolve_native_core(
            proj,
            env={tracing.CODE_INDEX_SWITCHED_AT_ENV: expired_iso},
            control=None,
        )

    # Once Python code-index is retired, expired switch date is allowed.
    monkeypatch.setattr(tracing, "_python_code_index_present", lambda: False)
    env_retired: dict[str, str] = {}
    assert (
        tracing.resolve_native_core(
            proj,
            env={**env_retired, tracing.CODE_INDEX_SWITCHED_AT_ENV: expired_iso},
            control=None,
        )
        == frozenset()
    )

    # Bridge package (crates/se-core-py/python/spec_editor_core_bridge/__init__.py)
    # enforces the same 3-day cutover rule in components() and handles removed
    # src.code_index cleanly.
    bridge = _load_workspace_bridge()
    assert "code-index" in bridge.SUPPORTED_COMPONENTS
    assert bridge.components(
        "code-index",
        switched_at=switched,
        now=switched + timedelta(days=2),
        python_present=True,
    ) == frozenset({"code-index"})

    with pytest.raises(RuntimeError, match="code-index cutover window expired"):
        bridge.components(
            "code-index",
            switched_at=switched,
            now=switched + timedelta(days=4),
            python_present=True,
        )

    assert bridge.components(
        "code-index",
        switched_at=switched,
        now=switched + timedelta(days=4),
        python_present=False,
    ) == frozenset({"code-index"})

    bridge_flagged = bridge.enforce_code_index_cutover_window(
        switched,
        now=switched + timedelta(days=5),
        python_present=True,
        rust_active=True,
        strict=False,
    )
    assert bridge_flagged["allowed"] is False
    assert bridge_flagged["expired"] is True

    def _missing_pkg(_name: str):
        raise ModuleNotFoundError("No module named 'src.code_index'")

    monkeypatch.setattr(importlib.util, "find_spec", _missing_pkg)
    assert bridge._python_code_index_present() is False
    retired_via_missing = bridge.enforce_code_index_cutover_window(
        switched,
        now=switched + timedelta(days=10),
        python_present=None,
        rust_active=True,
        strict=True,
    )
    assert retired_via_missing["allowed"] is True
    assert retired_via_missing["retired"] is True


_NATIVE_CODE_INDEX_ATTRS = (
    "scan_markers_native",
    "resolve_marker_symbol_native",
    "parse_file_bindings_native",
    "build_code_index_native",
    "held_index_native",
    "clear_code_index_native",
)


@pytest.fixture
def native_code_index_module():
    """Ensure spec_editor_core exposes the Rust code-index API from crates/se-core-py."""
    try:
        import spec_editor_core as mod
    except ImportError:
        mod = None

    if mod is not None and all(hasattr(mod, attr) for attr in _NATIVE_CODE_INDEX_ATTRS):
        yield mod
        return

    native = _load_workspace_native()
    created = mod is None
    if created:
        mod = types.ModuleType("spec_editor_core")
        for attr in dir(native):
            if not attr.startswith("__"):
                setattr(mod, attr, getattr(native, attr))
        sys.modules["spec_editor_core"] = mod
        saved: dict[str, object] = {}
    else:
        saved = {}
        for attr in _NATIVE_CODE_INDEX_ATTRS:
            if hasattr(mod, attr):
                saved[attr] = getattr(mod, attr)
            setattr(mod, attr, getattr(native, attr))
    try:
        yield mod
    finally:
        if created:
            sys.modules.pop("spec_editor_core", None)
        else:
            for attr in _NATIVE_CODE_INDEX_ATTRS:
                if attr in saved:
                    setattr(mod, attr, saved[attr])
                elif hasattr(mod, attr):
                    delattr(mod, attr)


@verifies("COM-3100", "COM-3100.build_code_index_native", "COM-3100.held_index_native")
def test_parity_rust_and_python_bindings(native_code_index_module):
    """COM-3100 AC-2: Rust code index matches Python scan_markers, resolve_marker_symbol,
    and held_index bindings on this project's code."""
    from src.code_index import markers

    # 1. Direct marker-scan and symbol-resolution parity on Python & JSX samples.
    py_sample = (
        "from src.tracing import implements, implements_module, verifies\n"
        'implements_module("COM-100", "SRC-999")\n\n'
        '@implements("COM-101", "COM-102.op")\n'
        "async def sample_fn(self, x: int, *args, **kwargs) -> dict[str, int] | None:\n"
        "    return None\n\n"
        '@implements("COM-103")\n'
        "class SampleCls:\n"
        "    pass\n\n"
        '@verifies("COM-104")\n'
        "def test_sample():\n"
        "    pass\n"
    )
    py_expected = [
        (m.element_id, m.line, m.form)
        for m in markers.scan_markers(py_sample, "sample.py")
    ]
    assert (
        native_code_index_module.scan_markers_native(py_sample, "sample.py")
        == py_expected
    )

    for _, line, _ in py_expected:
        assert native_code_index_module.resolve_marker_symbol_native(
            py_sample, line
        ) == markers.resolve_marker_symbol(py_sample, line)

    jsx_sample = (
        "export function Panel() {\n"
        '  return <div data-spec-id="COM-201"><span data-spec-id="SRC-202" /></div>;\n'
        "}\n"
    )
    jsx_expected = [
        (m.element_id, m.line, m.form)
        for m in markers.scan_markers(jsx_sample, "Panel.tsx")
    ]
    assert (
        native_code_index_module.scan_markers_native(jsx_sample, "Panel.tsx")
        == jsx_expected
    )
    assert native_code_index_module.resolve_marker_symbol_native(
        jsx_sample, 2
    ) == markers.resolve_marker_symbol(jsx_sample, 2)

    # 2. Full project parity between Python held_index and Rust build_code_index_native / held_index_native.
    bindings.clear_native_code_index(_REPO_ROOT)
    try:
        py_index = bindings.refresh_held_index(_REPO_ROOT)
        rust_built = bindings.build_code_index_native(_REPO_ROOT)
        rust_held = bindings.held_index_native(_REPO_ROOT)

        assert len(py_index) > 0
        assert set(rust_built.keys()) == set(py_index.keys())
        assert set(rust_held.keys()) == set(py_index.keys())

        mismatches: list[str] = []
        for eid in sorted(py_index):
            if rust_built[eid] != py_index[eid]:
                mismatches.append(
                    f"build mismatch for {eid}: rust={rust_built[eid]!r} != py={py_index[eid]!r}"
                )
            if rust_held[eid] != py_index[eid]:
                mismatches.append(
                    f"held mismatch for {eid}: rust={rust_held[eid]!r} != py={py_index[eid]!r}"
                )
            if len(mismatches) >= 10:
                break
        assert not mismatches, "\n".join(mismatches)
    finally:
        bindings.clear_native_code_index(_REPO_ROOT)
        bindings.stop_project_watcher(_REPO_ROOT)


@verifies("COM-3100", "COM-3100.build_code_index_native", "COM-3100.held_index_native")
def test_benchmark_build_and_held_index(native_code_index_module):
    """COM-3100 AC-1: full Rust code index build completes under 10 s outside the GIL,
    and 1000 unchanged held_index_native calls complete under 1 s in total."""
    import threading

    bindings.clear_native_code_index(_REPO_ROOT)
    try:
        # Verify GIL is released during build_code_index_native by running a Python thread concurrently.
        ticks = 0
        stop = threading.Event()

        def _ticker():
            nonlocal ticks
            while not stop.is_set():
                ticks += 1
                time.sleep(0.001)

        t = threading.Thread(target=_ticker, daemon=True)
        t.start()
        t0 = time.perf_counter()
        built = bindings.build_code_index_native(_REPO_ROOT)
        build_s = time.perf_counter() - t0
        stop.set()
        t.join(timeout=1.0)

        assert len(built) > 0
        assert build_s < 10.0, (
            f"Full native code index build took {build_s:.3f}s (limit 10s)"
        )
        assert ticks > 0, (
            "Background Python thread made no progress during native build (GIL held?)"
        )

        # Warm held_index_native once, then time 1000 unchanged calls.
        warm = bindings.held_index_native(_REPO_ROOT)
        assert warm == built

        t1 = time.perf_counter()
        for _ in range(1000):
            res = bindings.held_index_native(_REPO_ROOT)
            assert res is warm
        held_s = time.perf_counter() - t1
        assert held_s < 1.0, (
            f"1000 held_index_native calls took {held_s:.3f}s (limit 1s)"
        )
    finally:
        bindings.clear_native_code_index(_REPO_ROOT)


@verifies("COM-3162")
def test_phase1_rust_multilang_bindings():
    """COM-3162: Rust scan_markers_native and resolve_marker_symbol_native extract
    markers and resolve symbols for .ts, .tsx, .js, .mjs, .cjs, .rs, and .go files."""
    native = _load_workspace_native()
    samples = [
        (
            "ui/Widget.tsx",
            "// @implements COM-101, SRC-999\n"
            "export function Widget() {\n"
            '  const fake = "// @implements COM-999";\n'
            '  return <div data-spec-id="COM-102"><span data-spec-id="SRC-103" /></div>;\n'
            "}\n",
            [("COM-101", 1, "comment"), ("COM-102", 4, "jsx")],
            {1: "Widget", 4: "Widget"},
        ),
        (
            "lib/helper.ts",
            "// @implements COM-110\nexport async function fetchItem() {}\n",
            [("COM-110", 1, "comment")],
            {1: "fetchItem"},
        ),
        (
            "lib/legacy.js",
            "/* @implements COM-111 */\nfunction compute() {}\n",
            [("COM-111", 1, "comment")],
            {1: "compute"},
        ),
        (
            "lib/mod.mjs",
            "// @implements COM-112\nexport const runTask = () => {};\n",
            [("COM-112", 1, "comment")],
            {1: "runTask"},
        ),
        (
            "scripts/job.cjs",
            "/* @implements COM-113.run */\nasync function runJob() {}\n",
            [("COM-113.run", 1, "comment")],
            {1: "runJob"},
        ),
        (
            "crates/sample/src/lib.rs",
            "/// @implements COM-201\n"
            "#[derive(Debug)]\n"
            "pub struct Scanner;\n\n"
            "impl Scanner {\n"
            "    // @implements COM-202\n"
            "    pub(crate) async fn scan(&self) {}\n"
            "}\n",
            [("COM-201", 1, "comment"), ("COM-202", 6, "comment")],
            {1: "Scanner", 6: "scan"},
        ),
        (
            "cmd/server.go",
            "// @implements COM-301\n"
            "type Server struct{}\n\n"
            "// @implements COM-302\n"
            "func (s *Server) Handle() {\n"
            "    _ = `// @implements COM-777`\n"
            "}\n",
            [("COM-301", 1, "comment"), ("COM-302", 4, "comment")],
            {1: "Server", 4: "Handle"},
        ),
    ]

    for rel_path, source, expected_markers, expected_symbols in samples:
        got = native.scan_markers_native(source, rel_path)
        assert got == expected_markers, f"markers mismatch for {rel_path}: {got!r}"
        for line, expected_sym in expected_symbols.items():
            got_sym = native.resolve_marker_symbol_native(source, line)
            assert got_sym == expected_sym, (
                f"symbol mismatch for {rel_path}:{line}: {got_sym!r} != {expected_sym!r}"
            )
