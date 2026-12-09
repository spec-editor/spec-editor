"""Source-owned durable refusal outbox; enqueue needs no native wheel or writer.

Secondary processes only append. The authorized owner compacts acknowledged
records. Stable request IDs make replay after an uncertain ACK idempotent.
"""

import fcntl
import json
import os
import uuid
from contextlib import contextmanager
from pathlib import Path


def path(project):
    return Path(project) / "runtime/tracestorage/refusals.jsonl"


def _sync_directory(directory):
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def _locked(project):
    target = path(project)
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(
        target.with_suffix(".lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600
    )
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield target
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def enqueue(project, request):
    """Return only after the complete record and its directory are durable."""
    if (
        not request.get("request_id")
        or request.get("event", {}).get("kind") != "tracestorage/legacy-db-read"
    ):
        raise ValueError(
            "Refusal outbox only accepts identified legacy-read diagnostics"
        )
    raw = (
        json.dumps(
            dict(version=1, request=request),
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        )
        + "\n"
    ).encode()
    with _locked(project) as target:
        fd = os.open(
            target, os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600
        )
        with os.fdopen(fd, "a+b") as output:
            output.seek(0, os.SEEK_END)
            if output.tell():
                output.seek(-1, os.SEEK_END)
                if output.read(1) != b"\n":
                    output.write(b"\n")
            output.write(raw)
            output.flush()
            os.fsync(output.fileno())
        _sync_directory(target.parent)


def _rows(target):
    try:
        fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return []
    with os.fdopen(fd, "rb") as source:
        return source.readlines()


def _compact(target, rows):
    temporary = target.with_name("refusals." + uuid.uuid4().hex + ".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as output:
        output.writelines(rows)
        output.flush()
        os.fsync(output.fileno())
    os.replace(temporary, target)
    _sync_directory(target.parent)


def drain(project, publish, *, limit=64):
    """Owner-only caller: remove records only after their committed ACK.

    A torn/unparseable line is retained for inspection and never hides valid
    later records. A publication error leaves the uncertain record for replay.
    """
    if not path(project).exists():
        return 0
    with _locked(project) as target:
        rows = _rows(target)
        kept = []
        acknowledged = 0
        for index, raw in enumerate(rows):
            try:
                value = json.loads(raw)
                request = value["request"]
                if (
                    value["version"] != 1
                    or not request["request_id"]
                    or request["event"]["kind"] != "tracestorage/legacy-db-read"
                ):
                    raise ValueError("Invalid refusal record")
            except (ValueError, KeyError, TypeError):
                kept.append(raw)
                continue
            if acknowledged >= limit:
                kept.extend(rows[index:])
                break
            try:
                publish(request)
            except BaseException:
                kept.extend(rows[index:])
                if acknowledged:
                    _compact(target, kept)
                raise
            acknowledged += 1
        if acknowledged:
            _compact(target, kept)
        return acknowledged
