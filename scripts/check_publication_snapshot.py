#!/usr/bin/env python3
"""Check a publication snapshot against the public tree before publishing.

    .venv/bin/python scripts/check_publication_snapshot.py [--export] SNAPSHOT_DIR

With --export the snapshot is first written into SNAPSHOT_DIR (new or empty),
so lint, build and tests can run on it without private plugin directories.

The public repository receives the tree state as one initial commit. This
check compares SNAPSHOT_DIR with the current files of the public tree and
prints every violation as `reason  path`. Exit code 1 on any violation, so
the publication step does not run.

"""

from __future__ import annotations

import ast
import importlib.util
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.tracing import implements
SKIP_DIRS = {".git"}


def _load_audit():
    spec = importlib.util.spec_from_file_location(
        "check_public_tree", ROOT / "scripts" / "check_public_tree.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


#: The audit's private parts (the project model aspects/, the local methodology.yaml),
#: which a runner checkout may track as ordinary files (COM-2105).
PRIVATE_PARTS: tuple[str, ...] = _load_audit().PRIVATE_PARTS


@implements("COM-610")
def _private(rel: str) -> bool:
    """A path outside publication, including the private project model."""
    audit = _load_audit()
    return rel.startswith(PRIVATE_PARTS) or audit._private(rel)


@implements("COM-608")
def tracked_files(root: Path) -> set[str]:
    """The shared public-tree list, including untracked, non-ignored files."""
    audit = _load_audit()
    audit.ROOT = root
    return set(audit.public_tree_files())


def snapshot_files(snapshot: Path) -> set[str]:
    return {
        p.relative_to(snapshot).as_posix()
        for p in snapshot.rglob("*")
        if p.is_file() and not SKIP_DIRS & set(p.relative_to(snapshot).parts)
    }


def audit_snapshot(snapshot: Path, files: set[str]) -> list[tuple[str, str]]:
    """Run the public-tree audit (COM-385) with the snapshot as the tree."""
    audit = _load_audit()
    audit.ROOT = snapshot
    audit.candidate_files = lambda: sorted(files)
    import contextlib
    import io

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = audit.main()
    if code == 0:
        return []
    return [
        ("audit", line.strip())
        for line in buf.getvalue().splitlines()[2:]
        if line.strip()
    ]


@implements("COM-2856")
def verify_export_imports(snapshot: Path, root: Path = ROOT) -> None:
    """Resolve project imports against the export, never the checkout or sys.modules.

    Inspect function bodies too, without running application code or test fixtures.
    Third-party dependencies belong to the core installation, not the snapshot.
    So do the core's own modules when ROOT is another checkout (a plugin's).
    """
    roots = {
        p.stem if p.is_file() else p.name
        for p in root.iterdir()
        if p.suffix == ".py" or p.is_dir() and p.name.isidentifier()
    }
    roots.update({"src", "data", "scripts", "plugins"})
    missing = set()

    def exists(name, base=snapshot):
        path = base.joinpath(*name.split("."))
        return path.with_suffix(".py").is_file() or path.is_dir()

    def from_core(name):
        return root.resolve() != ROOT and exists(name, ROOT) and not exists(name, root)

    def inspect_nodes(nodes, package, optional=False):
        for node in nodes:
            if isinstance(node, ast.Try):
                catches_import = any(
                    handler.type is None or any(
                        isinstance(part, ast.Name) and part.id in {
                            "ImportError", "ModuleNotFoundError", "Exception", "BaseException",
                        }
                        for part in ast.walk(handler.type)
                    )
                    for handler in node.handlers
                )
                inspect_nodes(node.body, package, optional or catches_import)
                for handler in node.handlers:
                    inspect_nodes(handler.body, package, optional)
                inspect_nodes(node.orelse + node.finalbody, package, optional)
                continue
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                name = node.module or ""
                if node.level:
                    name = importlib.util.resolve_name("." * node.level + name, package)
                names = [name]
                path = snapshot.joinpath(*name.split("."))
                if path.is_dir():
                    init = path / "__init__.py"
                    tree = ast.parse(init.read_bytes()) if init.is_file() else ast.Module(body=[], type_ignores=[])
                    symbols = {
                        part.id for part in ast.walk(tree)
                        if isinstance(part, ast.Name) and isinstance(part.ctx, ast.Store)
                    }
                    symbols.update(
                        part.name for part in ast.walk(tree)
                        if isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                    )
                    symbols.update(
                        alias.asname or alias.name.split(".")[0]
                        for part in ast.walk(tree) if isinstance(part, (ast.Import, ast.ImportFrom))
                        for alias in part.names
                    )
                    if "*" not in symbols:
                        names += [f"{name}.{alias.name}" for alias in node.names
                                  if alias.name != "*" and alias.name not in symbols]
            for name in names:
                if (
                    not optional and name.split(".")[0] in roots
                    and not exists(name) and not from_core(name)
                ):
                    missing.add(name)
            inspect_nodes(list(ast.iter_child_nodes(node)), package, optional)

    for rel in sorted(snapshot_files(snapshot)):
        path = Path(rel)
        if path.suffix != ".py" or any(
            part in {"tests", "fixtures", "examples"} for part in path.parts
        ) or path.name.startswith("test_") or not all(
            part.isidentifier() for part in path.parts[:-1]
        ):
            continue
        package = ".".join(path.parts[:-1])
        inspect_nodes(ast.parse((snapshot / rel).read_bytes()).body, package)
    if missing:
        raise SystemExit("export imports missing module(s): " + ", ".join(sorted(missing)))


@implements("COM-608")
def check(snapshot: Path, root: Path = ROOT) -> list[tuple[str, str]]:
    expected = tracked_files(root)
    actual = snapshot_files(snapshot)
    found: list[tuple[str, str]] = []
    if not actual:
        found.append((str(snapshot), "snapshot is empty"))
    for rel in sorted(expected - actual):
        found.append(
            (rel, "public file is missing from the snapshot")
        )
    for rel in sorted(actual - expected):
        found.append((rel, "snapshot file is not in the public tree"))
    for rel in sorted(expected & actual):
        if (root / rel).read_bytes() != (snapshot / rel).read_bytes():
            found.append((rel, "snapshot content differs from the public tree"))
    for rel in sorted(actual):
        if _private(rel):
            found.append((rel, "plugin or private directory path in the snapshot"))
    for where, line in audit_snapshot(snapshot, actual):
        found.append((where, f"public-tree audit: {line}"))
    return found


@implements("COM-608")
def export_snapshot(target: Path, root: Path = ROOT) -> None:
    """Write the current public-tree files into TARGET (new or empty dir)."""
    target.mkdir(parents=True, exist_ok=True)
    if any(target.iterdir()):
        raise SystemExit(f"export directory is not empty: {target}")
    for rel in sorted(tracked_files(root)):
        dest = target / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / rel, dest)
    verify_export_imports(target, root)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    export = bool(args) and args[0] == "--export"
    if export:
        args = args[1:]
    if len(args) != 1 or not (export or Path(args[0]).is_dir()):
        print(
            "usage: check_publication_snapshot.py [--export] SNAPSHOT_DIR",
            file=sys.stderr,
        )
        return 2
    if export:
        export_snapshot(Path(args[0]).resolve())
    violations = check(Path(args[0]).resolve())
    if violations:
        print(f"{len(violations)} violation(s):\n")
        for path, reason in violations:
            print(f"  {path}: {reason}")
        return 1
    print("OK: snapshot matches the public tree.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
