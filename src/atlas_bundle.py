"""Rebuild and check the Atlas artifact produced from a receiving copy.

Documentation files are no build input of the bundle, and no commit named in
documentation is compared with the bundle (COM-1666).





"""

from __future__ import annotations

import hashlib
import os
import subprocess
import tomllib
from collections.abc import Iterable, Iterator
from pathlib import Path, PurePosixPath

from src.tracing import implements, implements_module

implements_module("COM-1665", "COM-1666", "COM-1667", "COM-1763")


_IGNORED = {"node_modules", "target", "__pycache__", ".git", ".local"}
_INPUT_DIRS = ("src", "tools", "public", "speech", "crates", "profiles")
# Both `npm run types` and tools/build-wasm.mjs compile viz-core. Other
# workspace members enter the bundle only through its path dependencies.
_BUILD_CRATE = "crates/viz-core"
_ROOT_FILES = ("Cargo.toml", "Cargo.lock", ".cargo/config.toml")
_TOP_LEVEL_SUFFIXES = {".json", ".ts", ".mjs"}
#: Documentation is never a build input of the bundle (COM-1666, COM-1763).
_DOC_SUFFIXES = {".md", ".mdx", ".rst", ".txt"}
ATLAS_PLUGIN_DIR = "plugins/atlas"
_CRATE_MANIFESTS = {"Cargo.toml", "Cargo.lock", "build.rs"}


@implements("COM-1988")
def _build_crates(repo: Path) -> set[Path]:
    """Crates compiled by Atlas, including transitive Cargo path dependencies.

    The types exporter is an example, so dev dependencies join normal and
    build dependencies. Atlas builds for both the host and wasm targets.


    """
    repo = repo.resolve()
    pending = [repo / _BUILD_CRATE]
    crates: set[Path] = set()
    while pending:
        crate = pending.pop().resolve()
        if crate in crates:
            continue
        crates.add(crate)
        manifest = crate / "Cargo.toml"
        if not manifest.is_file():
            continue
        try:
            data = tomllib.loads(manifest.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError:
            # The manifest itself remains an input; let the build report
            # its syntax error rather than breaking the freshness check.
            continue
        tables = [data, *data.get("target", {}).values()]
        kinds = ["dependencies", "build-dependencies"]
        if crate == repo / _BUILD_CRATE:
            kinds.append("dev-dependencies")
        for table in tables:
            for kind in kinds:
                for name, dependency in table.get(kind, {}).items():
                    if not isinstance(dependency, dict):
                        continue
                    base = crate
                    if dependency.get("workspace"):
                        try:
                            workspace = tomllib.loads(
                                (repo / "Cargo.toml").read_text(encoding="utf-8")
                            )
                        except tomllib.TOMLDecodeError:
                            continue
                        dependency = (
                            workspace.get("workspace", {})
                            .get("dependencies", {})
                            .get(name)
                        )
                        base = repo
                    if isinstance(dependency, dict) and "path" in dependency:
                        pending.append(base / dependency["path"])
    return crates


@implements("COM-1988")
def is_root_crate_input(path: str | Path) -> bool:
    """Whether a file under a root crate is read by the Atlas build.

    Only Rust sources and build manifests are; the Python bridge of the native
    core (crates/se-core-py/python) is not.


    """
    p = PurePosixPath(str(path).replace("\\", "/"))
    return p.suffix == ".rs" or p.name in _CRATE_MANIFESTS


@implements("COM-1988")
def is_tools_input(path: str | Path) -> bool:
    """Whether a file under plugins/atlas/tools can enter the bundle.

    Test files (tools/tests) and check scripts (check-*, check_*) never do.


    """
    p = PurePosixPath(str(path).replace("\\", "/"))
    return (
        not {"tests", "__tests__"}.intersection(p.parts[:-1])
        and not p.name.startswith(("check-", "check_", "test-", "test_"))
        and not p.stem.endswith("_test")
        and ".test." not in p.name
        and ".spec." not in p.name
    )


def _is_documentation(path: str | Path) -> bool:
    return Path(path).suffix.lower() in _DOC_SUFFIXES


def _files(directory: Path, *, crate: bool = False) -> Iterator[Path]:
    for root, dirs, files in os.walk(directory):
        dirs[:] = [name for name in dirs if name not in _IGNORED]
        yield from (
            Path(root) / name
            for name in files
            if not _is_documentation(name) and (not crate or is_root_crate_input(name))
        )


def atlas_bundle_inputs(atlas: Path) -> Iterator[Path]:
    """Build inputs, including the copied Rust workspace; exclude generated output
    and documentation."""
    for name in _INPUT_DIRS:
        for path in _files(atlas / name):
            if name != "tools" or is_tools_input(path.relative_to(atlas / name)):
                yield path
    for path in atlas.iterdir():
        if path.is_file() and path.suffix in _TOP_LEVEL_SUFFIXES:
            yield path
    repo = atlas.parent.parent
    for crate in sorted(_build_crates(repo)):
        yield from _files(crate, crate=True)
    for name in _ROOT_FILES:
        path = repo / name
        if path.is_file():
            yield path


@implements("COM-1763")
def is_atlas_bundle_input(path: str, *, repo_root: str | Path | None = None) -> bool:
    """Whether a repo-relative ``path`` is a build input of the Atlas bundle."""
    parts = PurePosixPath(str(path).replace("\\", "/")).parts
    if not parts or _is_documentation(path) or _IGNORED.intersection(parts):
        return False
    if "/".join(parts) in _ROOT_FILES:
        return True
    if len(parts) > 2 and parts[0] == "crates":
        repo = (
            Path(repo_root)
            if repo_root is not None
            else Path(__file__).resolve().parents[1]
        )
        candidate = repo.resolve().joinpath(*parts)
        return is_root_crate_input(parts[-1]) and any(
            candidate.is_relative_to(crate) for crate in _build_crates(repo)
        )
    if parts[:2] != tuple(ATLAS_PLUGIN_DIR.split("/")):
        return False
    rest = parts[2:]
    if not rest:
        return False
    if len(rest) == 1:
        return PurePosixPath(rest[0]).suffix in _TOP_LEVEL_SUFFIXES
    if rest[0] == "tools":
        return len(rest) > 1 and is_tools_input("/".join(rest[1:]))
    return len(rest) > 1 and rest[0] in _INPUT_DIRS


@implements("COM-1763")
def touched_atlas_bundle_inputs(edited: Iterable[str]) -> list[str]:
    """The edited paths that are build inputs of the Atlas bundle."""
    return [str(p) for p in edited if is_atlas_bundle_input(str(p))]


@implements("COM-2036")
def atlas_bundle_input_fingerprint(atlas: str | Path) -> str:
    """Fingerprint the selected inputs independently of any generated bundle.

    Include every path, timestamp and size: the maximum timestamp alone can
    stay unchanged when another input is edited, added or removed.


    """
    atlas = Path(atlas)
    digest = hashlib.sha256()
    for path in sorted(atlas_bundle_inputs(atlas)):
        stat = path.stat()
        digest.update(f"{path}\0{stat.st_mtime_ns}\0{stat.st_size}\0".encode())
    return digest.hexdigest()


@implements("COM-1666")
def stale_atlas_bundle(atlas: str | Path, *, copied_at: float | None = None) -> str:
    """Explain a missing/stale bundle, or return an empty string.

    The bundle is stale when it is older than the copy or any of its build
    inputs; documentation files and commits named in them are not compared.


    """
    atlas = Path(atlas)
    bundle = atlas / "dist-plugin" / "atlas.js"
    if not bundle.is_file():
        return "dist-plugin/atlas.js is missing"
    built_at = bundle.stat().st_mtime_ns
    if copied_at is not None and built_at < int(copied_at * 1_000_000_000):
        return "dist-plugin/atlas.js is older than the copy"
    for path in atlas_bundle_inputs(atlas):
        if path.stat().st_mtime_ns > built_at:
            return f"dist-plugin/atlas.js is older than {path}"
    return ""


@implements("COM-1665")
def rebuild_atlas_bundle(
    atlas: str | Path, *, copied_at: float, capture: bool = False
) -> Path:
    """Install pinned dependencies, build, and reject an absent or stale artifact.

    npm inherits stdout/stderr unless ``capture`` is set, which keeps the output
    on the CalledProcessError. CalledProcessError preserves the failing command
    and its exit code for the operator's CLI.


    """
    atlas = Path(atlas)
    for command in (["npm", "ci"], ["npm", "run", "build:plugin"]):
        subprocess.run(
            command, cwd=atlas, check=True, capture_output=capture, text=capture
        )
    detail = stale_atlas_bundle(atlas, copied_at=copied_at)
    if detail:
        raise ValueError(detail)
    return atlas / "dist-plugin" / "atlas.js"


@implements("COM-1788.include_import_build")
def main() -> int:
    """Expose the same input inventory and artifact check to delivery."""
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("inputs", "check"))
    parser.add_argument("--repo-root", type=Path, required=True)
    parser.add_argument("--built-after", type=Path)
    args = parser.parse_args()
    root = args.repo_root.resolve()
    atlas = root / ATLAS_PLUGIN_DIR
    if args.action == "inputs":
        for path in sorted(atlas_bundle_inputs(atlas)):
            print(path.relative_to(root).as_posix())
        return 0
    detail = stale_atlas_bundle(
        atlas,
        copied_at=args.built_after.stat().st_mtime if args.built_after else None,
    )
    if detail:
        print(detail)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
