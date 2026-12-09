"""select_storage_backend: the config-chosen StorageAdapter (COM-2668)."""

from __future__ import annotations

import os
from pathlib import Path

from src.config.layered_settings import LOCAL_FILE, _read_yaml
from src.storage.adapter import StorageAdapter
from src.tracing import implements, implements_module

implements_module("COM-2668")

BACKENDS = ("filesystem", "graph")
DEFAULT_BACKEND = "filesystem"
_ENV_VAR = "SPEC_EDITOR_STORAGE_BACKEND"


@implements("COM-2668")
def storage_backend_name(
    project_path: str | Path, *, env: dict[str, str] | None = None
) -> str:
    """The backend named by ``SPEC_EDITOR_STORAGE_BACKEND``, else ``storage_backend``
    in ``local.yaml``, else ``filesystem``. An unknown name is an error."""
    environ = os.environ if env is None else env
    local = _read_yaml(Path(project_path) / LOCAL_FILE)
    name = environ.get(_ENV_VAR) or local.get("storage_backend") or DEFAULT_BACKEND
    name = str(name).strip().lower()
    if name not in BACKENDS:
        raise ValueError(
            f"unknown storage backend {name!r}; expected one of {BACKENDS}"
        )
    return name


@implements("COM-2668", "COM-1357", "COM-2817")
def select_storage_backend(
    project_path: str | Path, *, env: dict[str, str] | None = None
) -> StorageAdapter:
    """Return the StorageAdapter the config selects for ``project_path``.

    The filesystem backend comes from the storage registry (COM-1357).
    FilesystemStorage (.md, the git export/import format) or GraphStorage
    (embedded LadybugDB). Callers only see the StorageAdapter interface.
    """
    name = storage_backend_name(project_path, env=env)
    if name == "graph":
        from src.storage.graph_storage import GraphStorage

        return GraphStorage(project_path)
    from src.storage.filesystem import shared_storage

    return shared_storage(project_path)


def _close(store: StorageAdapter) -> None:
    close = getattr(store, "close", None)
    if close:
        close()


def _load_model(source: StorageAdapter, target: StorageAdapter) -> None:
    """Write every element of ``source`` into ``target``, in ``source`` order."""
    for summary in source.list_all():
        target.write_element(source.read_element(summary.id), dedupe_by_title=False)


def _reads(store: StorageAdapter) -> dict[str, object]:
    """The result of every backend-independent StorageAdapter read."""

    def dump(items) -> list[dict]:
        return [i.model_dump(mode="json") for i in items]

    summaries = store.list_all()
    out: dict[str, object] = {
        "list_all": dump(summaries),
        "list_all[1:2]": dump(store.list_all(offset=1, limit=1)),
        "count_all": store.count_all(),
        "exists:<missing>": store.exists("MISSING-0"),
        "search:<empty>": dump(store.search("")),
    }
    for aspect in sorted({s.aspect for s in summaries}):
        out[f"list_aspect:{aspect}"] = dump(store.list_aspect(aspect))
        out[f"list_aspect:{aspect}[1:2]"] = dump(store.list_aspect(aspect, 1, 1))
        out[f"count_aspect:{aspect}"] = store.count_aspect(aspect)
    for s in summaries:
        out[f"read_element:{s.id}"] = store.read_element(s.id).model_dump(mode="json")
        out[f"exists:{s.id}"] = store.exists(s.id)
        out[f"find_related:{s.id}"] = dump(store.find_related(s.id))
        out[f"search:{s.id}"] = dump(store.search(s.id))
        if s.title:
            out[f"search_title:{s.id}"] = dump(store.search(s.title))
    return out


@implements("COM-2669")
def switch_storage_backend(
    project_path: str | Path,
    target: str = "graph",
    *,
    env: dict[str, str] | None = None,
) -> dict[str, object]:
    """Switch the live backend to ``target`` only after proving read parity.

    The model is loaded into the target backend on a copy of the live model and
    every StorageAdapter read of both backends is compared. Only when all
    results are equal is the model loaded into the live target and
    ``storage_backend`` written to ``local.yaml``; on any difference nothing
    live changes. Returns ``{"switched": bool, "differences": [read names]}``.
    (``SPEC_EDITOR_STORAGE_BACKEND``, when set, still overrides local.yaml.)
    """
    import shutil
    import tempfile

    from src.config.layered_settings import (
        read_project_settings,
        write_project_settings,
    )
    from src.storage.remote import TOKEN_FILE

    if target not in BACKENDS:
        raise ValueError(
            f"unknown storage backend {target!r}; expected one of {BACKENDS}"
        )
    project = Path(project_path)
    current = storage_backend_name(project, env=env)
    if current == target:
        return {"switched": False, "differences": []}

    def open_backend(path: Path, name: str) -> StorageAdapter:
        return select_storage_backend(path, env={_ENV_VAR: name})

    with tempfile.TemporaryDirectory(prefix="switch-backend-") as tmp:
        copy, trial = Path(tmp) / "model", Path(tmp) / "trial"
        shutil.copytree(
            project,
            copy,
            # Without the owner's token the copy is read itself, never through
            # the running server.
            ignore=shutil.ignore_patterns(
                ".git", "node_modules", ".venv", TOKEN_FILE.name
            ),
        )
        trial.mkdir()
        source, loaded = open_backend(copy, current), open_backend(trial, target)
        try:
            _load_model(source, loaded)
            before, after = _reads(source), _reads(loaded)
        finally:
            _close(source)
            _close(loaded)
    differences = sorted(
        k for k in before.keys() | after.keys() if before.get(k) != after.get(k)
    )
    if differences:
        return {"switched": False, "differences": differences}

    live_source, live_target = (
        open_backend(project, current),
        open_backend(project, target),
    )
    try:
        _load_model(live_source, live_target)
    finally:
        _close(live_source)
        _close(live_target)
    settings = read_project_settings(project)
    settings["storage_backend"] = target
    write_project_settings(project, settings)
    return {"switched": True, "differences": []}
