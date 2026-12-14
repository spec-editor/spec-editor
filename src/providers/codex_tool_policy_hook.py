"""Translate the configured coder tool policy to Codex PreToolUse decisions.

Invoked as an absolute script by an application-owned inline hook. Its policy
file is unique to the coding run and contains no authentication credentials.
"""

from __future__ import annotations

import fcntl
import fnmatch
import json
import math
import os
import re
import shlex
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path

if __package__ in (None, ""):
    _repo_root = str(Path(__file__).resolve().parents[2])
    if _repo_root not in sys.path:
        sys.path.insert(0, _repo_root)

from src.tracing import implements

try:  # run as a bare script by the Codex hook, imported as a module elsewhere
    from src.providers.shared_env_guard import (
        journal_shared_env_refusal,
        shared_env_change,
        shared_env_message,
    )
except ImportError:
    from shared_env_guard import (  # type: ignore[no-redef]  # bare-script fallback import of the same names
        journal_shared_env_refusal,
        shared_env_change,
        shared_env_message,
    )

_SHELL_TOOLS = {"Bash", "exec_command", "shell", "shell_command", "commandExecution"}
POLICY_HOOK_FAILURE_EVENT = "code/policy-hook-failed"
POLICY_HOOK_VALIDATION_REFUSAL_PREFIX = "Coder policy could not be validated"
_JOURNALED_FAILURES: set[tuple[str, str, str]] = set()
_ROUTER_DURATIONS_FILENAME = "shell_router_durations.json"
_ROUTER_MAX_DURATION_SAMPLES = 64
_ROUTER_TIMEOUT_MULTIPLIER = 4.0
_ROUTER_TIMEOUT_MARGIN_S = 10.0
_ROUTER_COLD_START_TIMEOUT_S = 20.0
_ROUTER_MIN_TIMEOUT_S = 1.0
_ROUTER_MAX_TIMEOUT_S = 60.0
_POLICY_HOOK_OVERHEAD_S = 10.0
_SHELL_ROUTER_TIMEOUT_RETRIES = 1
_SHELL_WRAPPERS = {"bash", "sh", "zsh"}
_E2E_RUN_SCRIPT = "packages/e2e/run.sh"
_PYTEST_VALUE_FLAGS = {
    "-k",
    "-m",
    "-n",
    "--numprocesses",
    "-p",
    "-c",
    "--maxfail",
    "--tb",
    "-o",
    "--rootdir",
    "--timeout",
    "--junitxml",
    "--cov",
    "--cov-report",
    "--override-ini",
    "--basetemp",
    "--dist",
}
_REDIRECT_OPS = {">", ">>", "<", "1>", "2>", "&>", "2>>", "&>>"}
_INLINE_REDIRECT_RE = re.compile(r"^(?:\d*>>?|\d*>&\d+|&>>?|<)")
_SEGMENT_SPLIT_RE = re.compile(r"&&|\|\||;|\||\n")


def _command_string(inputs: dict) -> str:
    raw = inputs.get("command", inputs.get("cmd", ""))
    if isinstance(raw, list):
        return shlex.join(str(part) for part in raw)
    return str(raw)


def _collapse_continuations(command: str) -> str:
    out: list[str] = []
    in_single = False
    i = 0
    n = len(command)
    while i < n:
        ch = command[i]
        if ch == "'" and not in_single:
            in_single = True
            out.append(ch)
            i += 1
        elif ch == "'" and in_single:
            in_single = False
            out.append(ch)
            i += 1
        elif not in_single and ch == "\\":
            if i + 1 < n and command[i + 1] == "\n":
                out.append(" ")
                i += 2
            elif i + 2 < n and command[i + 1] == "\r" and command[i + 2] == "\n":
                out.append(" ")
                i += 3
            else:
                out.extend(command[i : i + 2])
                i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _strip_heredoc_bodies(command: str) -> str:
    n = len(command)
    kept: list[str] = []
    pending: list[str] = []
    i = 0
    while i < n:
        ch = command[i]
        if ch == "\\":
            kept.append(command[i : i + 2])
            i += 2
        elif ch == "'":
            close = command.find("'", i + 1)
            end = n if close < 0 else close + 1
            kept.append(command[i:end])
            i = end
        elif ch == '"':
            j = i + 1
            while j < n and command[j] != '"':
                j += 2 if command[j] == "\\" else 1
            end = min(j + 1, n)
            kept.append(command[i:end])
            i = end
        elif ch == "#" and (i == 0 or command[i - 1] in " \t\n;&|("):
            close = command.find("\n", i)
            i = n if close < 0 else close
        elif ch == "\n":
            kept.append("\n")
            j = i + 1
            for tag in pending:
                while j <= n:
                    end = command.find("\n", j)
                    end = n if end < 0 else end
                    line, j = command[j:end], end + 1
                    if line.strip() == tag:
                        break
            pending = []
            i = min(j, n)
        elif command.startswith("<<<", i):
            kept.append("<<<")
            i += 3
        elif command.startswith("<<", i):
            step = 3 if command.startswith("<<-", i) else 2
            kept.append(command[i : i + step])
            j = i + step
            while j < n and command[j] in " \t":
                kept.append(command[j])
                j += 1
            start = j
            while j < n and command[j] not in " \t\n;&|()<>":
                if command[j] in "'\"":
                    close = command.find(command[j], j + 1)
                    j = n if close < 0 else close + 1
                else:
                    j += 2 if command[j] == "\\" else 1
            j = min(j, n)
            tag = command[start:j].replace("\\", "").strip("'\"")
            if tag:
                pending.append(tag)
            kept.append(command[start:j])
            i = j
        else:
            kept.append(ch)
            i += 1
    return "".join(kept)


def _exec_index(words: list[str]) -> int | None:
    i = 0
    while i < len(words):
        w = words[i]
        if Path(w).name == "env":
            i += 1
            while i < len(words) and (words[i].startswith("-") or "=" in words[i]):
                i += 1
            continue
        if "=" in w and not w.startswith("-") and w.split("=", 1)[0].isidentifier():
            i += 1
            continue
        return i
    return None


def _unwrap_wrapper(words: list[str]) -> str | None:
    idx = _exec_index(words)
    if idx is None or Path(words[idx]).name not in _SHELL_WRAPPERS:
        return None
    j = idx + 1
    while j < len(words) and words[j].startswith("-"):
        if words[j] == "--":
            return None
        if words[j].endswith("c") and j + 1 < len(words):
            return words[j + 1]
        j += 1
    return None


def _shell_segments(command: str) -> list[str]:
    stripped = _collapse_continuations(_strip_heredoc_bodies(command))
    segments: list[str] = []
    try:
        lexer = shlex.shlex(stripped, posix=True, punctuation_chars=";&|()\n")
        lexer.whitespace = " \t\r"
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        tokens = []
        for raw_part in _SEGMENT_SPLIT_RE.split(stripped):
            part = raw_part.strip()
            if part:
                segments.append(part)
    if tokens:
        current: list[str] = []

        def _flush(buf: list[str]) -> None:
            if not buf:
                return
            inner = _unwrap_wrapper(buf)
            if inner is not None:
                segments.extend(_shell_segments(inner))
            else:
                segments.append(shlex.join(buf))

        for word in tokens:
            if word and all(c in ";&|()\n" for c in word):
                _flush(current)
                current = []
            else:
                current.append(word)
        _flush(current)
    if re.search(r"cd\s+['\"]?(?:[^\s'\"]*/)?packages/e2e(?:['\"]|\s|$)", command):
        segments = [
            re.sub(r"(?<![\w/])\./run\.sh", _E2E_RUN_SCRIPT, s) for s in segments
        ]
    return segments


def _segment_has_parallel_workers(words: list[str], start: int) -> bool:
    found: str | None = None
    for prefix_word in words[:start]:
        if prefix_word.startswith("PYTEST_ADDOPTS="):
            try:
                extra = shlex.split(prefix_word.split("=", 1)[1])
            except ValueError:
                extra = prefix_word.split("=", 1)[1].split()
            if _segment_has_parallel_workers(extra, 0):
                found = "auto"
    i = start
    while i < len(words):
        word = words[i]
        if word in {"-n", "--numprocesses"} and i + 1 < len(words):
            found = words[i + 1]
            i += 2
            continue
        if word.startswith("-n="):
            found = word[3:]
        elif word.startswith("--numprocesses="):
            found = word.split("=", 1)[1]
        elif (
            word.startswith("-n")
            and len(word) > 2
            and (word[2:].isdigit() or word[2:] in {"auto", "logical"})
        ):
            found = word[2:]
        i += 1
    if not found:
        return False
    if found in {"auto", "logical"}:
        return True
    try:
        return int(found) > 1
    except ValueError:
        return False


def _segment_is_long_test_run(segment: str, *, e2e_cwd: bool = False) -> bool:
    normalized = _collapse_continuations(segment)
    try:
        words = shlex.split(normalized)
    except ValueError:
        return False
    if "SCREENSHOT_BASELINES=local" in words or (
        os.environ.get("SCREENSHOT_BASELINES") == "local"
        and not any(w.startswith("SCREENSHOT_BASELINES=") for w in words)
    ):
        return False
    exec_idx = _exec_index(words)
    if exec_idx is None or Path(words[exec_idx]).name in {
        "echo",
        "printf",
        "cat",
        "rg",
        "grep",
    }:
        return False
    tail = words[exec_idx:]
    if e2e_cwd and "./run.sh" in tail:
        return True
    if any(w.endswith(_E2E_RUN_SCRIPT) for w in tail):
        return True
    for i in range(exec_idx, len(words)):
        word = words[i]
        if Path(word).name in {"pytest", "pytest.exe"} or (
            word == "-m" and words[i + 1 : i + 2] == ["pytest"]
        ):
            start = i + (2 if word == "-m" else 1)
            break
    else:
        return False
    targets: list[str] = []
    skip = False
    selected = False
    for word in words[start:]:
        if skip:
            skip = False
        elif word in _REDIRECT_OPS:
            skip = True
        elif _INLINE_REDIRECT_RE.match(word):
            continue
        elif word.startswith("-k"):
            selected = True
            skip = word == "-k"
        elif word in _PYTEST_VALUE_FLAGS:
            skip = True
        elif not word.startswith("-"):
            targets.append(word)
    target_files = {t.split("::", 1)[0] for t in targets if t}
    if _segment_has_parallel_workers(words, start) and (
        not targets
        or len(target_files) > 1
        or any(not f.endswith(".py") for f in target_files)
    ):
        return True
    if selected:
        return not targets or any(not t.split("::")[0].endswith(".py") for t in targets)
    return not targets or any("::" not in t for t in targets)


def _is_long_shell_test_command(tool: str, inputs: dict, *, cwd: str = "") -> bool:
    if tool not in _SHELL_TOOLS:
        return False
    command = _command_string(inputs)
    e2e_cwd = (
        Path(cwd).as_posix().rstrip("/").endswith("packages/e2e") if cwd else False
    )
    return any(
        _segment_is_long_test_run(seg, e2e_cwd=e2e_cwd)
        for seg in _shell_segments(command)
    )


@implements("COM-2031", "COM-2032", note="the refusal and its message are journalled")
def blocked_reason(tool: str, inputs: dict, policy: dict) -> str | None:
    aliases = {tool}
    if tool in _SHELL_TOOLS:
        aliases.add("Bash")
    if tool == "apply_patch":
        aliases.update({"Edit", "Write", "MultiEdit"})
    if tool in {"spawn_agent", "send_input", "wait_agent"}:
        aliases.update({"Agent", "Task"})
    allowed = policy["allowed_tools"]
    denied = policy["disallowed_tools"]
    if "Bash" in aliases and "Bash" not in allowed:
        return "Shell execution is not in the approved coder toolset"
    if tool == "apply_patch" and not any(
        t in allowed for t in ("Edit", "Write", "MultiEdit")
    ):
        return "File editing is not in the approved coder toolset"
    command = _command_string(inputs)
    if "Bash" in aliases:
        offending = shared_env_change(command)
        if offending:
            message = shared_env_message(offending)
            if policy.get("project"):
                journal_shared_env_refusal(policy["project"], command, message)
            return message
    for rule in denied:
        if rule.startswith("Bash(") and rule.endswith(")") and "Bash" in aliases:
            pattern = rule[5:-1]
            # Also catch wrappers, chained commands, git -C/-c forms, and
            # shell substitutions; do not rely only on the command's prefix.
            normalized = re.sub(r"\bgit\s+(?:(?:-C|-c)\s+\S+\s+)+", "git ", command)
            literal = pattern.rstrip("*").strip()
            expression = r"(?<![\w-])" + r"\s+".join(
                re.escape(t) for t in literal.split()
            )
            if fnmatch.fnmatch(command.strip(), pattern) or re.search(
                expression, normalized
            ):
                return "Command is excluded by the configured coder policy"
        elif any(fnmatch.fnmatch(alias, rule) for alias in aliases):
            return "Tool is excluded by the configured coder policy"
    return None


@implements("COM-2957", "COM-2957.journal_policy_hook_failure")
def journal_policy_hook_failure(
    project: str | Path | None,
    step: str,
    exc: BaseException,
    *,
    policy_path: str | Path | None = None,
    run_id: str | None = None,
) -> bool:
    """Journal a policy-hook validation failure once per run and cause.

    Records the failed step and exception type to the project journal,
    deduplicated per run and cause across subprocess invocations via a sidecar
    file next to ``policy_path`` (or in-process when no writable sidecar path
    is available). Never raises.
    """
    resolved_project = project or os.environ.get("SPEC_EDITOR_PROJECT")
    if not resolved_project:
        return False
    exc_type = type(exc).__name__
    cause_key = f"{step}:{exc_type}"
    resolved_run_id = (
        run_id
        or os.environ.get("SPEC_EDITOR_RUN_ID")
        or os.environ.get("SPEC_EDITOR_MCP_RUN_ID")
        or None
    )

    def _append_event() -> None:
        from src.journal.writer import JournalWriter

        JournalWriter(Path(resolved_project)).append(
            POLICY_HOOK_FAILURE_EVENT,
            {
                "step": step,
                "exception_type": exc_type,
                "error": str(exc),
            },
            run_id=resolved_run_id,
            elements=["COM-2957"],
        )

    try:
        if policy_path is not None:
            marker = Path(policy_path).with_suffix(".failures")
            if marker.parent.is_dir():
                try:
                    with marker.open("a+", encoding="utf-8") as fh:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                        try:
                            fh.seek(0)
                            seen = {line.strip() for line in fh if line.strip()}
                            if cause_key in seen:
                                return False
                            _append_event()
                            fh.seek(0, os.SEEK_END)
                            fh.write(f"{cause_key}\n")
                            fh.flush()
                            return True
                        finally:
                            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass

        run_key = str(resolved_run_id or policy_path or resolved_project)
        mem_key = (run_key, step, exc_type)
        if mem_key in _JOURNALED_FAILURES:
            return False
        _append_event()
        _JOURNALED_FAILURES.add(mem_key)
        return True
    except Exception:
        return False


def _router_durations_path(
    project: str | Path | None,
    *,
    durations_path: str | Path | None = None,
) -> Path | None:
    if durations_path is not None:
        return Path(durations_path)
    resolved = project or os.environ.get("SPEC_EDITOR_PROJECT")
    if not resolved:
        return None
    return Path(resolved) / ".spec-editor" / _ROUTER_DURATIONS_FILENAME


def _load_shell_router_durations(path: Path | None) -> list[float]:
    if path is None or not path.is_file():
        return []
    try:
        with path.open("r", encoding="utf-8") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_SH)
            try:
                raw = json.load(fh)
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except (OSError, ValueError):
        return []
    if isinstance(raw, dict):
        raw = raw.get("durations", [])
    if not isinstance(raw, list):
        return []
    return [
        float(v)
        for v in raw
        if isinstance(v, (int, float))
        and not isinstance(v, bool)
        and math.isfinite(v)
        and v > 0
    ]


def _record_shell_router_duration(
    project: str | Path | None,
    duration_s: float,
    *,
    durations_path: str | Path | None = None,
) -> None:
    if not math.isfinite(duration_s) or duration_s <= 0:
        return
    path = _router_durations_path(project, durations_path=durations_path)
    if path is None:
        return
    try:
        if durations_path is None and not path.parent.parent.is_dir():
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a+", encoding="utf-8") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                fh.seek(0)
                content = fh.read().strip()
                existing: list[float] = []
                if content:
                    try:
                        parsed = json.loads(content)
                        if isinstance(parsed, dict):
                            parsed = parsed.get("durations", [])
                        if isinstance(parsed, list):
                            existing = [
                                float(v)
                                for v in parsed
                                if isinstance(v, (int, float))
                                and not isinstance(v, bool)
                                and math.isfinite(v)
                                and v > 0
                            ]
                    except ValueError:
                        existing = []
                existing.append(round(float(duration_s), 4))
                trimmed = existing[-_ROUTER_MAX_DURATION_SAMPLES:]
                fh.seek(0)
                fh.truncate()
                json.dump({"durations": trimmed}, fh)
                fh.flush()
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except OSError:
        return


def _host_load_factor() -> float:
    if not hasattr(os, "getloadavg"):
        return 1.0
    try:
        load_1m = os.getloadavg()[0]
    except OSError:
        return 1.0
    cpus = os.cpu_count() or 1
    return max(1.0, load_1m / cpus)


def _percentile(values: Sequence[float], pct: float) -> float:
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = max(0.0, min(1.0, pct)) * (len(ordered) - 1)
    lo = int(math.floor(rank))
    hi = int(math.ceil(rank))
    if lo == hi:
        return ordered[lo]
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (rank - lo)


@implements("COM-2958", "COM-2958.derive_shell_router_timeout")
def derive_shell_router_timeout(
    *,
    project: str | Path | None = None,
    measured_durations: Sequence[float] | None = None,
    durations_path: str | Path | None = None,
    load_factor: float | None = None,
    multiplier: float = _ROUTER_TIMEOUT_MULTIPLIER,
    safety_margin_s: float = _ROUTER_TIMEOUT_MARGIN_S,
    cold_start_s: float = _ROUTER_COLD_START_TIMEOUT_S,
    min_timeout_s: float = _ROUTER_MIN_TIMEOUT_S,
    max_timeout_s: float = _ROUTER_MAX_TIMEOUT_S,
) -> float:
    """Derive the shell router subprocess time limit from measured host durations."""
    raw_samples = (
        measured_durations
        if measured_durations is not None
        else _load_shell_router_durations(
            _router_durations_path(project, durations_path=durations_path)
        )
    )
    samples = [
        float(v)
        for v in raw_samples
        if isinstance(v, (int, float))
        and not isinstance(v, bool)
        and math.isfinite(v)
        and v > 0
    ]
    effective_load = (
        max(1.0, float(load_factor)) if load_factor is not None else _host_load_factor()
    )
    if samples:
        p95 = _percentile(samples, 0.95)
        derived = p95 * multiplier * effective_load + safety_margin_s
    else:
        derived = cold_start_s * effective_load
    return round(min(max_timeout_s, max(min_timeout_s, derived)), 3)


@implements("COM-2958")
def derive_policy_hook_timeout(
    router_timeout: float,
    *,
    retries: int = _SHELL_ROUTER_TIMEOUT_RETRIES,
    overhead_s: float = _POLICY_HOOK_OVERHEAD_S,
) -> int:
    """Derive the outer PreToolUse hook timeout covering retries and hook overhead."""
    attempts = 1 + max(0, int(retries))
    return max(1, math.ceil(float(router_timeout) * attempts + float(overhead_s)))


@implements(
    "REQ-508",
    "REQ-508.enforce_coder_long_run_routing",
    "COM-2957",
    "COM-2958",
)
def enforce_coder_long_run_routing(
    event: dict,
    policy: dict,
    *,
    timeout: float | None = None,
    policy_path: str | Path | None = None,
) -> tuple[str | None, str | None]:
    """Enforce that long coder shell test commands route via ``policy['shell_router']``."""
    tool = str(event.get("tool_name") or "")
    if tool not in _SHELL_TOOLS:
        return None, None
    inputs = event.get("tool_input") or {}
    cwd = str(inputs.get("workdir") or inputs.get("cwd") or event.get("cwd") or "")
    must_route = _is_long_shell_test_command(tool, inputs, cwd=cwd)
    router = policy.get("shell_router")
    if not router:
        if must_route:
            return None, "Long test command requires a configured shell_router"
        return None, None
    project = policy.get("project") or os.environ.get("SPEC_EDITOR_PROJECT")
    run_id = (
        policy.get("run_id")
        or event.get("run_id")
        or os.environ.get("SPEC_EDITOR_RUN_ID")
        or os.environ.get("SPEC_EDITOR_MCP_RUN_ID")
    )
    raw_timeout = policy.get("shell_router_timeout")
    if raw_timeout is not None:
        effective_timeout = float(raw_timeout)
    elif timeout is not None:
        effective_timeout = float(timeout)
    else:
        effective_timeout = derive_shell_router_timeout(project=project)
    payload_json = json.dumps(event)
    completed: subprocess.CompletedProcess[str] | None = None
    for attempt in range(_SHELL_ROUTER_TIMEOUT_RETRIES + 1):
        started = time.monotonic()
        try:
            completed = subprocess.run(
                router,
                input=payload_json,
                capture_output=True,
                text=True,
                timeout=effective_timeout,
                check=True,
            )
            _record_shell_router_duration(project, time.monotonic() - started)
            break
        except subprocess.TimeoutExpired as exc:
            elapsed = time.monotonic() - started
            _record_shell_router_duration(project, max(elapsed, effective_timeout))
            if attempt < _SHELL_ROUTER_TIMEOUT_RETRIES:
                continue
            journal_policy_hook_failure(
                project, "shell_router", exc, policy_path=policy_path, run_id=run_id
            )
            return (
                None,
                f"Coder policy could not be validated during shell_router: {exc}",
            )
        except (OSError, subprocess.SubprocessError) as exc:
            journal_policy_hook_failure(
                project, "shell_router", exc, policy_path=policy_path, run_id=run_id
            )
            return (
                None,
                f"Coder policy could not be validated during shell_router: {exc}",
            )
    assert completed is not None
    stdout = (completed.stdout or "").strip()
    if not stdout:
        if must_route:
            return None, "Shell router returned empty output for long test command"
        return "{}", None
    try:
        parsed = json.loads(stdout)
    except json.JSONDecodeError as exc:
        journal_policy_hook_failure(
            project, "shell_router", exc, policy_path=policy_path, run_id=run_id
        )
        return (
            None,
            "Coder policy could not be validated during shell_router: invalid JSON output",
        )
    if not isinstance(parsed, dict):
        return None, "Shell router returned invalid JSON output"
    hook_out = parsed.get("hookSpecificOutput") or {}
    if hook_out.get("permissionDecision") == "deny":
        return stdout, None
    if must_route:
        updated = hook_out.get("updatedInput")
        key = "command" if "command" in inputs else "cmd"
        rewritten = updated.get(key) if isinstance(updated, dict) else None
        if not rewritten or rewritten == inputs.get(key):
            return None, "Shell router did not rewrite long test command"
    return stdout, None


@implements("COM-2959")
def is_policy_hook_validation_refusal(text: str | None) -> bool:
    """True when ``text`` describes a coder policy hook validation refusal."""
    return (
        bool(text)
        and POLICY_HOOK_VALIDATION_REFUSAL_PREFIX.lower() in str(text).lower()
    )


@implements("COM-2957", "COM-2959")
def main():
    step = "read_policy"
    policy_path: Path | None = None
    policy: dict | None = None
    event: dict | None = None
    routed = None
    try:
        policy_path = Path(sys.argv[1])
        policy = json.loads(policy_path.read_text())
        step = "read_event"
        event = json.load(sys.stdin)
        step = "blocked_reason"
        reason = blocked_reason(
            event["tool_name"], event.get("tool_input") or {}, policy
        )
        if not reason:
            step = "shell_router"
            routed, router_denial = enforce_coder_long_run_routing(
                event, policy, policy_path=policy_path
            )
            if router_denial:
                reason = router_denial
        step = "audit_append"
        with policy_path.with_suffix(".audit").open("a") as audit:
            audit.write(
                json.dumps(
                    {
                        "tool": event["tool_name"],
                        "denied": bool(reason),
                        "validation_refusal": is_policy_hook_validation_refusal(reason),
                    }
                )
                + "\n"
            )
    except Exception as exc:
        project = (
            policy.get("project") if isinstance(policy, dict) else None
        ) or os.environ.get("SPEC_EDITOR_PROJECT")
        run_id = (
            (policy.get("run_id") if isinstance(policy, dict) else None)
            or (event.get("run_id") if isinstance(event, dict) else None)
            or os.environ.get("SPEC_EDITOR_RUN_ID")
            or os.environ.get("SPEC_EDITOR_MCP_RUN_ID")
        )
        journal_policy_hook_failure(
            project, step, exc, policy_path=policy_path, run_id=run_id
        )
        reason = f"Coder policy could not be validated during {step}"
        if policy_path is not None and step != "audit_append":
            try:
                with policy_path.with_suffix(".audit").open("a") as audit:
                    audit.write(
                        json.dumps(
                            {
                                "tool": (
                                    event.get("tool_name", "")
                                    if isinstance(event, dict)
                                    else ""
                                ),
                                "denied": True,
                                "validation_refusal": True,
                            }
                        )
                        + "\n"
                    )
            except OSError:
                pass
    if reason:
        print(
            json.dumps(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": "deny",
                        "permissionDecisionReason": reason,
                    }
                }
            )
        )
    else:
        print(routed or "{}")


if __name__ == "__main__":
    main()
