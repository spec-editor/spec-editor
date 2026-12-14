"""The one component every LLM call of every role is recorded through.









Each *attempt* of a call becomes exactly one JSONL line in
``logs/llm-runs/<role>/<run_id>.jsonl``, appended by
:meth:`LlmRunRecorder.record_attempt` AFTER the attempt, whatever its
outcome — success, format/validation error, refusal or provider error.
The line always carries the same fixed, provider-independent field set
(COM-228): ``ts, kind="model", role, agent, task_id, run_id, attempt,
provider, model, account, prompt{system,user}, tool_calls, outcome,
response, usage, cost, validation_errors, timeout``. A retry after a
format validation error is a new line with a higher ``attempt`` — ``run_id``
is stable across one role run, and files are only ever opened in append mode,
so attempts 1..N of a run land in one file and no earlier line is rewritten
or lost.

``provider`` (``claude-code``, ``litellm``, ``opencode``, …), ``account``
(the account the call was made as) and ``tool_calls`` — the *compressed*
sequence of the attempt's tool calls, one ``{name, purpose, result}`` entry
each, ``result`` being ``"ok"``/``"error"`` — plus ``outcome`` (how the
attempt ended) are part of that fixed set, so the same line answers which
provider and which login produced the answer and what the model called on
the way there, whatever the provider is.

A field is never omitted: a value the caller doesn't have is written as
``null`` (``[]`` for ``validation_errors``), so every consumer reads one
schema regardless of role or provider.

``timeout`` is the call's resolved timeout block (COM-168): the effective
timeout in seconds and its inputs — role class, base timeout, load average,
cores, applied coefficient — so a timed-out call is investigated against the
value that was really applied, not against a default.

An agent's MCP tool calls land in the *same* run file, through
:meth:`LlmRunRecorder.record_tool_call`: one line per call, with
``kind="tool"`` and ``tool, args, ok, error, duration_ms, cost`` (COM-156).
What a run called and what it generated are therefore read in one place, in
order. :class:`src.llm.tool_call_log.RunCallLog` is the caller that keeps
the aggregate of those lines for the run record.

The recorder is provider-agnostic on purpose: it takes plain values (or
anything duck-typed like a provider response / usage object) so that
analysis-coordinator, run_analyst, delivery-coordinator, tester, devops, coder and
any future role share one run-log format instead of each provider rolling
its own. A role whose own stream carries detail the fixed schema has no
field for (the coder's tool calls and their results, say) passes it as
``extra=``: those keys are merged into the line beside the fixed ones and
can never overwrite them.

Concurrency: appends are serialised across processes by an exclusive
``fcntl.flock`` on a sidecar lock file per run, and each record is written
with a single ``write()`` on a file opened in append mode — interleaved
writers never split or overwrite each other's lines.

Append-only, capped per record (REQ-007): a run's file is never rotated,
truncated, rewritten or deleted — every write is an ``"ab"`` append and
nothing else touches the file. Size is bounded *per record* instead:
``prompt.system``, ``prompt.user`` and ``response`` longer than
``max_field_bytes`` (UTF-8, default 256 KiB each) are cut to that limit, and
the line then carries ``truncated: true`` and ``original_length`` — a
``{"prompt.system"|"prompt.user"|"response": <bytes>}`` map of the original
size of each field that was cut. The capped record is still written whole as
one valid JSON line.

A filesystem error while writing never reaches the LLM call: the recorder
swallows the ``OSError`` and publishes a ``run/transcript-write-failed``
warning to the journal (``role``, ``run_id``, ``task_id``, ``path``,
``error``) instead.

Every successful append also publishes a ``run/transcript`` journal event
(``role``, ``run_id``, ``task_id``, ``attempt``, ``path``) — best-effort via
``src.journal.context.emit``, so a disabled/unreachable journal never blocks
a run-log write. The event carries no prompt/response text, only the
pointer to the line just written, so ``check_privacy`` does not apply to it.
Because its kind starts with ``run/``, it already falls inside the MCP
``task_log`` surface's kind filter (``_TASK_LOG_KIND_PREFIXES``) and the
generic journal-query/inspector tools, without either needing a code
change of its own — that filter and those tools already accept any
``run/*`` event. A caller that records many lines per run and publishes its
own single summary event instead passes ``emit_event=False``.

The same class reads the logs back (WID-034): :meth:`LlmRunRecorder.list_runs`
lists one summary row per run of any role (``run_id, ts, model, attempt,
validation_errors, cost``) and :meth:`LlmRunRecorder.read_run` expands one run
into its lines — which is what ``task_log`` and the Agents inspector's Log tab
read, so a role with no logs yields an empty list, never an error.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from src.journal.models import now_ts
from src.tracing import emit_op_event, implements, implements_module
from src.utils.disk_guard import bulk_write_refused

implements_module(
    "COM-033", "COM-034", "COM-156", "COM-168", "COM-228", "WID-034", "REQ-007"
)


#: Directory holding one sub-directory per role, relative to the project.
DEFAULT_BASE_DIR = Path("logs") / "llm-runs"

#: Per-field cap (UTF-8 bytes) for ``prompt.system``/``prompt.user``/``response``.
DEFAULT_MAX_FIELD_BYTES = 256 * 1024

#: Journal warning published when a run-log line could not be written.
WRITE_FAILED_KIND = "run/transcript-write-failed"

_UNSAFE_NAME = re.compile(r"[^A-Za-z0-9._:@+=-]+")

_USAGE_FIELDS = (
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
)


class LlmRunRecorder:
    """Appends LLM run logs, one JSONL line per attempt."""

    def __init__(
        self,
        base_dir: str | Path = DEFAULT_BASE_DIR,
        *,
        max_field_bytes: int = DEFAULT_MAX_FIELD_BYTES,
        fsync: bool = False,
    ) -> None:
        """
        Args:
            base_dir: root of the per-role run-log tree. Relative paths
                stay relative (resolved per call), so a process that changes
                project directory keeps writing next to its own project.
            max_field_bytes: cap (UTF-8 bytes) on each of ``prompt.system``,
                ``prompt.user`` and ``response`` of one record (REQ-007).
                ``0`` (or less) disables the cap.
            fsync: fsync after every record.
        """
        self._base_dir = Path(base_dir)
        self._max_field_bytes = int(max_field_bytes)
        self._fsync = fsync

    # ── Public API ──

    def path_for(self, role: str, run_id: str) -> Path:
        """Run log for ``role``/``run_id`` (not created by this call)."""
        role_name = _safe_component(role, "unknown-role")
        run_name = _safe_component(run_id, "unknown-run")
        return self._base_dir / role_name / f"{run_name}.jsonl"

    @implements("REQ-007")
    def record_attempt(
        self,
        *,
        role: str,
        agent: str,
        run_id: str,
        task_id: str | None,
        model: str | None,
        prompt: Any,
        response: Any,
        provider: Any = None,
        account: Any = None,
        tool_calls: Any = None,
        outcome: Any = None,
        usage: Any = None,
        cost: Any = None,
        attempt: int = 1,
        validation_errors: Any = None,
        timeout: Any = None,
        extra: Mapping[str, Any] | None = None,
        emit_event: bool = True,
        ts: str | None = None,
    ) -> Path:
        """Append one attempt's record. Returns the file written to.

        Called after *every* attempt, whatever its outcome: a refusal or a
        provider error is a line with ``response=None``, a format error a
        line whose ``validation_errors`` name what the *next* attempt is
        retrying.

        ``prompt`` may be a ``{"system": ..., "user": ...}`` mapping or any
        object carrying those attributes; ``response`` may be raw text or a
        provider response object; ``usage`` may be a mapping or a token-usage
        model. Anything the caller doesn't have is written as ``null``
        (``validation_errors`` and ``tool_calls`` as ``[]``) rather than
        left out.

        ``provider``/``account`` say which provider the attempt went to and
        which account it was made as; ``tool_calls`` is the attempt's
        compressed tool-call sequence (each entry ``{name, purpose,
        result}``, ``result`` ``"ok"``/``"error"`` or ``null``); ``outcome``
        is how the attempt ended (``"ok"``, ``"validation_error"``,
        ``"provider_error"``, …) — COM-228.

        ``timeout`` is the call's resolved
        :class:`~src.providers.role_timeout.RoleCallTimeout` (or its
        ``log_fields()`` mapping): the timeout actually applied plus what it
        was computed from — role class, base, load average, cores,
        coefficient (COM-168).

        ``extra`` adds role-specific keys beside the fixed ones (a fixed
        field is never overwritten). ``emit_event=False`` skips the
        ``run/transcript`` journal event for callers that publish one
        summary event per run instead of one per line.

        Never raises on a filesystem error (REQ-007): the line is lost, a
        ``run/transcript-write-failed`` warning is published, and the
        intended path is still returned so the LLM call carries on.


        """
        payload: dict[str, Any] = {
            "ts": ts or now_ts(),
            "kind": "model",
            "role": str(role),
            "agent": str(agent),
            "task_id": _opt_str(task_id),
            "run_id": str(run_id),
            "attempt": max(1, _as_int(attempt, 1)),
            "provider": _opt_str(provider),
            "model": _opt_str(model),
            "account": _opt_str(account),
            "prompt": _normalise_prompt(prompt),
            "tool_calls": _normalise_tool_calls(tool_calls),
            "outcome": _opt_str(outcome),
            "response": _response_text(response),
            "usage": _normalise_usage(usage),
            "cost": _opt_float(cost),
            "validation_errors": _normalise_errors(validation_errors),
            "timeout": _normalise_timeout(timeout),
        }
        original_length = self._cap_fields(payload)
        if original_length:
            payload["truncated"] = True
            payload["original_length"] = original_length
        if extra:
            payload.update({k: v for k, v in dict(extra).items() if k not in payload})
        path, written = self._write(payload, role=str(role), run_id=str(run_id))
        if emit_event and written:
            emit_op_event(
                "run/transcript",
                "info",
                "run/transcript",
                {
                    "role": payload["role"],
                    "run_id": payload["run_id"],
                    "task_id": payload["task_id"],
                    "attempt": payload["attempt"],
                    "path": relative_log_path(payload["role"], payload["run_id"]),
                },
                run_id=payload["run_id"],
                agent=payload["agent"],
                element_id="REQ-007",
                delivery=True,
                operation="run/transcript",
                outcome="ok",
            )
        return path

    @implements("COM-156", "COM-076", "COM-1047")
    def record_tool_call(
        self,
        *,
        role: str,
        run_id: str,
        tool: str,
        agent: str = "",
        task_id: str | None = None,
        args: Any = None,
        ok: bool = True,
        error: str = "",
        duration_ms: float = 0.0,
        cost: Any = None,
        ts: str | None = None,
        extra: Mapping[str, Any] | None = None,
    ) -> Path:
        """Append one MCP tool call to the *same* run log as the model calls.

        Same file, same lock, same append-only write — ``kind`` (``"tool"`` here,
        ``"model"`` in :meth:`record_attempt`) is what tells the two apart.
        The fields are the ones a tool call is judged by: which tool, its key
        arguments (already sanitised by the caller — see
        :func:`src.llm.tool_call_log.sanitize_args`), whether it came back
        ok, and how long it took.



        """
        payload = {
            "ts": ts or now_ts(),
            "kind": "tool",
            "role": str(role),
            "agent": str(agent or role),
            "run_id": str(run_id),
            "task_id": _opt_str(task_id),
            "tool": str(tool),
            "args": args if isinstance(args, dict) else _normalise_args(args),
            "ok": bool(ok),
            "error": _as_text(error),
            "duration_ms": _as_float(duration_ms),
            "cost": _opt_float(cost),
        }
        if extra:
            payload.update({k: v for k, v in extra.items() if k not in payload})
        path, written = self._write(payload, role=str(role), run_id=str(run_id))
        if not written:
            return path
        event_payload: dict[str, Any] = {
            "role": payload["role"],
            "run_id": payload["run_id"],
            "task_id": payload["task_id"],
            "tool": payload["tool"],
            "ok": payload["ok"],
            "duration_ms": payload["duration_ms"],
            "path": str(path),
        }
        if not payload["ok"] or payload["error"]:
            event_payload["error"] = str(payload["error"])[:300]
        emit_op_event(
            "tool/call",
            "info" if payload["ok"] else "warning",
            "tool/call",
            event_payload,
            run_id=payload["run_id"],
            agent=payload["agent"],
            element_id="COM-156",
            delivery=True,
            operation="tool/call",
            outcome="ok" if payload["ok"] else "error",
        )
        return path

    # ── Reading back (task_log / inspector) ──

    @implements("WID-034")
    def read_run(self, role: str, run_id: str) -> list[dict[str, Any]]:
        """Every line of ``role``/``run_id``'s run log, in write order.

        The expanded exchange of one run: each ``kind="model"`` line carries
        its ``prompt.system``/``prompt.user``, ``response``,
        ``validation_errors``, ``usage`` and ``cost``. A missing file is
        ``[]`` (an empty state, not an error); an unreadable line is skipped.


        """
        return list(_read_lines(self.path_for(role, run_id)))

    @implements("WID-034")
    def run_summary(self, role: str, run_id: str) -> dict[str, Any] | None:
        """The :meth:`list_runs` row of one run, ``None`` when it has no log."""
        return _summarize_run(self.path_for(role, run_id))

    @implements("WID-034")
    def list_runs(
        self,
        *,
        role: str | None = None,
        agent: str | None = None,
        task_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """One summary per run log, newest first, for any role.

        Every role writes the same schema to ``<base>/<role>/<run_id>.jsonl``,
        so one reader lists analysis-coordinator, run_analyst, delivery-coordinator,
        tester, devops and coder runs alike. Each summary is ``role, agent,
        task_id, run_id, ts`` (last attempt), ``model``, ``attempt`` (last),
        ``attempts`` (model lines), ``validation_errors`` (whether any attempt
        had one), ``cost`` (sum, ``null`` when no attempt reported one) and
        ``path``. ``role``/``agent``/``task_id`` filter; no logs is ``[]``.


        """
        if role is not None:
            role_dirs = [self._base_dir / _safe_component(role, "unknown-role")]
        else:
            try:
                role_dirs = sorted(p for p in self._base_dir.iterdir() if p.is_dir())
            except OSError:
                return []
        runs: list[dict[str, Any]] = []
        for role_dir in role_dirs:
            try:
                files = sorted(role_dir.glob("*.jsonl"))
            except OSError:
                continue
            for path in files:
                summary = _summarize_run(path)
                if summary is None:
                    continue
                if agent is not None and summary["agent"] != agent:
                    continue
                if task_id is not None and summary["task_id"] != task_id:
                    continue
                runs.append(summary)
        runs.sort(key=lambda run: run["ts"] or "", reverse=True)
        return runs

    # ── Internals ──

    @implements("REQ-007")
    def _cap_fields(self, payload: dict[str, Any]) -> dict[str, int]:
        """Cut over-long prompt/response fields in place (REQ-007).

        Returns ``{field_path: original_bytes}`` for every field that was cut
        — empty when the record fits as is.


        """
        if self._max_field_bytes <= 0:
            return {}
        cut: dict[str, int] = {}
        prompt = payload["prompt"]
        for key in ("system", "user"):
            capped, size = _cap_prompt(prompt.get(key), self._max_field_bytes)
            if size is not None:
                prompt[key] = capped
                cut[f"prompt.{key}"] = size
        capped, size = _cap_text(payload["response"], self._max_field_bytes)
        if size is not None:
            payload["response"] = capped
            cut["response"] = size
        return cut

    @implements("REQ-007")
    def _write(
        self, payload: dict[str, Any], *, role: str, run_id: str
    ) -> tuple[Path, bool]:
        """Append one record to ``role``/``run_id``'s file — append only.

        Returns the path and whether the line was written. A filesystem
        error is not raised: it becomes a ``run/transcript-write-failed``
        journal warning (REQ-007).


        """
        line = json.dumps(
            payload, ensure_ascii=False, separators=(",", ":"), default=str
        )
        data = (line + "\n").encode("utf-8")

        path = self.path_for(role, run_id)
        if bulk_write_refused("run_transcript", path):  # COM-1009
            return path, False
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with self._locked(path), open(path, "ab") as handle:
                handle.write(data)
                handle.flush()
                if self._fsync:
                    os.fsync(handle.fileno())
        except OSError as exc:
            emit_op_event(
                WRITE_FAILED_KIND,
                "info",
                WRITE_FAILED_KIND,
                {
                    "level": "warning",
                    "role": payload.get("role"),
                    "run_id": payload.get("run_id"),
                    "task_id": payload.get("task_id"),
                    "kind": payload.get("kind"),
                    "path": str(path),
                    "error": f"{type(exc).__name__}: {exc}",
                },
                run_id=payload.get("run_id"),
                agent=payload.get("agent"),
                element_id="REQ-007",
                delivery=True,
                operation=WRITE_FAILED_KIND,
                outcome="ok",
            )
            return path, False
        return path, True

    @contextmanager
    def _locked(self, path: Path) -> Iterator[None]:
        lock_path = path.with_name(f".{path.name}.lock")
        with open(lock_path, "a+") as lock_file:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


# ── Reading back ──


def _read_lines(path: Path) -> Iterator[dict[str, Any]]:
    """The JSON objects of one run log; malformed lines are skipped."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            yield record


@implements("WID-034", "COM-2267")
def _summarize_run(path: Path) -> dict[str, Any] | None:
    """The list-row of one run log, ``None`` when it holds no model line.

    ``role``/``agent``/``task_id``/``model``/``account``/``ts``/``attempt``
    come from the last attempt, so the row names the same model and pool
    account as the transcript line; ``attempts`` counts them.



    """
    models = [r for r in _read_lines(path) if r.get("kind", "model") == "model"]
    if not models:
        return None
    last = models[-1]
    costs = [c for c in (_opt_float(r.get("cost")) for r in models) if c is not None]
    return {
        "role": last.get("role"),
        "agent": last.get("agent"),
        "task_id": last.get("task_id"),
        "run_id": last.get("run_id") or path.stem,
        "ts": last.get("ts") or None,
        "model": last.get("model"),
        "account": last.get("account"),
        "attempt": _as_int(last.get("attempt"), 1),
        "attempts": len(models),
        "validation_errors": any(r.get("validation_errors") for r in models),
        "cost": sum(costs) if costs else None,
        "path": str(path),
    }


# ── Value normalisation ──


def _safe_component(value: Any, fallback: str) -> str:
    """A single path component: no separators, no dotfiles, bounded length."""
    text = _UNSAFE_NAME.sub("_", str(value or "").strip()).lstrip(".")
    return text[:120] or fallback


def _cap_text(value: Any, limit: int) -> tuple[Any, int | None]:
    """``value`` cut to ``limit`` UTF-8 bytes, plus its original byte size.

    The size is ``None`` when nothing was cut (non-string or short enough).
    The cut never splits a multi-byte character.
    """
    if not isinstance(value, str):
        return value, None
    encoded = value.encode("utf-8")
    if len(encoded) <= limit:
        return value, None
    return encoded[:limit].decode("utf-8", errors="ignore"), len(encoded)


BATCH_MARKER = "\n# Delivery batch ("


@implements("COM-033")
def _cap_prompt(value: Any, limit: int) -> tuple[Any, int | None]:
    """Like :func:`_cap_text`, but a cut keeps the batch section in full.

    The planner prompt ends with the ``# Delivery batch`` section (work
    items); only the stable head before it is cut, so the batch is never lost.


    """
    if not isinstance(value, str):
        return value, None
    idx = value.find(BATCH_MARKER)
    total = len(value.encode("utf-8"))
    if idx < 0 or total <= limit:
        return _cap_text(value, limit)
    tail = value[idx:]
    head, _ = _cap_text(value[:idx], max(0, limit - len(tail.encode("utf-8"))))
    return head + tail, total


def _field(source: Any, name: str) -> Any:
    if isinstance(source, Mapping):
        return source.get(name)
    return getattr(source, name, None)


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list | dict):
        return json.dumps(value, ensure_ascii=False, default=str)
    return str(value)


def _opt_str(value: Any) -> str | None:
    """``None`` stays ``null`` — an absent value is never an empty string."""
    return None if value is None else str(value)


def _as_float(value: Any) -> float:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0


def _opt_float(value: Any) -> float | None:
    """``null`` for an unknown number — never ``0.0``, which reads as free."""
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_int(value: Any, fallback: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


def _normalise_prompt(prompt: Any) -> dict[str, Any]:
    """Always a ``{"system", "user"}`` object; extra mapping keys survive."""
    result: dict[str, Any] = dict(prompt) if isinstance(prompt, dict) else {}
    result["system"] = _opt_str(_field(prompt, "system"))
    result["user"] = _opt_str(_field(prompt, "user"))
    return result


def _response_text(response: Any) -> str | None:
    """The model's final text, unwrapping a provider response when given one.

    ``None`` (a refusal, a provider error, a line that carries no model text
    of its own) stays ``null`` rather than becoming an empty answer.
    """
    if response is None:
        return None
    if isinstance(response, str):
        return response
    content = _field(response, "content")
    if content is not None:
        return _as_text(content)
    return _as_text(response)


def _normalise_usage(usage: Any) -> dict[str, Any] | None:
    if usage is None:
        return None
    if isinstance(usage, dict):
        return dict(usage)
    dump = getattr(usage, "model_dump", None)
    if callable(dump):
        try:
            return dict(dump(mode="json"))
        except Exception:
            pass
    return {
        name: getattr(usage, name) for name in _USAGE_FIELDS if hasattr(usage, name)
    }


def _normalise_args(args: Any) -> dict[str, Any]:
    """Tool-call arguments as an object; a non-mapping goes under ``value``."""
    if args is None:
        return {}
    return {"value": _as_text(args)}


#: A tool call's ``purpose`` is a summary, not a copy of its arguments.
MAX_PURPOSE_CHARS = 200


def _normalise_tool_calls(tool_calls: Any) -> list[dict[str, Any]]:
    """The attempt's tool calls, compressed to ``{name, purpose, result}``.

    ``[]`` when the attempt made none (or the provider cannot tell us):
    the field exists on every line, for every provider (COM-228). Each
    entry keeps only what a call is read by — which tool, what for, and
    whether it came back ``ok`` or ``error`` — never the tool's output.
    """
    if tool_calls is None:
        return []
    if isinstance(tool_calls, Mapping):
        items: list[Any] = [tool_calls]
    else:
        try:
            items = list(tool_calls)
        except TypeError:
            items = [tool_calls]
    return [_normalise_tool_call(item) for item in items]


def _normalise_tool_call(item: Any) -> dict[str, Any]:
    name = _field(item, "name") or _field(item, "tool")
    purpose = _field(item, "purpose")
    if purpose is None:
        purpose = _field(item, "args") or _field(item, "input")
    return {
        "name": _opt_str(name),
        "purpose": _short_text(purpose),
        "result": _tool_result(item),
    }


def _tool_result(item: Any) -> str | None:
    """``"ok"``/``"error"`` — ``null`` only when the outcome is unknown."""
    result = _field(item, "result")
    if isinstance(result, str) and result:
        return "error" if result.lower().startswith("err") else "ok"
    ok = _field(item, "ok")
    if ok is None:
        ok = _field(item, "is_error")
        return None if ok is None else ("error" if ok else "ok")
    return "ok" if ok else "error"


def _short_text(value: Any) -> str | None:
    """A bounded one-field summary; ``null`` when there is nothing to say."""
    if value is None:
        return None
    text = value if isinstance(value, str) else _as_text(value)
    if not text:
        return None
    if len(text) <= MAX_PURPOSE_CHARS:
        return text
    return text[:MAX_PURPOSE_CHARS] + "…"


def _normalise_timeout(timeout: Any) -> dict[str, Any]:
    """The call's timeout block: ``{}`` when none was resolved (COM-168).

    Accepts the resolution object itself (anything with ``log_fields()``) or
    an already-built mapping, so a caller never has to unpack it by hand.
    """
    if timeout is None:
        return {}
    fields = getattr(timeout, "log_fields", None)
    if callable(fields):
        return dict(fields())
    return dict(timeout) if isinstance(timeout, dict) else {}


def _normalise_errors(errors: Any) -> list[Any]:
    """``None`` → ``[]``; a bare error → a one-element list."""
    if errors is None:
        return []
    if isinstance(errors, str | dict):
        return [errors]
    try:
        return list(errors)
    except TypeError:
        return [_as_text(errors)]


# ── Module-level default recorder ──

_default = LlmRunRecorder()


@implements("COM-034")
def relative_log_path(role: str, run_id: str) -> str:
    """Project-relative ``logs/llm-runs/<role>/<run_id>.jsonl`` for the journal."""
    name = _safe_component(run_id, "unknown-run")
    return (
        DEFAULT_BASE_DIR / _safe_component(role, "unknown-role") / f"{name}.jsonl"
    ).as_posix()


def record_attempt(**fields: Any) -> Path:
    """Record through the default recorder (``logs/llm-runs`` under the cwd)."""
    return _default.record_attempt(**fields)


def record_tool_call(**fields: Any) -> Path:
    """Record a tool call through the default recorder."""
    return _default.record_tool_call(**fields)


def run_log_path(role: str, run_id: str) -> Path:
    """Default recorder's run-log path for ``role``/``run_id``."""
    return _default.path_for(role, run_id)
