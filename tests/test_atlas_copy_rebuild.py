"""Applied Atlas copies rebuild their artifact and propagate npm failures.

Exercise the operator script with real git archives and npm processes in a
temporary receiving repository. The tiny build fixture makes no network calls.


"""

import json
import os
import runpy
import subprocess
import sys
from pathlib import Path

import pytest

from src.atlas_bundle import stale_atlas_bundle
from src.tracing import implements_module

implements_module("COM-1665")


COPY_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "atlas_copy2.py"
MARKER = "atlas-copy-marker-COM-1665"
CRATES = (
    "viz-core",
    "viz-source-spec-editor",
    "tracestorage",
    "se-model-index",
    "se-core-py",
)


@pytest.fixture
def copy_tree(tmp_path, monkeypatch):
    source = tmp_path / "source"
    target = tmp_path / "target"
    atlas = source / "plugins" / "atlas"
    (atlas / "src").mkdir(parents=True)
    (atlas / "src" / "marker.js").write_text(f'export default "{MARKER}";\n')
    (atlas / "build.mjs").write_text(
        "import {mkdirSync,readFileSync,writeFileSync} from 'node:fs';\n"
        "mkdirSync('dist-plugin',{recursive:true});\n"
        "writeFileSync('dist-plugin/atlas.js',readFileSync('src/marker.js'));\n"
    )
    (atlas / "package.json").write_text(
        json.dumps(
            {
                "name": "atlas-copy-fixture",
                "version": "1.0.0",
                "private": True,
                "scripts": {"build:plugin": "node build.mjs"},
            }
        )
    )
    (atlas / "package-lock.json").write_text(
        json.dumps(
            {
                "name": "atlas-copy-fixture",
                "version": "1.0.0",
                "lockfileVersion": 3,
                "packages": {"": {"name": "atlas-copy-fixture", "version": "1.0.0"}},
            }
        )
    )
    for name in CRATES:
        path = source / "crates" / name / "src"
        path.mkdir(parents=True)
        (path / "lib.rs").write_text("// copied crate\n")
    schema = source / "crates" / "viz-core" / "schema" / "snapshot.schema.json"
    schema.parent.mkdir()
    schema.write_text(
        json.dumps(
            {"$defs": {"Snapshot": {"properties": {"schemaVersion": {"const": 1}}}}}
        )
    )
    (source / "docs" / "core").mkdir(parents=True)
    (source / "docs" / "core" / "workspace-fragment.toml").write_text("[workspace]\n")
    (source / "Cargo.lock").write_text("version = 4\n")
    (source / ".cargo").mkdir()
    (source / ".cargo" / "config.toml").write_text("# workspace config\n")
    receiving_atlas = target / "plugins" / "atlas"
    (receiving_atlas / "dist-plugin").mkdir(parents=True)
    (receiving_atlas / "PROVENANCE.md").write_text(
        "Accepted snapshot schemaVersion: 1\n"
    )
    bundle = receiving_atlas / "dist-plugin" / "atlas.js"
    bundle.write_text("old bundle")
    os.utime(bundle, (1, 1))
    # Keep npm's cache/logs in the isolated tree as well.
    monkeypatch.setenv("npm_config_cache", str(tmp_path / "npm-cache"))
    monkeypatch.setenv("npm_config_offline", "true")
    monkeypatch.setenv("npm_config_audit", "false")
    monkeypatch.setenv("npm_config_fund", "false")
    original_expanduser = Path.expanduser
    locations = {
        "~/Documents/Droid/spec-editor2": target,
        "~/Documents/Droid/spec-editor-viz": source,
        "~/.spec-editor/operator/backups": tmp_path / "backups",
    }
    monkeypatch.setattr(
        Path,
        "expanduser",
        lambda path: locations.get(str(path), original_expanduser(path)),
    )
    return source, target


def run_copy(copy_tree, monkeypatch, *, apply=True, previous=None):
    source, _ = copy_tree
    for args in (
        ["init", "-q"],
        ["add", "."],
        [
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.test",
            "commit",
            "-qm",
            "fixture",
        ],
    ):
        subprocess.run(
            ["git", "-C", str(source), *args], check=True, capture_output=True
        )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(COPY_SCRIPT),
            "HEAD",
            *(["--apply"] if apply else []),
            *(["--previous2", previous] if previous else []),
        ],
    )
    monkeypatch.syspath_prepend(str(COPY_SCRIPT.parent.parent))
    return runpy.run_path(str(COPY_SCRIPT), run_name="__main__")


def test_applied_copy_builds_marker_from_copied_source(copy_tree, monkeypatch):
    run_copy(copy_tree, monkeypatch)
    atlas = copy_tree[1] / "plugins" / "atlas"
    assert MARKER in (atlas / "dist-plugin" / "atlas.js").read_text()
    assert stale_atlas_bundle(atlas) == ""


def test_recopy_rebuilds_changed_marker_and_preserves_owned_files(
    copy_tree, monkeypatch
):
    run_copy(copy_tree, monkeypatch)
    source, target = copy_tree
    previous = subprocess.check_output(
        ["git", "-C", str(source), "rev-parse", "HEAD"], text=True
    ).strip()
    atlas = target / "plugins" / "atlas"
    (atlas / "plugin.py").write_text("# owned by receiver\n")
    (source / "plugins" / "atlas" / "src" / "marker.js").write_text(
        'export default "second-copy-marker";\n'
    )
    run_copy(copy_tree, monkeypatch, previous=previous)
    assert "second-copy-marker" in (atlas / "dist-plugin" / "atlas.js").read_text()
    assert (atlas / "plugin.py").read_text() == "# owned by receiver\n"
    assert stale_atlas_bundle(atlas) == ""


def test_dry_run_keeps_bundle_and_does_not_run_npm(copy_tree, monkeypatch):
    atlas = copy_tree[0] / "plugins" / "atlas"
    (atlas / "package-lock.json").unlink()  # npm ci would fail if run
    with pytest.raises(SystemExit) as stopped:
        run_copy(copy_tree, monkeypatch, apply=False)
    assert stopped.value.code == 0
    target = copy_tree[1] / "plugins" / "atlas"
    assert (target / "dist-plugin" / "atlas.js").read_text() == "old bundle"
    assert not (target / "src").exists()


@pytest.mark.parametrize("failure", ["ci", "build", "stale", "missing", "newer_source"])
def test_applied_copy_fails_with_npm_error_or_stale_artifact(
    copy_tree, monkeypatch, capfd, failure
):
    atlas = copy_tree[0] / "plugins" / "atlas"
    if failure == "ci":
        package = json.loads((atlas / "package.json").read_text())
        package["scripts"]["preinstall"] = (
            "node -e \"console.error('ci-sentinel');process.exit(23)\""
        )
        (atlas / "package.json").write_text(json.dumps(package))
        (atlas / "build.mjs").write_text("throw new Error('build must not run');")
    elif failure == "build":
        (atlas / "build.mjs").write_text(
            "console.error('build-sentinel');process.exit(29);"
        )
    elif failure == "stale":
        (atlas / "build.mjs").write_text("// success without producing a bundle\n")
    elif failure == "missing":
        (atlas / "build.mjs").write_text(
            "import {unlinkSync} from 'node:fs';unlinkSync('dist-plugin/atlas.js');"
        )
    else:
        with (atlas / "build.mjs").open("a") as script:
            script.write(
                "import {utimesSync} from 'node:fs';utimesSync('src/marker.js',new Date(),new Date(Date.now()+60000));"
            )
    with pytest.raises(SystemExit) as stopped:
        run_copy(copy_tree, monkeypatch)
    assert stopped.value.code == {"ci": 23, "build": 29}.get(failure, 1)
    output = capfd.readouterr()
    assert "done: set 1" not in output.out
    if failure in {"ci", "build"}:
        assert f"{failure}-sentinel" in output.err
    if failure == "ci":
        assert "build must not run" not in output.err
    if failure == "stale":
        assert "older than the copy" in output.err
    if failure == "newer_source":
        assert "marker.js" in output.err
