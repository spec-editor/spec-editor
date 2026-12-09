"""Exercise the packaging command with subprocess build-tool fixtures.

The fixture tools emit real archives from their input files, allowing the test
to inspect package provenance without downloading three editor toolchains.


"""

import hashlib
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from src.editor_packages import EDITORS, build_editor_packages
from src.tracing import implements_module

implements_module(
    "COM-2021", "REQ-500", note="the Makefile targets need the real make; the editor"
)


ROOT = Path(__file__).resolve().parents[2]
REVISION = "a" * 64
NEXT_REVISION = "b" * 64

# toolchains are fixtures.
needs_make = pytest.mark.skipif(
    shutil.which("make") is None, reason="needs make to run the Makefile targets"
)

TOOL = r"""
import json, os, sys, zipfile
from pathlib import Path

cwd = Path.cwd()
tool = Path(sys.argv[0]).name
revision = os.environ["SPEC_EDITOR_REVISION"]
assert revision == os.environ["SPEC_NEXT_BUILD_ID"]
assert revision == os.environ["NEXT_PUBLIC_BUILD_REVISION"]
assert os.environ["SPEC_NEXT_DIST_DIR"] == ".next"
with Path(os.environ["BUILD_LOG"]).open("a") as log:
    log.write(json.dumps({"tool": tool, "args": sys.argv[1:], "cwd": str(cwd),
                          "revision": revision}) + "\n")
if tool == os.environ.get("FAIL_TOOL"):
    sys.exit(17)
link = Path(os.environ["PIN_LINK"])
if link.resolve().name == revision:
    link.unlink()
    link.symlink_to(link.parent / "revisions" / os.environ["NEXT_REVISION"])
if tool == "npm":
    if sys.argv[1:] == ["ci"]:
        modules = cwd / "node_modules"
        modules.mkdir(exist_ok=True)
        (modules / "ready").touch()
    if sys.argv[1:] == ["run", "export"]:
        out = cwd / "out"
        out.mkdir()
        required_plugin = cwd / "required-plugin.txt"
        if required_plugin.exists():
            plugin = cwd / required_plugin.read_text()
            assert plugin.read_text() == "pinned plugin"
            assert (plugin.parents[1] / "node_modules/ready").exists()
            assert (plugin.parents[1] / "tools/build/source.ts").read_text() == "pinned build source"
        (out / "index.html").write_text(
            (cwd / "source.txt").read_text() + ' {"buildId":"' +
            os.environ.get("WRONG_WEBVIEW_REVISION", revision) + '"}')
elif tool == "node":
    dist = cwd / "dist"
    dist.mkdir()
    (dist / "extension.js").write_text((cwd / "src/extension.ts").read_text())
elif tool == "npx":
    assert sys.argv[1:6] == ["--no-install", "vsce", "package", "--no-dependencies", "--out"]
    with zipfile.ZipFile(sys.argv[6], "w") as archive:
        for name in ("package.json", "revision.txt"):
            archive.write(cwd / name, "extension/" + name)
        for path in (cwd / "dist").rglob("*"):
            if path.is_file():
                archive.write(path, "extension/" + path.relative_to(cwd).as_posix())
elif tool == "gradlew":
    assert sys.argv[1:] == ["buildPlugin", "--no-daemon"]
    out = cwd / "build/distributions"
    out.mkdir(parents=True)
    jar = cwd / "plugin.jar"
    with zipfile.ZipFile(jar, "w") as archive:
        archive.writestr("Plugin.class", (cwd / "src/Plugin.kt").read_text())
        for path in (cwd / "src/main/resources").rglob("*"):
            if path.is_file():
                archive.write(path, path.relative_to(cwd / "src/main/resources"))
    with zipfile.ZipFile(out / "plugin.zip", "w") as archive:
        archive.write(jar, "spec-editor/lib/plugin.jar")
elif tool == "cargo":
    assert os.environ["CARGO_TARGET_DIR"] == str(cwd / "target")
    assert sys.argv[1:] == ["build", "--locked", "--release", "--target", "wasm32-wasip1"]
    out = cwd / "target/wasm32-wasip1/release"
    out.mkdir(parents=True)
    (out / "spec_editor_zed.wasm").write_bytes(
        b"\0asm" + (cwd / "src/lib.rs").read_bytes())
else:
    raise AssertionError(tool)
"""


def _write(root, relative, content):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return path


def _files(root):
    return {
        str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()
    }


@pytest.fixture
def package_build(tmp_path, monkeypatch):
    pin = tmp_path / "builds/revisions" / REVISION
    _write(pin, ".blue-revision.json", json.dumps({"revision": REVISION}))
    for editor in EDITORS:
        package = pin / f"packages/{editor}-extension"
        _write(package, "package.json", '{"version":"2.0.0"}')
        _write(package, "dist/stale.txt", "stale output")
    _write(pin, "packages/vscode-extension/src/extension.ts", "pinned vscode")
    _write(pin, "packages/vscode-extension/src/bridge.js", "pinned bridge")
    _write(
        pin, "packages/vscode-extension/src/diagramView.js", "pinned diagram runtime"
    )
    _write(pin, "packages/jetbrains-extension/src/Plugin.kt", "pinned jetbrains")
    _write(
        pin,
        "packages/jetbrains-extension/src/main/resources/frontend/stale.js",
        "stale webview",
    )
    _write(pin, "packages/zed-extension/src/lib.rs", "pinned zed")
    _write(pin, "packages/zed-extension/extension.toml", 'id = "spec-editor"')
    _write(
        pin,
        "packages/zed-extension/target/wasm32-wasip1/release/spec_editor_zed.wasm",
        "stale wasm",
    )
    _write(pin, "packages/frontend/out/index.html", "stale webview")
    _write(pin, "packages/frontend/source.txt", "pinned current sections")
    _write(
        pin,
        "packages/frontend/required-plugin.txt",
        "../../plugins/sample/src/index.ts",
    )
    _write(pin, "plugins/sample/package.json", "{}")
    _write(pin, "plugins/sample/src/index.ts", "pinned plugin")
    _write(pin, "plugins/sample/tools/build/source.ts", "pinned build source")
    _write(pin, "packages/e2e/package.json", "{}")
    _write(pin, "packages/e2e-kit/package.json", "{}")
    _write(pin, "scripts/build.js", "// pinned build script")
    wrapper = _write(
        pin, "packages/jetbrains-extension/gradlew", f"#!{sys.executable}\n{TOOL}"
    )
    wrapper.chmod(0o755)
    later = tmp_path / "builds/revisions" / NEXT_REVISION
    _write(later, ".blue-revision.json", json.dumps({"revision": NEXT_REVISION}))
    link = tmp_path / "builds/current"
    link.symlink_to(pin)

    # A real working directory with different sources must never be consulted.
    working = tmp_path / "working"
    for editor in EDITORS:
        _write(working, f"packages/{editor}-extension/source.txt", "wrong working tree")
    _write(working, "VERSION", "2.0.0")
    # A wrapper, not a symlink: a link to a virtual environment's interpreter
    # from another folder loses that environment's installed packages.
    python = _write(
        working,
        ".venv/bin/python",
        f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n',
    )
    python.chmod(0o755)
    for tool in ("npm", "npx", "node", "cargo"):
        executable = _write(tmp_path, f"bin/{tool}", f"#!{sys.executable}\n{TOOL}")
        executable.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path / "bin") + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("PYTHONPATH", str(ROOT))
    monkeypatch.setenv("BUILD_LOG", str(tmp_path / "build.log"))
    monkeypatch.setenv("PIN_LINK", str(link))
    monkeypatch.setenv("NEXT_REVISION", NEXT_REVISION)
    monkeypatch.setenv("CARGO_TARGET_DIR", str(tmp_path / "wrong-cargo-output"))
    monkeypatch.setenv("SPEC_NEXT_DIST_DIR", str(tmp_path / "wrong-next-output"))
    return pin, link, working, tmp_path / "output"


@needs_make
def test_make_builds_all_packages_from_one_pin_and_prints_each_revision(package_build):
    pin, link, working, output = package_build
    original = _files(pin)
    result = subprocess.run(
        [
            "make",
            "-f",
            str(ROOT / "Makefile"),
            "build-editor-packages",
            f"PINNED_BUILD={link}",
            f"EDITOR_PACKAGES_OUT={output}",
        ],
        cwd=working,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert link.resolve().name == NEXT_REVISION  # promotion during the first build
    assert _files(pin) == original  # builds must not mutate the pinned sources
    receipt = json.loads((output / REVISION / "packages.json").read_text())
    assert receipt["revision"] == REVISION
    assert receipt["source"] == str(pin)
    assert set(receipt["packages"]) == set(EDITORS)
    commands = [
        json.loads(line)
        for line in Path(os.environ["BUILD_LOG"]).read_text().splitlines()
    ]
    assert [Path(call["cwd"]).name for call in commands[:3]] == [
        "e2e-kit",
        "e2e",
        "frontend",
    ]
    assert all(call["revision"] == REVISION for call in commands)
    assert all(not Path(call["cwd"]).is_relative_to(pin) for call in commands)
    for editor, record in receipt["packages"].items():
        assert f"{editor}: revision {REVISION} ->" in result.stdout
        assert record["revision"] == REVISION
        artifact = output / REVISION / record["file"]
        assert REVISION in artifact.name
        assert record["sha256"] == hashlib.sha256(artifact.read_bytes()).hexdigest()
        with zipfile.ZipFile(artifact) as archive:
            assert not any("stale" in name for name in archive.namelist())
            if editor == "vscode":
                assert archive.read("extension/dist/extension.js") == b"pinned vscode"
                assert archive.read("extension/dist/bridge.js") == b"pinned bridge"
                assert (
                    archive.read("extension/dist/diagramView.js")
                    == b"pinned diagram runtime"
                )
                assert b"pinned current sections" in archive.read(
                    "extension/dist/out/index.html"
                )
                assert (
                    archive.read("extension/dist/out/revision.txt").decode().strip()
                    == REVISION
                )
                revision = archive.read("extension/revision.txt")
            elif editor == "jetbrains":
                revision = archive.read("spec-editor/revision.txt")
                with zipfile.ZipFile(
                    io.BytesIO(archive.read("spec-editor/lib/plugin.jar"))
                ) as jar:
                    assert "frontend/stale.js" not in jar.namelist()
                    assert jar.read("Plugin.class") == b"pinned jetbrains"
                    assert b"pinned current sections" in jar.read("frontend/index.html")
                    assert jar.read("revision.txt").decode().strip() == REVISION
            else:
                revision = archive.read("revision.txt")
                assert archive.read("extension.wasm") == b"\0asmpinned zed"
                assert archive.read("extension.toml") == b'id = "spec-editor"'
            assert revision.decode().strip() == REVISION


def test_incomplete_pin_never_uses_working_tree_sources(package_build, monkeypatch):
    pin, link, working, output = package_build
    monkeypatch.chdir(working)
    (pin / "packages/zed-extension").rename(pin / "packages/absent-zed")
    with pytest.raises(ValueError, match="missing: packages/zed-extension"):
        build_editor_packages(link, output)
    assert not output.exists()
    assert not Path(os.environ["BUILD_LOG"]).exists()


def test_build_failure_does_not_publish_packages_or_a_success_receipt(
    package_build, monkeypatch
):
    pin, link, working, output = package_build
    monkeypatch.setenv("FAIL_TOOL", "cargo")
    with pytest.raises(subprocess.CalledProcessError):
        build_editor_packages(link, output)
    assert not output.exists()


def test_output_cannot_modify_the_pinned_build(package_build):
    pin, link, working, output = package_build
    with pytest.raises(ValueError, match="outside the pinned build"):
        build_editor_packages(link, pin / "artifacts")


@pytest.mark.parametrize(
    "relative", ["packages/vscode-extension/src/working", "packages/vscode-extension"]
)
def test_build_input_symlink_cannot_read_the_working_tree(package_build, relative):
    pin, link, working, output = package_build
    source = pin / relative
    if source.exists():
        source.rename(source.with_name("original-source"))
    source.symlink_to(working)
    with pytest.raises(ValueError, match="outside the pinned build"):
        build_editor_packages(link, output)
    assert not output.exists()


def test_webview_must_be_exported_with_the_pinned_revision(package_build, monkeypatch):
    pin, link, working, output = package_build
    monkeypatch.setenv("WRONG_WEBVIEW_REVISION", NEXT_REVISION)
    with pytest.raises(ValueError, match="does not name the pinned revision"):
        build_editor_packages(link, output)
    assert not output.exists()


@pytest.mark.parametrize("marker", [{}, [], {"revision": "main"}])
def test_pin_requires_a_full_revision_marker(package_build, marker):
    pin, link, working, output = package_build
    (pin / ".blue-revision.json").write_text(json.dumps(marker))
    with pytest.raises(ValueError, match="full snapshot revision"):
        build_editor_packages(link, output)
    assert not output.exists()


@needs_make
@pytest.mark.parametrize("editor", EDITORS)
def test_individual_package_targets_use_the_pinned_builder(package_build, editor):
    pin, link, working, output = package_build
    result = subprocess.run(
        [
            "make",
            "-f",
            str(ROOT / "Makefile"),
            f"build-{editor}",
            f"PINNED_BUILD={link}",
            f"EDITOR_PACKAGES_OUT={output}",
        ],
        cwd=working,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    receipt = json.loads((output / REVISION / "packages.json").read_text())
    assert set(receipt["packages"]) == {editor}
    assert f"{editor}: revision {REVISION}" in result.stdout
