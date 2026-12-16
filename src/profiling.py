"""Capture, persist, and retrieve runtime profiles."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType
from typing import Any

from src.tracing import implements, implements_module

implements_module("COM-1452", "COM-1453", "COM-1454", "COM-3059")


def _role_of(command: str) -> str:
    """Role label of a server process, from its command line."""
    lowered = command.lower()
    if "green" in lowered or "stand" in lowered:
        return "green-stand"
    if "loop" in lowered or "engine" in lowered:
        return "execution-loop"
    return "control-server"


@implements("COM-1452")
def list_profile_targets(project: str | Path) -> list[dict[str, Any]]:
    """Profiler targets: the project's server process list (the one
    ``worker_status`` shows, COM-531), each with a ``role`` label.


    """
    from src.mcp.server_processes import servers_for_project_path

    servers = servers_for_project_path(str(project))["servers"]
    return [{**row, "role": _role_of(row.get("command", ""))} for row in servers]


@implements("COM-1452")
def capture_profile(
    project: str | Path,
    target: str,
    mode: str = "cpu",
    duration: int = 30,
    pid: int | None = None,
) -> dict[str, Any]:
    """Capture CPU or GIL-holder samples and persist them. The current process
    is sampled in-process (no root); another process is sampled with py-spy,
    which on macOS/Linux may need ``sudo`` (``sudo spec-editor profile capture
    --pid PID``). ``target`` is a role label or a command substring.


    """
    import os

    if mode not in {"cpu", "gil"}:
        raise ValueError("mode must be cpu or gil")
    if not 1 <= duration <= 3600:
        raise ValueError("duration must be between 1 and 3600 seconds")
    rows = list_profile_targets(project)
    if pid is None:
        wanted = "execution-loop" if target == "loop" else target
        matches = [r for r in rows if wanted == r["role"] or target in r["command"]]
        if len(matches) != 1:
            raise RuntimeError(
                f"Target matched {len(matches)} processes; select a PID from: {json.dumps(rows)}"
            )
        pid = matches[0]["pid"]
    outdir = _profiles_dir(project)
    outdir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    safe_target = re.sub(r"[^A-Za-z0-9_.-]+", "-", target).strip("-") or "process"
    stem = f"{stamp}-{safe_target}-{pid}"
    is_loop = target == "loop" or any(
        r["pid"] == pid and r["role"] == "execution-loop" for r in rows
    )
    if pid == os.getpid():
        profile = sample_threads(duration)
    elif is_loop:
        profile = sample_loop_stacks(project, pid, duration)
    else:
        tool = shutil.which("py-spy")
        if tool is None:
            raise RuntimeError(
                "Install py-spy to profile another process; attaching may require sudo."
            )
        artifact = outdir / f"{stem}.speedscope.json"
        command = [
            tool,
            "record",
            "--pid",
            str(pid),
            "--duration",
            str(duration),
            "--format",
            "speedscope",
            "--output",
            str(artifact),
        ]
        if mode == "gil":
            command.append("--gil")
        try:
            subprocess.run(command, check=True)
        except subprocess.CalledProcessError as exc:
            raise RuntimeError(
                "py-spy attach failed; retry with sudo: sudo spec-editor profile capture --pid PID"
            ) from exc
        profile = json.loads(artifact.read_text())
    return persist_profile(
        project,
        profile,
        process=target,
        duration=duration,
        mode=mode,
        pid=pid,
        stem=stem,
    )


PROFILE_RECORDED_KIND = "profile/recorded"
PROFILE_MIGRATED_KIND = "profile/migrated"
#: Fields every stored ``profile/recorded`` event and artefact carry (COM-1454 AC-3).
PROFILE_FIELDS = ("process", "duration", "samples", "revision")
_EPOCH = "1970-01-01T00:00:00.000Z"


def _profiles_dir(project: str | Path) -> Path:
    return Path(project) / ".spec-editor" / "profiles"


def _host(project: str | Path) -> str:
    """The HOST-* id this process runs on, as :func:`src.tracing.emit_op_event` stamps it."""
    import os

    from src.journal.store import default_host

    return os.environ.get("SPEC_EDITOR_HOST") or default_host(project)


def _revision() -> str:
    """The revision of the running build (not the project's checkout)."""
    from src.mcp.server import _LOADED_REVISION

    return _LOADED_REVISION


def _sample_count(profile: dict[str, Any]) -> int:
    return sum(len(p.get("samples") or ()) for p in profile.get("profiles") or ())


@implements("COM-1454")
def persist_profile(
    project: str | Path,
    profile: dict[str, Any],
    *,
    process: str,
    duration: float,
    mode: str = "cpu",
    pid: int | None = None,
    host: str | None = None,
    revision: str | None = None,
    incident: dict[str, Any] | None = None,
    stem: str | None = None,
) -> dict[str, Any]:
    """Store a captured speedscope profile as a run-time artefact and journal
    ``profile/recorded`` with its metadata; the artefact carries the same
    metadata under ``metadata``. Returns the metadata.


    """
    from src.tracing import emit_op_event

    outdir = _profiles_dir(project)
    outdir.mkdir(parents=True, exist_ok=True)
    now = datetime.now(UTC)
    if stem is None:
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "-", process).strip("-") or "process"
        stem = f"{now.strftime('%Y%m%dT%H%M%SZ')}-{safe}-{pid or 'self'}"
    artifact = outdir / f"{stem}.speedscope.json"
    metadata = {
        "id": stem,
        "process": process,
        "pid": pid,
        "mode": mode,
        "duration": duration,
        "samples": _sample_count(profile),
        "revision": revision if revision is not None else _revision(),
        "host": host or _host(project),
        "created_at": now.isoformat(),
        "artifact": artifact.name,
        "incident": incident,
    }
    artifact.write_text(json.dumps({**profile, "metadata": metadata}))
    elements = [
        "COM-1454",
        *([incident["element"]] if incident and incident.get("element") else []),
    ]
    emit_op_event(
        PROFILE_RECORDED_KIND,
        "info",
        f"profile {stem} recorded",
        metadata,
        project_path=project,
        elements=elements,
        host=metadata["host"],
        element_id="COM-1454",
        operation="persist_profile",
        delivery=True,
        outcome="ok",
    )
    return metadata


@implements("COM-2703", "COM-2702", "COM-2373")
def dump_all_thread_stacks(out: Any, *, pid: int | None = None) -> int:
    """Append a pid/time header and every live Python thread's stack to ``out``.

    Uses ``sys._current_frames()`` rather than ``faulthandler.dump_traceback``
    so processes with more than 100 threads are never truncated at CPython's
    100-thread cap. Returns the number of dumped threads.
    """
    import os
    import sys
    import threading

    current_tid = threading.get_ident()
    frames = sys._current_frames()
    ordered = sorted(frames.items(), key=lambda item: item[0] != current_tid)
    count = len(ordered)
    header_pid = pid if pid is not None else os.getpid()
    chunks = [f"=== pid={header_pid} time={datetime.now().isoformat()} ===\n"]
    for idx, (tid, frame) in enumerate(ordered):
        if idx:
            chunks.append("\n")
        label = "Current thread" if tid == current_tid else "Thread"
        chunks.append(
            f"{label} 0x{tid & 0xFFFFFFFFFFFFFFFF:016x} (most recent call first):\n"
        )
        cur: FrameType | None = frame
        while cur is not None:
            code = cur.f_code
            chunks.append(
                f'  File "{code.co_filename}", line {cur.f_lineno} in {code.co_name}\n'
            )
            cur = cur.f_back
    del frames, ordered
    out.write("".join(chunks))
    out.flush()
    return count


@implements("COM-2703", "MOD-011.capture_loop_profile")
def sample_loop_stacks(
    project: str | Path, pid: int, duration: float, interval: float = 1.0
) -> dict[str, Any]:
    """Profile the loop process without py-spy: signal it with SIGUSR1 once per
    ``interval`` (its handler appends every thread's stack to
    ``stacks-<pid>.log``), read what each signal appended and fold the Python
    frames into a speedscope profile.
    """
    import os
    import signal
    import time

    log = Path(project) / ".spec-editor" / "diagnostics" / f"stacks-{pid}.log"
    frames: dict[tuple[str, str, int], int] = {}
    samples: list[list[int]] = []
    end = time.monotonic() + duration
    while True:
        offset = log.stat().st_size if log.exists() else 0
        os.kill(pid, signal.SIGUSR1)
        deadline = time.monotonic() + 5.0
        text = ""
        while time.monotonic() < deadline:
            time.sleep(0.05)
            if log.exists() and (size := log.stat().st_size) > offset:
                while time.monotonic() < deadline:
                    time.sleep(0.05)
                    new_size = log.stat().st_size
                    if new_size == size:
                        break
                    size = new_size
                with log.open("rb") as f:
                    f.seek(offset)
                    text = f.read().decode("utf-8", "replace")
                break
        stack: list[int] = []
        for line in text.splitlines() + ["Thread"]:
            m = re.match(r'\s+File "(.*)", line (\d+) in (.*)', line)
            if m:
                path, lineno, name = m.group(1), int(m.group(2)), m.group(3)
                stack.append(frames.setdefault((name, path, lineno), len(frames)))
            elif line.startswith(("Thread", "Current thread")) and stack:
                samples.append(stack[::-1])  # dump lists the newest call first
                stack = []
        if time.monotonic() + interval >= end:
            break
        time.sleep(interval)
    return {
        "$schema": "https://www.speedscope.app/file-format-schema.json",
        "shared": {
            "frames": [{"name": n, "file": f, "line": ln} for (n, f, ln) in frames]
        },
        "profiles": [
            {
                "type": "sampled",
                "name": "threads",
                "unit": "seconds",
                "startValue": 0,
                "endValue": duration,
                "samples": samples,
                "weights": [interval] * len(samples),
            }
        ],
    }


@implements("COM-1454")
def sample_threads(duration: float, interval: float = 0.01) -> dict[str, Any]:
    """Sample every other thread of this process with ``sys._current_frames`` for
    ``duration`` seconds into a speedscope profile; no root, no external tool.


    """
    import sys
    import threading
    import time

    frames: dict[tuple[str, str, int], int] = {}
    samples: list[list[int]] = []
    frame: FrameType | None
    me = threading.get_ident()
    end = time.monotonic() + duration
    while True:
        for ident, frame in sys._current_frames().items():
            if ident == me:
                continue
            stack = []
            while frame is not None:
                code = frame.f_code
                stack.append(
                    frames.setdefault(
                        (code.co_name, code.co_filename, frame.f_lineno), len(frames)
                    )
                )
                frame = frame.f_back
            samples.append(stack[::-1])
        if time.monotonic() >= end:
            break
        time.sleep(interval)
    return {
        "$schema": "https://www.speedscope.app/file-format-schema.json",
        "shared": {
            "frames": [{"name": n, "file": f, "line": ln} for (n, f, ln) in frames]
        },
        "profiles": [
            {
                "type": "sampled",
                "name": "threads",
                "unit": "seconds",
                "startValue": 0,
                "endValue": duration,
                "samples": samples,
                "weights": [interval] * len(samples),
            }
        ],
    }


@implements("COM-1453", "COM-1454")
def list_profiles(
    project: str | Path, host: str | None = None, revision: str | None = None
) -> list[dict[str, Any]]:
    """Persisted profiles, newest first, folded from ``profile/recorded`` events and
    optionally narrowed to one host and/or revision.



    """
    from src.journal.reader import JournalReader

    rows = [
        event.payload
        for event in JournalReader(project).iter_events(
            kinds=[PROFILE_RECORDED_KIND], since_ts=_EPOCH
        )
        if (host is None or event.payload.get("host") == host)
        and (revision is None or event.payload.get("revision") == revision)
    ]
    return rows[::-1]


@implements("COM-1453", note="@implements COM-1454")
def read_profile(project: str | Path, profile_id: str) -> dict[str, Any]:
    """Read a persisted profile and its speedscope artifact."""
    data = next(
        (dict(row) for row in list_profiles(project) if row.get("id") == profile_id),
        None,
    )
    if data is None:
        raise ValueError(f"Unknown profile id {profile_id!r}")
    outdir = _profiles_dir(project).resolve()
    artifact = (outdir / data["artifact"]).resolve()
    if artifact.parent != outdir:
        raise ValueError("Invalid profile artifact")
    data["profile"] = json.loads(artifact.read_text())
    frames = data["profile"].get("shared", {}).get("frames", [])
    cache: dict[str, list[str]] = {}
    for frame in frames:
        frame["element"] = _frame_element(frame, cache)
    sampled = (data["profile"].get("profiles") or [{}])[0]
    top = {stack[0] for stack in sampled.get("samples") or () if stack}
    data["sweep_rule"] = next(
        (
            frames[i]["name"]
            for i in sorted(top)
            if "sweep" in str(frames[i].get("name", "")).lower()
        ),
        None,
    )
    return data


@implements("COM-3059")
def summarize_profile(project: str | Path, profile_id: str) -> dict[str, Any]:
    """Summarize a captured speedscope profile grouped by thread and by function."""
    data = read_profile(project, profile_id)
    profile = data["profile"]
    frames: list[dict[str, Any]] = profile.get("shared", {}).get("frames") or []
    raw_profiles: list[dict[str, Any]] = profile.get("profiles") or []

    def _frame_key(idx: int) -> tuple[str, str]:
        if 0 <= idx < len(frames):
            f = frames[idx]
            return (str(f.get("name") or "<unknown>"), str(f.get("file") or ""))
        return (f"<frame:{idx}>", "")

    def _frame_element_for(idx: int) -> str | None:
        if 0 <= idx < len(frames):
            return frames[idx].get("element")
        return None

    total_samples = 0
    thread_counts: dict[str, int] = {}
    fn_inclusive: dict[tuple[str, str], int] = {}
    fn_self: dict[tuple[str, str], int] = {}
    fn_element: dict[tuple[str, str], str | None] = {}

    for idx, prof in enumerate(raw_profiles):
        thread_name = str(prof.get("name") or f"thread-{idx}")
        samples = prof.get("samples") or ()
        count = len(samples)
        thread_counts[thread_name] = thread_counts.get(thread_name, 0) + count
        total_samples += count
        for stack in samples:
            if not stack:
                continue
            seen: set[tuple[str, str]] = set()
            for frame_idx in stack:
                key = _frame_key(frame_idx)
                if key not in fn_element:
                    fn_element[key] = _frame_element_for(frame_idx)
                if key not in seen:
                    seen.add(key)
                    fn_inclusive[key] = fn_inclusive.get(key, 0) + 1
            leaf_key = _frame_key(stack[-1])
            fn_self[leaf_key] = fn_self.get(leaf_key, 0) + 1

    by_thread = [
        {
            "thread": thread,
            "samples": count,
            "share": round(count / total_samples, 6) if total_samples else 0.0,
        }
        for thread, count in sorted(
            thread_counts.items(), key=lambda item: (-item[1], item[0])
        )
    ]

    all_fn_keys = set(fn_inclusive) | set(fn_self)
    by_function = [
        {
            "function": name,
            "file": file_path,
            "element": fn_element.get((name, file_path)),
            "samples": fn_inclusive.get((name, file_path), 0),
            "share": round(fn_inclusive.get((name, file_path), 0) / total_samples, 6)
            if total_samples
            else 0.0,
            "self_samples": fn_self.get((name, file_path), 0),
            "self_share": round(fn_self.get((name, file_path), 0) / total_samples, 6)
            if total_samples
            else 0.0,
        }
        for (name, file_path) in sorted(
            all_fn_keys,
            key=lambda k: (
                -fn_self.get(k, 0),
                -fn_inclusive.get(k, 0),
                k[0],
                k[1],
            ),
        )
    ]

    return {
        "id": data["id"],
        "process": data.get("process"),
        "pid": data.get("pid"),
        "mode": data.get("mode"),
        "duration": data.get("duration"),
        "revision": data.get("revision"),
        "host": data.get("host"),
        "created_at": data.get("created_at"),
        "total_samples": total_samples,
        "by_thread": by_thread,
        "by_function": by_function,
    }


@implements("COM-1453")
def _frame_element(frame: dict[str, Any], cache: dict[str, list[str]]) -> str | None:
    """The COM-*/MOD-* id in the ``@implements`` tag of the function a frame is in."""
    path = str(frame.get("file") or "")
    if path not in cache:
        try:
            cache[path] = Path(path).read_text().splitlines()
        except OSError:
            cache[path] = []
    lines, line = cache[path], int(frame.get("line") or 0)
    for start in range(min(line, len(lines)) - 1, -1, -1):
        if re.match(
            rf"\s*(async\s+)?def\s+{re.escape(str(frame.get('name')))}\b", lines[start]
        ):
            found = re.search(
                r"@implements\s+((?:COM|MOD)-[A-Z0-9-]+)",
                "\n".join(lines[start : start + 25]),
            )
            return found.group(1) if found else None
    return None


@implements("COM-1454")
def upgrade_profile_event(
    project: str | Path, record: dict[str, Any]
) -> dict[str, Any] | None:
    """A stored ``profile/recorded`` event record given every field of
    :data:`PROFILE_FIELDS` plus ``host``, taken from its artefact's ``metadata``;
    ``None`` when it already has them or its artefact is gone.


    """
    payload = record.get("payload") or {}
    missing = [key for key in (*PROFILE_FIELDS, "host") if key not in payload]
    if record.get("kind") != PROFILE_RECORDED_KIND or not missing:
        return None
    outdir = _profiles_dir(project).resolve()
    artifact = (outdir / str(payload.get("artifact", ""))).resolve()
    if artifact.parent != outdir:
        return None
    try:
        stored = json.loads(artifact.read_text())
    except (OSError, json.JSONDecodeError):
        return None
    meta = stored.get("metadata") or {}
    filled = {
        "process": meta.get("process"),
        "duration": meta.get("duration"),
        "samples": meta.get("samples", _sample_count(stored)),
        "revision": meta.get("revision"),
        "host": meta.get("host") or _host(project),
    }
    return {**record, "payload": {**payload, **{key: filled[key] for key in missing}}}
