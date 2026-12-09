"""COM-2851: the background check for a newer final release, against a fake index."""

import io
import json
import subprocess
import sys
import threading
import time
import urllib.request
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.cli import commands_ui
from src.cli.commands import cli
from src.services import release_check
from src.services.web_update import WebUpdate
from src.tracing import verifies

ROOT = Path(__file__).resolve().parents[1]


def _index(**releases: bool) -> bytes:
    """An index answer: ``version -> yanked`` (underscores stand for dots)."""
    return json.dumps(
        {
            "releases": {
                name.lstrip("v").replace("_", "."): [{"yanked": yanked}]
                for name, yanked in releases.items()
            }
        }
    ).encode()


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("SPEC_EDITOR_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("SPEC_EDITOR_RELEASE_CHECK", raising=False)
    monkeypatch.setattr(release_check, "__version__", "2.0")
    return tmp_path / "home"


@pytest.fixture
def index(monkeypatch):
    """A fake index; the background refresh runs in place and is counted."""
    state = {"requests": 0, "answer": _index(v2_0_1=False)}

    def fetch() -> bytes:
        state["requests"] += 1
        if isinstance(state["answer"], Exception):
            raise state["answer"]
        return state["answer"]

    monkeypatch.setattr(release_check, "_fetch_index", fetch)
    monkeypatch.setattr(
        release_check, "_start_refresh", release_check.refresh_release_cache
    )
    return state


def _expire(home: Path) -> None:
    cache = home / release_check.CACHE_FILE
    data = json.loads(cache.read_text())
    cache.write_text(json.dumps({**data, "checked_at": data["checked_at"] - 3601}))


@verifies("COM-2851")
def test_one_request_per_interval_for_every_reader(home, index, tmp_path):
    reads = [release_check.read_release_status(tmp_path) for _ in range(3)]
    assert index["requests"] == 1
    assert reads[-1] == release_check.ReleaseStatus(
        "2.0",
        "2.0.1",
        "https://github.com/spec-editor/spec-editor/releases/tag/v2.0.1",
    )
    _expire(home)
    release_check.read_release_status(tmp_path)
    assert index["requests"] == 2


class _Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


@verifies("COM-2851")
def test_two_cli_calls_and_a_server_read_make_one_request(
    home, index, tmp_path, monkeypatch
):
    for name in ("CI", "SPEC_EDITOR_QUIET"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    clock = [time.time()]
    monkeypatch.setattr(release_check, "time", SimpleNamespace(time=lambda: clock[0]))

    for _ in range(2):
        err = _Terminal()
        with monkeypatch.context() as patch:
            patch.setattr(sys, "stdout", _Terminal())
            patch.setattr(sys, "stderr", err)
            with pytest.raises(SystemExit) as exit_info:
                cli.main(["license", "status"], prog_name="spec-editor")
        assert exit_info.value.code == 0
        assert "2.0 -> 2.0.1" in err.getvalue()
        clock[0] += 1700

    update = WebUpdate(tmp_path, lambda: None, running_work=lambda project: [])
    handler = type("Handler", (commands_ui._UiHandler,), {"update": update})
    server = ThreadingHTTPServer(
        ("127.0.0.1", 0), partial(handler, directory=str(tmp_path))
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    clock[0] += 199  # 3599 s after the first call
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/api/update"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=30) as response:
            answer = json.load(response)
    finally:
        server.shutdown()
        server.server_close()
    assert answer["newer"] == "2.0.1"
    assert index["requests"] == 1


@verifies("COM-2851")
def test_interval_is_a_setting(home, index, tmp_path):
    (tmp_path / "local.yaml").write_text("release_check_interval_s: 7200\n")
    release_check.read_release_status(tmp_path)
    _expire(home)
    release_check.read_release_status(tmp_path)
    assert index["requests"] == 1


@verifies("COM-2851")
@pytest.mark.parametrize(
    ("answer", "newer"),
    [
        (_index(v2_0_1=False), "2.0.1"),
        (_index(v2_0=False, v2_0_1=False, v2_1_0rc1=False), "2.0.1"),
        (_index(v2_1_0rc1=False, v2_2_dev1=False), None),
        (_index(v2_0=False, v2_0_1=True), None),
        (_index(v1_9=False, v2_0=False), None),
        (b'{"releases": {"2.0.1": []}}', None),
        (_index(v2_0_post1=False), "2.0.post1"),
        (_index(v2_9=False, v2_10=False), "2.10"),
    ],
)
def test_newer_is_a_final_unyanked_greater_release(home, index, answer, newer):
    index["answer"] = answer
    assert release_check.read_release_status().newer == newer


@verifies("COM-2851")
@pytest.mark.parametrize(
    "failure",
    [
        TimeoutError(),
        OSError("no network"),
        b"garbage",
        b"[]",
        b'{"releases": {}}',
        b'{"releases": {"3.0": "x"}}',
        b'{"releases": {"3.0": [1]}}',
    ],
)
def test_failure_keeps_the_previous_result(home, index, failure):
    release_check.read_release_status()
    _expire(home)
    index["answer"] = failure
    reads = [release_check.read_release_status().newer for _ in range(2)]
    assert (reads, index["requests"]) == (["2.0.1", "2.0.1"], 2)  # no 2nd request


@verifies("COM-2851")
def test_unusable_home_never_fails_the_caller(home, index):
    home.write_text("a file where the directory should be")
    assert release_check.read_release_status() == release_check.ReleaseStatus("2.0")


@verifies("COM-2851")
@pytest.mark.parametrize("how", ["setting", "variable"])
def test_switched_off_makes_no_request(home, index, tmp_path, monkeypatch, how):
    release_check.read_release_status(tmp_path)
    _expire(home)
    if how == "setting":
        (tmp_path / "local.yaml").write_text("release_check: false\n")
    else:
        monkeypatch.setenv("SPEC_EDITOR_RELEASE_CHECK", "0")
    status = release_check.read_release_status(tmp_path)
    assert status == release_check.ReleaseStatus("2.0")
    assert index["requests"] == 1


@verifies("COM-2851")
def test_request_names_only_the_package(monkeypatch):
    asked = []

    def urlopen(url, timeout):
        asked.append((url, timeout))
        raise OSError

    monkeypatch.setattr(release_check.urllib.request, "urlopen", urlopen)
    with pytest.raises(OSError):
        release_check._fetch_index()
    assert asked == [("https://pypi.org/pypi/spec-editor/json", 5.0)]


def _run_command(mode: str) -> float:
    """Time a command whose detached refresh would hang on the index.

    ``check`` reads the release status, ``plain`` does not."""
    script = """
import sys
from src.services import release_check
release_check._REFRESH_CODE = "import time, pathlib, sys; pathlib.Path('started').touch(); time.sleep(3)"
if sys.argv[1] == "check":
    release_check.read_release_status()
"""
    started = time.monotonic()
    subprocess.run(
        [sys.executable, "-c", script, mode],
        cwd=ROOT,
        check=True,
        capture_output=True,
        timeout=60,
    )
    return time.monotonic() - started


@verifies("COM-2851")
def test_hanging_index_does_not_delay_the_command(home):
    _run_command("plain")  # warms the import caches
    plain = min(_run_command("plain") for _ in range(2))
    checked = _run_command("check")
    assert checked - plain < 0.5
    deadline = time.monotonic() + 10
    while not (home / "started").exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert (home / "started").exists()


@verifies("COM-2851")
def test_detached_refresh_imports_this_core(home, tmp_path, monkeypatch):
    """The real child process starts from any directory; its request is replaced."""
    shadow = tmp_path / "project" / "src"
    shadow.mkdir(parents=True)
    (shadow / "__init__.py").write_text("raise SystemExit('shadowed')\n")
    monkeypatch.chdir(shadow.parent)
    monkeypatch.setattr(
        release_check,
        "_REFRESH_CODE",
        "import sys; sys.path.insert(0, sys.argv[1]); "
        "from src.services import release_check as r; "
        'r._fetch_index = lambda: b\'{"releases": {"9.0": [{}]}}\'; '
        "r.refresh_release_cache(sys.argv[2])",
    )
    release_check.read_release_status()
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if release_check.read_release_status().newer == "9.0":
            return
        time.sleep(0.1)
    pytest.fail("the detached refresh wrote no result")
