"""Build editor packages from one explicitly pinned source snapshot.

Usage: python -m src.editor_packages --pinned-build /path/to/builds/se/current
The snapshot is resolved once and never modified. All tool output is rebuilt
in a temporary tree; packages and their revision receipt go to dist/editors.



same resolved pin as the .vsix and the output names each package's revision.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from src.tracing import implements, implements_module

implements_module(
    "COM-2021", "COM-2026", note="the JetBrains and Zed packages are rebuilt from the"
)


EDITORS = ("vscode", "jetbrains", "zed")
_IGNORE = shutil.ignore_patterns(
    "node_modules",
    ".git",
    ".gradle",
    ".intellijPlatform",
    ".next",
    ".vscode-test",
    "__pycache__",
    "runs",
    ".fixture",
    "test-results",
    "*.vsix",
    "*.zip",
)


def _copy_sources(source: Path, target: Path, root: Path) -> None:
    if not source.resolve().is_relative_to(root):
        raise ValueError(f"Build input points outside the pinned build: {source}")

    def ignore(directory: str, entries: list[str]) -> set[str]:
        skipped = set(_IGNORE(directory, entries))
        if Path(directory) == source and source.name != "scripts":
            skipped.update(
                set(entries)
                & {"build", "dist", "out", "target", "dist-plugin", "dist-harness"}
            )
        if (
            source.name == "jetbrains-extension"
            and Path(directory) == source / "src/main/resources"
        ):
            skipped.add("frontend")
        for name in set(entries) - skipped:
            path = Path(directory) / name
            if path.is_symlink() and not path.resolve().is_relative_to(root):
                raise ValueError(f"Build input points outside the pinned build: {path}")
        return skipped

    shutil.copytree(source, target, ignore=ignore)


@implements("COM-2021")
def build_editor_packages(
    pinned_build: Path, output: Path, editors: tuple[str, ...] = EDITORS
) -> dict:
    """Rebuild selected packages from the same resolved pin and print each revision."""
    root = pinned_build.resolve(strict=True)
    marker = json.loads((root / ".blue-revision.json").read_text(encoding="utf-8"))
    revision = marker.get("revision") if isinstance(marker, dict) else None
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{64}", revision):
        raise ValueError("Pinned build marker must name a full snapshot revision")
    if not editors or any(editor not in EDITORS for editor in editors):
        raise ValueError(f"Select editors from {EDITORS}")
    output = output.resolve()
    if output.is_relative_to(root):
        raise ValueError("Package output must be outside the pinned build")

    inputs = [f"packages/{editor}-extension" for editor in editors]
    plugin_packages = []
    if "vscode" in editors or "jetbrains" in editors:
        # The frontend's locked Playwright dependency lives in e2e; e2e in
        # turn has a local dependency on e2e-kit.
        inputs += ["packages/frontend", "packages/e2e", "packages/e2e-kit", "scripts"]
        # Frontend unit tests participate in Next's typecheck and import
        # plugin TypeScript. Copy and install those packages from this pin too.
        manifests = sorted((root / "plugins").glob("*/package.json"))
        manifests += sorted((root / "plugins").glob("*/ui/package.json"))
        for manifest in manifests:
            name = manifest.parent.relative_to(root).as_posix()
            plugin_packages.append(name)
            if not any(Path(name).is_relative_to(existing) for existing in inputs):
                inputs.append(name)
    missing = [name for name in inputs if not (root / name).is_dir()]
    if missing:
        raise ValueError(
            f"Pinned build {revision} is missing: {', '.join(missing)}. "
            "Create a new pinned build containing the editor sources."
        )

    env = {
        **os.environ,
        "SPEC_EDITOR_REVISION": revision,
        "SPEC_NEXT_BUILD_ID": revision,
        "NEXT_PUBLIC_BUILD_REVISION": revision,
        "SPEC_NEXT_DIST_DIR": ".next",
    }
    receipt: dict[str, Any] = {
        "revision": revision,
        "source": str(root),
        "packages": {},
    }
    print(
        f"Building editor packages from pinned revision {revision} ({root})", flush=True
    )
    with tempfile.TemporaryDirectory(prefix="spec-editor-packages-") as temporary:
        tree = Path(temporary)
        for name in inputs:
            _copy_sources(root / name, tree / name, root)

        def run(command: list[str], directory: Path) -> None:
            subprocess.run(command, cwd=directory, env=env, check=True)

        if "vscode" in editors or "jetbrains" in editors:
            for workspace in ("e2e-kit", "e2e", "frontend"):
                run(["npm", "ci"], tree / "packages" / workspace)
            for name in plugin_packages:
                run(["npm", "ci"], tree / name)
            frontend = tree / "packages/frontend"
            run(["npm", "run", "export"], frontend)
            webview = frontend / "out"
            if not (webview / "index.html").is_file():
                raise ValueError("Frontend build did not produce out/index.html")
            build_id = re.search(
                r'"buildId"\s*:\s*"([^"]+)"',
                (webview / "index.html").read_text(encoding="utf-8"),
            )
            if build_id is None or build_id.group(1) != revision:
                raise ValueError("Frontend build does not name the pinned revision")
            (webview / "revision.txt").write_text(revision + "\n", encoding="utf-8")

        artifacts = []
        for editor in editors:
            print(f"Building {editor}: revision {revision}", flush=True)
            package = tree / "packages" / f"{editor}-extension"
            if editor == "vscode":
                run(["npm", "ci"], package)
                run(["node", "esbuild.config.js", "--production"], package)
                for script in ("bridge.js", "diagramView.js"):
                    shutil.copy2(package / "src" / script, package / "dist" / script)
                shutil.copytree(webview, package / "dist/out")
                (package / "revision.txt").write_text(revision + "\n", encoding="utf-8")
                artifact = tree / f"spec-editor-vscode-{revision}.vsix"
                run(
                    [
                        "npx",
                        "--no-install",
                        "vsce",
                        "package",
                        "--no-dependencies",
                        "--out",
                        str(artifact),
                    ],
                    package,
                )
                with zipfile.ZipFile(artifact) as archive:
                    if (
                        archive.read("extension/revision.txt").decode().strip()
                        != revision
                    ):
                        raise ValueError("VSIX does not contain its source revision")
            elif editor == "jetbrains":
                resources = package / "src/main/resources"
                resources.mkdir(parents=True, exist_ok=True)
                shutil.copytree(webview, resources / "frontend")
                (resources / "revision.txt").write_text(
                    revision + "\n", encoding="utf-8"
                )
                run(["./gradlew", "buildPlugin", "--no-daemon"], package)
                archives = list((package / "build/distributions").glob("*.zip"))
                if len(archives) != 1:
                    raise ValueError(
                        "JetBrains build must produce exactly one plugin ZIP"
                    )
                artifact = tree / f"spec-editor-jetbrains-{revision}.zip"
                shutil.copy2(archives[0], artifact)
                with zipfile.ZipFile(artifact, "a") as archive:
                    top_levels = {name.split("/")[0] for name in archive.namelist()}
                    if len(top_levels) != 1:
                        raise ValueError(
                            "JetBrains ZIP must contain one plugin directory"
                        )
                    archive.writestr(
                        f"{top_levels.pop()}/revision.txt", revision + "\n"
                    )
            else:
                env["CARGO_TARGET_DIR"] = str(package / "target")
                run(
                    [
                        "cargo",
                        "build",
                        "--locked",
                        "--release",
                        "--target",
                        "wasm32-wasip1",
                    ],
                    package,
                )
                wasm = package / "target/wasm32-wasip1/release/spec_editor_zed.wasm"
                artifact = tree / f"spec-editor-zed-{revision}.zip"
                with zipfile.ZipFile(artifact, "w", zipfile.ZIP_DEFLATED) as archive:
                    archive.write(package / "extension.toml", "extension.toml")
                    archive.write(wasm, "extension.wasm")
                    archive.writestr("revision.txt", revision + "\n")
            artifacts.append((editor, artifact))

        # Publish local artifacts only after every requested build succeeded.
        destination = output / revision
        destination.mkdir(parents=True, exist_ok=True)
        for editor, artifact in artifacts:
            target = destination / artifact.name
            shutil.copy2(artifact, target)
            with target.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            receipt["packages"][editor] = {
                "revision": revision,
                "file": target.name,
                "sha256": digest,
            }
            print(f"{editor}: revision {revision} -> {target}", flush=True)
        (destination / "packages.json").write_text(
            json.dumps(receipt, indent=2) + "\n", encoding="utf-8"
        )
    return receipt


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pinned-build", required=True, type=Path)
    parser.add_argument("--output", type=Path, default=Path("dist/editors"))
    parser.add_argument("--editors", nargs="+", choices=EDITORS, default=EDITORS)
    args = parser.parse_args()
    try:
        build_editor_packages(args.pinned_build, args.output, tuple(args.editors))
    except (
        OSError,
        ValueError,
        KeyError,
        subprocess.CalledProcessError,
        zipfile.BadZipFile,
    ) as exc:
        parser.exit(1, f"Editor package build failed: {exc}\n")


if __name__ == "__main__":
    main()
