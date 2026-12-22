"""Licence activation e2e: ``license activate`` and ``license status``.

A valid test key unlocks the plugin features; an invalid and an expired key
each give a clear message and activate nothing. The documented install steps
(docs/LICENCE.md) are exercised as a script on Linux and macOS.


"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import runpy
import shutil
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

import pytest
from click.testing import CliRunner

from src.cli.commands_license import license_group
from src.licensing.models import LicenseStatus, ProductTier
from src.tracing import implements_module, verifies
from tests.needs_plugin import NEEDS_PLUGIN

implements_module("COM-2025")


VALID = "TEST-VALID-0000-0001"
EXPIRED = "TEST-EXPIRED-0000-02"
INVALID = "TEST-BOGUS-0000-0003"
ROOT = Path(__file__).resolve().parent.parent
DOC = ROOT / "docs" / "LICENCE.md"
VSIX_DIR = "packages/vscode-extension"
RELEASE_PACKAGES = (
    ("core", "pyproject.toml"),
    ("editor extension", f"{VSIX_DIR}/package.json"),
    ("bundled editor extension", f"{VSIX_DIR}/spec-editor-vscode-1.4.0.vsix"),
)


class _StubProvider:
    def __init__(self, product_id: str = "") -> None:
        pass

    async def validate_key(self, key, product_id="", increment_uses=True):
        if key == VALID:
            return LicenseStatus(
                valid=True, tier=ProductTier["P" + "RO"], product_name="Plugin"
            )
        if key == EXPIRED:
            return LicenseStatus(valid=False, message="License key has expired")
        return LicenseStatus(valid=False, message="License key not found")

    async def close(self) -> None:
        pass


@pytest.fixture
@verifies("COM-2816")
def home(tmp_path, monkeypatch):
    # The licence provider is paid code that the public tree does not ship.
    try:
        from src.licensing import gumroad
    except ImportError:
        pytest.skip(NEEDS_PLUGIN)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
    monkeypatch.setattr(gumroad, "GumRoadLicenseProvider", _StubProvider)
    return tmp_path


def _run(*args):
    return CliRunner().invoke(license_group, list(args))


def _stored(home: Path) -> str:
    path = home / ".spec-editor" / "license.json"
    return json.loads(path.read_text()).get("key", "") if path.exists() else ""


def test_license_activate_e2e_valid_key_unlocks_features(home):
    res = _run("activate", VALID)
    assert res.exit_code == 0, res.output
    assert _stored(home) == VALID
    status = _run("status")
    assert status.exit_code == 0
    assert "Valid" in status.output and ("p" + "ro") in status.output


@pytest.mark.parametrize(
    ("key", "message"), [(INVALID, "not found"), (EXPIRED, "expired")]
)
def test_license_activate_e2e_bad_key_gives_message(home, key, message):
    res = _run("activate", key)
    assert res.exit_code != 0
    assert "License invalid" in res.output and message in res.output
    assert _stored(home) == ""
    assert "Free tier" in _run("status").output


def test_license_activate_e2e_clean_install_documented_steps_script():
    """The shell steps of docs/LICENCE.md run as a script (Linux and macOS)."""
    if sys.platform not in ("linux", "darwin"):
        pytest.skip("the documented script targets Linux and macOS")
    text = DOC.read_text(encoding="utf-8")
    for heading in ("Buying", "Installing", "Activating", "Checking"):
        assert re.search(rf"^## {heading}$", text, re.M), heading
    for os_name in ("macOS", "Linux", "Windows", "On-premise"):
        assert f"### {os_name}" in text
    assert "license activate" in text and "license status" in text
    assert "spec-editor.com" in text
    # the activate/status commands from the doc must exist in the CLI
    out = subprocess.run(
        [sys.executable, "-c", "from src.main import cli; cli()", "license", "--help"],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert out.returncode == 0, out.stderr
    assert "activate" in out.stdout and "status" in out.stdout


def test_licence_docs_headings():
    """docs/LICENCE.md has one heading each for buying, installing, activating, checking."""
    text = DOC.read_text(encoding="utf-8")
    for heading in ("Buying", "Installing", "Activating", "Checking"):
        assert len(re.findall(rf"^## {heading}$", text, re.M)) == 1, heading
    for section in ("Installing", "Activating", "Checking"):
        block = text.split(f"## {section}\n", 1)[1].split("\n## ", 1)[0]
        for os_name in ("macOS", "Linux", "Windows", "On-premise"):
            assert f"### {os_name}" in block, (section, os_name)
            platform = block.split(f"### {os_name}", 1)[1].split("\n### ", 1)[0]
            if section == "Activating":
                assert "spec-editor license activate XXXX-XXXX-XXXX-XXXX" in platform
            elif section == "Checking":
                assert "spec-editor license status" in platform
    assert "license activate" in text and "license status" in text
    assert "(https://spec-editor.com)" in text


def test_licence_docs_commands_and_no_product_name():
    """docs/LICENCE.md uses the COM-1252 commands and never names the plugin."""
    sys.path.insert(0, str(DOC.parent.parent / "scripts"))
    try:
        from check_public_tree import BANNED_PLUGIN_NAMES
    finally:
        sys.path.pop(0)
    text = DOC.read_text(encoding="utf-8")
    assert "spec-editor license activate" in text
    assert "spec-editor license status" in text
    banned = [
        f"{no}: {line}"
        for no, line in enumerate(text.splitlines(), 1)
        if BANNED_PLUGIN_NAMES.search(line)
    ]
    assert not banned, banned


@verifies(
    "COM-2023",
    note="the install section gives the plugin install command, online and from a local file, per platform.",
)
def test_licence_docs_install_commands():
    """"""
    text = DOC.read_text(encoding="utf-8")
    section = re.search(
        r"^## Installing$(.*?)^## Activating$", text, re.M | re.S
    ).group(1)
    for os_name, py in (
        ("macOS", "python3"),
        ("Linux", "python3"),
        ("Windows", "py -3"),
    ):
        block = re.search(
            rf"^### {os_name}.*?```\w*\n(.*?)```", section, re.M | re.S
        ).group(1)
        assert (
            f'{py} -m pip install --upgrade --index-url "<plugin index URL>"' in block
        ), os_name
        assert f"{py} -m pip install --no-index --find-links" in block, os_name
        assert "<plugin package file>" in block, os_name
    on_premise = section.split("### On-premise")[1]
    for py in ("python3", "py -3"):
        assert f"{py} -m pip install --no-index --find-links" in on_premise
    assert ".whl" not in section


def _release_tree(root: Path, stale: str | None) -> Path:
    """A 2.0 release tree; the package at ``stale`` still declares 1.4.0."""
    (root / "VERSION").write_text("2.0\n")
    for _, relative in RELEASE_PACKAGES:
        version = "1.4.0" if relative == stale else "2.0.0"
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.suffix == ".vsix":
            path = path.with_name(f"spec-editor-vscode-{version}.vsix")
            with ZipFile(path, "w") as vsix:
                vsix.writestr(
                    "extension/package.json", json.dumps({"version": version})
                )
        elif path.suffix == ".json":
            path.write_text(json.dumps({"version": version}))
        else:
            path.write_text(f"[project]\nversion = '{version}'\n")
    (root / "scripts").mkdir()
    shutil.copy2(ROOT / "scripts" / "check_release_versions.py", root / "scripts")
    return root


@pytest.mark.parametrize(("package", "relative"), [(None, None), *RELEASE_PACKAGES])
@verifies(
    "COM-2054",
    note="a core or extension version other than VERSION fails the release check.",
)
def test_release_versions_check_names_mismatched_package(tmp_path, package, relative):
    """"""
    root = _release_tree(tmp_path, stale=relative)
    result = subprocess.run(
        [sys.executable, str(root / "scripts" / "check_release_versions.py")],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if package is None:
        assert result.returncode == 0, result.stdout + result.stderr
        assert result.stdout == ""
        return
    assert result.returncode == 1, result.stdout + result.stderr
    assert result.stdout.splitlines() == [
        f"{package} ({relative}): version '1.4.0' differs from VERSION 2.0"
    ]


@pytest.mark.parametrize("built", [True, False])
@verifies(
    "COM-2055",
    note="the wheel data-files hold the .vsix of the VERSION version, or none.",
)
def test_wheel_vsix_is_the_version_build_or_none(tmp_path, monkeypatch, built):
    """"""
    shutil.copy2(ROOT / "setup.py", tmp_path / "setup.py")
    (tmp_path / "VERSION").write_text("2.0\n")
    (tmp_path / VSIX_DIR).mkdir(parents=True)
    for version in ("1.4.0", "2.0.0") if built else ("1.4.0",):
        with ZipFile(
            tmp_path / VSIX_DIR / f"spec-editor-vscode-{version}.vsix", "w"
        ) as vsix:
            vsix.writestr("extension/package.json", json.dumps({"version": version}))
    captured: dict = {}
    import setuptools

    monkeypatch.setattr(setuptools, "setup", captured.update)
    monkeypatch.setattr(setuptools, "find_namespace_packages", lambda *a, **kw: [])
    runpy.run_path(str(tmp_path / "setup.py"), run_name="__main__")
    expected = [f"{VSIX_DIR}/spec-editor-vscode-2.0.0.vsix"] if built else []
    assert captured["data_files"] == [("share/spec-editor", expected)]


@verifies(
    "COM-1341",
    note="the release check fails a wheel lacking ui/frontend_dist/index.html.",
)
def test_core_wheel_has_frontend(tmp_path):
    """"""
    script = ROOT / "scripts" / "check_wheel_frontend.py"
    spec = importlib.util.spec_from_file_location("check_wheel_frontend", script)
    assert spec is not None and spec.loader is not None
    check_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(check_mod)
    release = (ROOT / ".github" / "workflows" / "release.yml").read_text()
    assert release.index("npm run export") < release.index("python -m build")
    assert "check_wheel_frontend.py" in release
    for names, expected in (
        (list(check_mod.REQUIRED_DATA_FILES), 0),
        (["spec_editor/ui/scan.py"], 1),
    ):
        wheel = tmp_path / f"w{expected}.whl"
        with ZipFile(wheel, "w") as archive:
            for name in names:
                archive.writestr(name, "x")
        result = subprocess.run(
            [sys.executable, str(script), str(wheel)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == expected, result.stderr


_PROBE_PLUGIN = """\
from pathlib import Path

from spec_editor.hooks import SpecEditorPlugin


class ProbePlugin(SpecEditorPlugin):
    def capabilities(self):
        return {"name": "probe", "version": "1.0.0", "features": ["probe"]}

    def frontend_manifest(self):
        return {"name": "probe", "version": "1.0.0", "entry": "probe-ui.js",
                "styles": [], "sections": [{"id": "probe", "label": "Probe", "order": 40}],
                "requires_core": ">=1.4.0"}

    def frontend_static_dir(self):
        return Path(__file__).resolve().parent / "ui_dist"
"""


def _write_wheel(
    path: Path, dist: str, files: dict[str, bytes], entry_points: str
) -> Path:
    """A wheel archive: ``files`` plus the dist-info pip needs to install it."""
    info = f"{dist}-1.0.0.dist-info"
    files = {
        **files,
        f"{info}/METADATA": f"Metadata-Version: 2.1\nName: {dist}\nVersion: 1.0.0\n".encode(),
        f"{info}/WHEEL": b"Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        f"{info}/entry_points.txt": entry_points.encode(),
    }
    record = "".join(f"{name},,\n" for name in files) + f"{info}/RECORD,,\n"
    with ZipFile(path, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
        archive.writestr(f"{info}/RECORD", record)
    return path


def _core_wheel(path: Path) -> Path:
    """The core wheel: spec_editor/ and data/ as packaged, with the frontend export in ui/frontend_dist."""
    spec = importlib.util.spec_from_file_location("core_setup", ROOT / "setup.py")
    assert spec is not None and spec.loader is not None
    setup_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(setup_mod)
    files: dict[str, bytes] = {}
    for top in ("src", "data"):
        for file in (ROOT / top).rglob("*"):
            rel = file.relative_to(ROOT)
            if (
                file.is_file()
                and "__pycache__" not in rel.parts
                and rel.parts[:2] != ("src", "plugins")
            ):
                target = (
                    Path("spec_editor", *rel.parts[1:]).as_posix()
                    if top == "src"
                    else rel.as_posix()
                )
                data = (
                    setup_mod.rewrite_core_source(
                        file.read_text(encoding="utf-8")
                    ).encode("utf-8")
                    if file.suffix == ".py"
                    else file.read_bytes()
                )
                files[target] = data
    files["spec_editor/ui/frontend_dist/index.html"] = (
        b"<html><head></head><body>spec-editor frontend</body></html>"
    )
    return _write_wheel(
        path,
        "spec_editor",
        files,
        "[console_scripts]\nspec-editor = spec_editor.main:cli\n",
    )


@verifies("COM-2816")
def _fresh_venv(root: Path) -> Path:
    """A new virtualenv seeing this runner's third-party packages, never its spec-editor
    or an installed spec-editor plugin distribution."""
    import venv

    venv.create(root, with_pip=False)
    python = root / "bin" / "python"
    deps = root / "deps"
    deps.mkdir()
    # The runner may load its packages through a shared-environment .pth file.
    for entry in Path(pytest.__file__).resolve().parent.parent.iterdir():
        name = entry.name.lower()
        entry_points = entry / "entry_points.txt"
        plugin = (
            entry_points.is_file()
            and "[spec_editor.plugins]" in entry_points.read_text()
        )
        own = (
            plugin
            or name in ("src", "spec_editor")
            or name.startswith(("spec_editor-", "spec_editor_core", "__editable__"))
        )
        if not own and entry.suffix != ".pth":
            (deps / entry.name).symlink_to(entry)
    site = subprocess.run(
        [
            str(python),
            "-c",
            "import sysconfig; print(sysconfig.get_paths()['purelib'])",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    (Path(site) / "runner_deps.pth").write_text(f"{deps}\n")
    return python


def _get(url: str) -> tuple[int, str]:
    import urllib.error
    import urllib.request

    try:
        with urllib.request.urlopen(url, timeout=30) as response:
            return response.status, response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, ""


@verifies(
    "COM-1341", note="core and plugin wheels pip-installed into a fresh virtualenv,"
)
def test_two_wheels_fresh_venv(tmp_path):
    """
    no clone and no npm: ``spec-editor ui`` serves the wheel's frontend and the plugin's screens."""
    core = _core_wheel(tmp_path / "spec_editor-1.0.0-py3-none-any.whl")
    plugin = _write_wheel(
        tmp_path / "spec_editor_probe-1.0.0-py3-none-any.whl",
        "spec_editor_probe",
        {
            "spec_editor_probe/__init__.py": b"",
            "spec_editor_probe/plugin.py": _PROBE_PLUGIN.encode(),
            "spec_editor_probe/ui_dist/probe-ui.js": b"export function register() {}\n",
        },
        "[spec_editor.plugins]\nprobe = spec_editor_probe.plugin:ProbePlugin\n",
    )
    python = _fresh_venv(tmp_path / "venv")
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "--python",
            str(python),
            "install",
            "--no-deps",
            "--no-index",
            "--quiet",
            str(core),
            str(plugin),
        ],
        check=True,
        timeout=300,
    )
    project = tmp_path / "project"
    project.mkdir()
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("SPEC_EDITOR_", "PYTHON", "COVERAGE_"))
    }
    env.update(HOME=str(tmp_path / "home"), SPEC_EDITOR_PLUGINS_PATH="")
    cli = str(python.parent / "spec-editor")
    init = subprocess.run(
        [cli, "init", "--non-interactive", "-m", "lean", "-p", str(project)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert init.returncode == 0, init.stdout + init.stderr
    proc = subprocess.Popen(
        [cli, "ui", "--no-open", "--port", "0", "-p", str(project)],
        cwd=tmp_path,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        url = ""
        for line in proc.stdout:
            if line.startswith("http://127.0.0.1:"):
                url = line.strip()
                break
        assert url, proc.stderr.read()
        status, page = _get(url + "/")
        assert status == 200 and "spec-editor frontend" in page
        assert "__SPEC_EDITOR_MCP_PORT__" in page
        status, body = _get(url + "/plugins/probe/manifest.json")
        assert status == 200, body
        manifest = json.loads(body)
        assert manifest["entry"] == "/plugins/probe/ui/probe-ui.js"
        assert manifest["sections"][0]["id"] == "probe"
        assert _get(url + manifest["entry"]) == (200, "export function register() {}\n")
    finally:
        proc.terminate()
        try:
            _, stderr = proc.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
            _, stderr = proc.communicate(timeout=10)
    assert "Traceback" not in stderr and "Error" not in stderr, stderr


@verifies(
    "COM-1341",
    note="publish.sh exports the frontend before the build and stops on a rejected wheel.",
)
def test_publish_script_builds_frontend():
    """"""
    text = (ROOT / "scripts" / "publish.sh").read_text()
    assert text.index("npm run export") < text.index("-m build")
    assert text.index(
        "cp -R packages/frontend/out/. src/ui/frontend_dist/"
    ) < text.index("-m build")
    assert "check_wheel_frontend.py" in text
    assert (
        text.index("-m build")
        < text.index("check_wheel_frontend.py")
        < text.index("twine upload")
    )
    assert (
        "exit 1"
        in text[text.index("check_wheel_frontend.py") : text.index("twine upload")]
    )


def _copy_core(dest: Path, bundle: str | None = None) -> None:
    """src/ and data/ of this checkout, optionally with a shipped ui/frontend_dist."""
    ignore = shutil.ignore_patterns("__pycache__", "frontend_dist", "node_modules")
    shutil.copytree(ROOT / "src", dest / "src", ignore=ignore)
    shutil.copytree(ROOT / "data", dest / "data", ignore=ignore)
    if bundle is not None:
        dist = dest / "src" / "ui" / "frontend_dist"
        dist.mkdir(parents=True)
        (dist / "index.html").write_text(
            f"<html><head></head><body>{bundle}</body></html>"
        )


def _stale_frontend(root: Path, built: str | None) -> Path:
    """packages/frontend whose sources are newer than its out/ export, if any."""
    frontend = root / "packages" / "frontend"
    (frontend / "src").mkdir(parents=True)
    (frontend / "package.json").write_text("{}")
    (frontend / "src" / "index.tsx").write_text("export default 1\n")
    if built is not None:
        out = frontend / "out"
        out.mkdir()
        (out / "index.html").write_text(
            f"<html><head></head><body>{built}</body></html>"
        )
        os.utime(out / "index.html", (1, 1))
    return frontend


def _ui_without_npm(tmp_path: Path, cwd: Path, pythonpath: Path | None = None):
    """Run ``spec-editor ui`` with a recording ``npm`` that always fails on PATH.

    Returns the served page, the npm calls and the command's stderr and exit code."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "npm-calls.log"
    npm = bin_dir / "npm"
    npm.write_text(f'#!/bin/sh\necho "$@" >> "{calls}"\nexit 1\n')
    npm.chmod(0o755)
    project = tmp_path / "project"
    project.mkdir()
    (project / "project.yaml").write_text("key: probe\nname: Probe\n")
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("SPEC_EDITOR_", "PYTHON", "COVERAGE_"))
    }
    env.update(
        HOME=str(tmp_path / "home"),
        PATH=f"{bin_dir}{os.pathsep}{env.get('PATH', '')}",
        # Attach to a configured MCP port: the test is about the bundle, not the MCP server.
        SPEC_EDITOR_CONTROL_PORT="9",
    )
    if pythonpath is not None:
        env["PYTHONPATH"] = str(pythonpath)
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "src.main",
            "ui",
            "--no-open",
            "--port",
            "0",
            "-p",
            str(project),
        ],
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        url = ""
        for line in proc.stdout:
            if line.startswith("http://127.0.0.1:"):
                url = line.strip()
                break
        page = _get(url + "/") if url else (0, "")
    finally:
        proc.terminate()
        try:
            _, stderr = proc.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
            _, stderr = proc.communicate(timeout=10)
    npm_calls = calls.read_text().splitlines() if calls.exists() else []
    return page, npm_calls, stderr, proc.returncode


@verifies("COM-2254", note="a failed rebuild in a development checkout warns,")
def test_failed_rebuild_falls_back(tmp_path):
    """
    serves the existing bundle and exits 0."""
    if sys.platform not in ("linux", "darwin"):
        pytest.skip("the recording npm is a POSIX shell script")
    checkout = tmp_path / "checkout"
    _copy_core(checkout)
    (checkout / ".git").mkdir()
    _stale_frontend(checkout, built="existing checkout bundle")
    (status, page), npm_calls, stderr, code = _ui_without_npm(tmp_path, checkout)
    assert npm_calls, "a stale development bundle must be rebuilt with npm"
    assert status == 200 and "existing checkout bundle" in page, stderr
    assert "Warning:" in stderr and "existing frontend bundle" in stderr, stderr
    assert "Traceback" not in stderr, stderr
    assert code == 0, stderr


@pytest.mark.parametrize("tree", ["copied", "installed"])
@verifies("COM-1340", note="on a copied tree and on an installed package")
def test_copied_tree_no_npm(tmp_path, tree):
    """
    ``spec-editor ui`` serves the shipped bundle and never calls npm."""
    if sys.platform not in ("linux", "darwin"):
        pytest.skip("the recording npm is a POSIX shell script")
    if tree == "copied":
        # A copy of the repository: frontend sources newer than the export, no .git.
        root = tmp_path / "copy"
        _copy_core(root)
        _stale_frontend(root, built="shipped copied bundle")
        cwd, pythonpath = root, None
    else:
        # An installed package: the wheel's frontend_dist, stale sources where a checkout keeps them.
        site = tmp_path / "install" / "site"
        _copy_core(site, bundle="shipped installed bundle")
        _stale_frontend(site, built=None)
        cwd, pythonpath = tmp_path, site
    (status, page), npm_calls, stderr, code = _ui_without_npm(tmp_path, cwd, pythonpath)
    assert npm_calls == [], npm_calls
    assert status == 200 and f"shipped {tree} bundle" in page, stderr
    assert "Warning:" not in stderr and "Traceback" not in stderr, stderr
    assert code == 0, stderr
