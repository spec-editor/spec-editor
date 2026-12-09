"""Shared install/rollback operations for the runtime/tracestorage store."""

import argparse
import json
import shutil
import tempfile
from pathlib import Path

from src.tracing import implements, implements_module

implements_module("COM-1690", "COM-1691")


STORE_DIR = "runtime/tracestorage"
STORE_FILE = "events.sqlite"


class StoreTargetError(RuntimeError):
    """The target is not a store and not empty, or the move cannot be done."""


def _is_store(path: Path) -> bool:
    return (path / STORE_FILE).is_file()


@implements("COM-1690", note="copy the migrated store into runtime/tracestorage.")
def install_store(source: str | Path, project: str | Path) -> Path:
    """

    Refuses an existing non-empty target without events.sqlite at its top, so
    the store is never nested. An absent (or empty) target receives the store.
    """
    source, target = Path(source), Path(project) / STORE_DIR
    resolved_source, resolved_target = source.resolve(), target.resolve()
    if resolved_source.is_relative_to(
        resolved_target
    ) or resolved_target.is_relative_to(resolved_source):
        raise StoreTargetError(
            f"install_store refused: source {source} and target {target} overlap"
        )
    if not _is_store(source):
        raise StoreTargetError(
            f"install_store: source {source} is not a store (no {STORE_FILE} at its top)"
        )
    if target.is_symlink():
        raise StoreTargetError(f"install_store refused: target {target} is a symlink")
    if target.exists():
        if not target.is_dir() or (any(target.iterdir()) and not _is_store(target)):
            raise StoreTargetError(
                f"install_store refused: target {target} is non-empty and is not a store "
                f"(no {STORE_FILE} at its top)"
            )
    target.parent.mkdir(parents=True, exist_ok=True)
    # Finish copying before replacing an existing store. A failed copy leaves
    # the installed store untouched and an absent target absent.
    with tempfile.TemporaryDirectory(
        prefix=".tracestorage-install-", dir=target.parent
    ) as temporary:
        staging = Path(temporary) / "store"
        previous = Path(temporary) / "previous"
        shutil.copytree(source, staging)
        if target.exists():
            target.rename(previous)
        try:
            staging.rename(target)
        except OSError:
            if previous.exists():
                previous.rename(target)
            raise
    return target


@implements("COM-1691", note="move runtime/tracestorage/ out of the project.")
def rollback_store(project: str | Path, destination: str | Path) -> Path | None:
    """

    Run before the previous release starts so the legacy guard does not
    refuse legacy opens. ``destination`` must lie outside the project and
    must not exist or must be an empty directory. The store lands directly at
    destination, never nested inside it.
    """
    project, destination = Path(project).resolve(), Path(destination)
    store = project / STORE_DIR
    if not store.exists():
        return None
    if destination.is_symlink():
        raise StoreTargetError(
            f"rollback_store refused: destination {destination} is a symlink"
        )
    destination = destination.resolve()
    if destination.is_relative_to(project):
        raise StoreTargetError(
            f"rollback_store refused: destination {destination} is inside the project"
        )
    if destination.exists() and (
        not destination.is_dir() or any(destination.iterdir())
    ):
        raise StoreTargetError(
            f"rollback_store refused: destination {destination} exists and is not empty"
        )
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        destination.rmdir()  # shutil.move would otherwise nest inside it.
    shutil.move(str(store), str(destination))
    return destination


def main() -> None:
    """Offline store placement for the migration window and rollback runbook."""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="operation", required=True)
    install = commands.add_parser(
        "install", help="Install a migrated store into a project"
    )
    install.add_argument("source", type=Path)
    install.add_argument("project", type=Path)
    rollback = commands.add_parser(
        "rollback", help="Move a project's store outside the project"
    )
    rollback.add_argument("project", type=Path)
    rollback.add_argument("destination", type=Path)
    args = parser.parse_args()
    try:
        store = (
            install_store(args.source, args.project)
            if args.operation == "install"
            else rollback_store(args.project, args.destination)
        )
    except (StoreTargetError, OSError) as error:
        parser.exit(1, f"{error}\n")
    print(json.dumps({"store": str(store) if store is not None else None}))


if __name__ == "__main__":
    main()
