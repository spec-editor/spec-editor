"""Unknown fields of a project configuration file: skipped, and said out loud.

A configuration file of the project (``local.yaml``, ``agents.yaml``,
``methodology.yaml``, the model registry under ``config/``) is read live by
whichever build is running, and that build may be older than the file: a
newer build's field written into it is a field the running one has never
heard of. Refusing the whole file for it stopped every decision that read the
file, so a loader of such a file skips what it does not know instead — and
validates everything it does know exactly as before: a known field with a
wrong value still fails the load.

Skipping is never silent. :func:`skip_unknown_fields` (or
:func:`split_unknown_fields` followed by :func:`report_unknown_fields`, for a
loader that walks the file itself) returns the dotted path of every skipped
field, logs each one once per process as a ``config_unknown_field_skipped``
warning naming the file and the path, and keeps the latest list per file for
whoever asks afterwards (:func:`reported_unknown_fields`).

What counts as known is the schema itself: the fields — and their aliases —
of the pydantic model the section is validated into, followed into nested
models, lists, tuples, mappings and optional values. A model that keeps
extra keys on purpose (``extra="allow"``) keeps them here too; they are not
skipped, so they are not reported.

Only schemas that parse a project configuration file go through here.
Internal records (journal payloads, tool arguments, model output contracts)
stay strict: an unknown key there is a defect of the writer, not a newer
build.
"""

from __future__ import annotations

import threading
import types
import typing
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, get_args, get_origin

import structlog
from pydantic import BaseModel

from src.tracing import implements

__all__ = [
    "UNKNOWN_FIELD_EVENT",
    "report_unknown_fields",
    "reported_unknown_fields",
    "reset_unknown_field_reports",
    "skip_unknown_fields",
    "split_unknown_fields",
]

logger = structlog.get_logger(__name__)

#: The log event one skipped field is reported as.
UNKNOWN_FIELD_EVENT = "config_unknown_field_skipped"

_LOCK = threading.Lock()

#: Every ``(file, field)`` already logged by this process — a field is
#: warned about once, however often its file is re-read.
_LOGGED: set[tuple[str, str]] = set()

#: The latest skipped fields, per file and per section of it a loader owns.
_CURRENT: dict[str, dict[str, tuple[str, ...]]] = {}


@implements("MOD-005.split_unknown_fields", "COM-875")
def split_unknown_fields(
    model: type[BaseModel], data: Any, prefix: str = ""
) -> tuple[Any, tuple[str, ...]]:
    """``data`` without the keys ``model`` does not declare, and where they were.




    Args:
        model: the schema the data is about to be validated into.
        data: the raw value read from the file. Anything other than a mapping
            is returned unchanged — judging its shape is the schema's job.
        prefix: the dotted path of ``data`` inside its file, prepended to
            every reported path (``""`` for the file's root).

    Returns:
        The data with every unknown key removed (nested ones included), and
        the dotted path of each removed key in file order — e.g.
        ``models[0].price.cache_hit_per_m``.
    """
    found: list[str] = []
    cleaned = _strip_model(model, data, prefix, found)
    return cleaned, tuple(found)


@implements("MOD-005.report_unknown_fields", "COM-876")
def report_unknown_fields(
    file: str | Path, fields: Sequence[str], *, section: str = ""
) -> tuple[str, ...]:
    """Record and log the fields a loader skipped in ``file``.




    ``section`` names the part of the file the loader owns (``""`` for the
    whole file), so two loaders reading different sections of one file keep
    their own lists and a fixed section clears only its own. Each
    ``(file, field)`` is logged once per process.

    Returns:
        ``fields``, as a tuple, for the caller to keep.
    """
    name = str(file)
    paths = tuple(dict.fromkeys(fields))
    with _LOCK:
        sections = _CURRENT.setdefault(name, {})
        if paths:
            sections[section] = paths
        else:
            sections.pop(section, None)
        fresh = [path for path in paths if (name, path) not in _LOGGED]
        _LOGGED.update((name, path) for path in fresh)
    for path in fresh:
        logger.warning(UNKNOWN_FIELD_EVENT, file=name, field=path)
    return paths


@implements("MOD-005.skip_unknown_fields", "COM-875")
def skip_unknown_fields(
    model: type[BaseModel],
    data: Any,
    *,
    file: str | Path,
    prefix: str = "",
) -> tuple[Any, tuple[str, ...]]:
    """:func:`split_unknown_fields`, then :func:`report_unknown_fields`.




    ``prefix`` is both where ``data`` sits in ``file`` and the section the
    report is kept under.
    """
    cleaned, fields = split_unknown_fields(model, data, prefix)
    return cleaned, report_unknown_fields(file, fields, section=prefix)


@implements("MOD-005.reported_unknown_fields", "COM-876")
def reported_unknown_fields(
    file: str | Path | None = None,
) -> dict[str, tuple[str, ...]]:
    """The fields skipped at the latest load, by file.




    ``file`` given narrows the answer to that one file (an empty mapping when
    nothing of it was skipped).
    """
    with _LOCK:
        names = [str(file)] if file is not None else list(_CURRENT)
        result: dict[str, tuple[str, ...]] = {}
        for name in names:
            paths = tuple(
                path for section in _CURRENT.get(name, {}).values() for path in section
            )
            if paths:
                result[name] = paths
        return result


def reset_unknown_field_reports() -> None:
    """Forget every report; the next skipped field is logged again."""
    with _LOCK:
        _LOGGED.clear()
        _CURRENT.clear()


def _join(prefix: str, key: Any) -> str:
    return f"{prefix}.{key}" if prefix else str(key)


def _known_keys(model: type[BaseModel]) -> dict[str, Any]:
    """Every key ``model`` accepts, mapped to the annotation of its field."""
    known: dict[str, Any] = {}
    for name, info in model.model_fields.items():
        known[name] = info.annotation
        for alias in (info.alias, info.validation_alias):
            if isinstance(alias, str):
                known[alias] = info.annotation
    return known


def _strip_model(
    model: type[BaseModel], data: Any, prefix: str, found: list[str]
) -> Any:
    if not isinstance(data, Mapping):
        return data
    keeps_extra = model.model_config.get("extra") == "allow"
    known = _known_keys(model)
    cleaned: dict[Any, Any] = {}
    for key, value in data.items():
        path = _join(prefix, key)
        if key not in known:
            if keeps_extra:
                cleaned[key] = value
            else:
                found.append(path)
            continue
        cleaned[key] = _strip_value(known[key], value, path, found)
    return cleaned


def _strip_value(annotation: Any, value: Any, path: str, found: list[str]) -> Any:
    """Follow ``annotation`` into ``value`` wherever a model can sit inside it."""
    if annotation is None or value is None:
        return value
    origin = get_origin(annotation)
    if origin is typing.Annotated:
        return _strip_value(get_args(annotation)[0], value, path, found)
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return _strip_model(annotation, value, path, found)
    if origin in (typing.Union, types.UnionType):
        models = [
            arg
            for arg in get_args(annotation)
            if isinstance(arg, type) and issubclass(arg, BaseModel)
        ]
        # Only an unambiguous union is followed: with two candidate models
        # there is no telling which one a key is unknown to.
        if len(models) == 1:
            return _strip_value(models[0], value, path, found)
        return value
    if origin in (list, tuple, set, frozenset, Sequence) or (
        isinstance(origin, type) and issubclass(origin, Sequence) and origin is not str
    ):
        args = [arg for arg in get_args(annotation) if arg is not Ellipsis]
        if len(args) != 1 or not isinstance(value, list):
            return value
        return [
            _strip_value(args[0], item, f"{path}[{index}]", found)
            for index, item in enumerate(value)
        ]
    if origin in (dict, Mapping) or (
        isinstance(origin, type) and issubclass(origin, Mapping)
    ):
        map_args = get_args(annotation)
        if len(map_args) != 2 or not isinstance(value, Mapping):
            return value
        return {
            key: _strip_value(map_args[1], item, _join(path, key), found)
            for key, item in value.items()
        }
    return value
