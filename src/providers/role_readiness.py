"""Role readiness probe: a role gets no tasks until it passes (COM-2568).

The probe checks, in order, that the login is valid, that one model call
answers within the role's time budget, that a read-only tool round trip
works (tool-using roles) and, for the judge, that a fixed criterion gets
the right verdict on a passing and on a failing test. The calls are
injected, so the probe rides on the existing routing (ladder and priors)
and has no selection mechanism of its own. A failure on connectivity is
reported as such and the probe is repeated until it passes.

The newest result of every role is kept in ``.spec-editor/role_readiness.json``;
pipeline status and ``spec-editor agents start`` read it from there.

"""

from __future__ import annotations

import asyncio
import json
import ssl
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from src.journal.models import now_ts
from src.tracing import implements, implements_module

implements_module("COM-2568")


#: The judge probe: one criterion fixed here, one evidence that satisfies it
#: and one that does not. Both verdicts must come out right.
JUDGE_CRITERION = "The text states that the total is 42."
JUDGE_PASSING_TEST = "The invoice total is 42."
JUDGE_FAILING_TEST = "The invoice total is 17."

_CONNECTIVITY_ERRORS = (
    TimeoutError,
    asyncio.TimeoutError,
    ConnectionError,
    ssl.SSLError,
)

_STORE = Path(".spec-editor") / "role_readiness.json"


@dataclass(frozen=True)
class ReadinessResult:
    """Outcome of one role's probe; ``check`` and ``fix`` are empty when ready."""

    role: str
    provider: str
    ready: bool
    check: str = ""
    fix: str = ""
    connectivity: bool = False
    at: str = ""

    def line(self) -> str:
        """One line naming the role, the failed check and what to fix."""
        if self.ready:
            return f"{self.role}: ready"
        return f"{self.role}: {self.check} failed; {self.fix}"


def _failed(
    role: str, provider: str, check: str, fix: str, *, connectivity: bool = False
) -> ReadinessResult:
    return ReadinessResult(role, provider, False, check, fix, connectivity, now_ts())


@implements("COM-2568")
async def probe_role_readiness(
    role: str,
    provider: str,
    *,
    login_valid: Callable[[], bool],
    call_model: Callable[[str], Awaitable[str]],
    budget_seconds: float,
    call_tool: Callable[[], Awaitable[bool]] | None = None,
    judge: Callable[[str, str], Awaitable[bool]] | None = None,
) -> ReadinessResult:
    """Probe one role once; the first failed check ends the probe."""
    if not login_valid():
        return _failed(role, provider, "login", f"sign in to {provider}")
    no_connection = f"no connection to {provider}; check the network"
    try:
        answer = await asyncio.wait_for(
            call_model("Reply with the word ok."), budget_seconds
        )
    except _CONNECTIVITY_ERRORS:
        return _failed(role, provider, "connectivity", no_connection, connectivity=True)
    except Exception as exc:
        return _failed(
            role, provider, "model call", f"{provider} rejected the call: {exc}"
        )
    if not str(answer).strip():
        return _failed(
            role, provider, "model call", f"{provider} returned an empty answer"
        )
    if call_tool is not None:
        try:
            tool_ok = await asyncio.wait_for(call_tool(), budget_seconds)
        except _CONNECTIVITY_ERRORS:
            return _failed(
                role, provider, "connectivity", no_connection, connectivity=True
            )
        except Exception:
            tool_ok = False
        if not tool_ok:
            return _failed(
                role,
                provider,
                "tool round trip",
                f"check that {provider} can call read-only tools",
            )
    if judge is not None:
        try:
            passing = await asyncio.wait_for(
                judge(JUDGE_CRITERION, JUDGE_PASSING_TEST), budget_seconds
            )
            failing = await asyncio.wait_for(
                judge(JUDGE_CRITERION, JUDGE_FAILING_TEST), budget_seconds
            )
        except _CONNECTIVITY_ERRORS:
            return _failed(
                role, provider, "connectivity", no_connection, connectivity=True
            )
        except Exception as exc:
            return _failed(
                role, provider, "judge verdict", f"the judge call failed: {exc}"
            )
        if passing is not True or failing is not False:
            return _failed(
                role,
                provider,
                "judge verdict",
                "the judge model gave a wrong verdict on the fixed criterion; pick another model for the judge",
            )
    return ReadinessResult(role, provider, True, at=now_ts())


async def probe_until_connected(
    probe: Callable[[], Awaitable[ReadinessResult]],
    *,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    delay_seconds: float = 30.0,
    max_attempts: int | None = None,
) -> ReadinessResult:
    """Repeat a probe while it fails on connectivity; other failures end it."""
    attempt = 0
    while True:
        attempt += 1
        result = await probe()
        if not result.connectivity or (
            max_attempts is not None and attempt >= max_attempts
        ):
            return result
        await sleep(delay_seconds)


def write_readiness(project: Path, results: list[ReadinessResult]) -> None:
    """Keep the newest result of each role."""
    path = Path(project) / _STORE
    current = read_readiness(project)
    current.update({r.role: asdict(r) for r in results})
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(current, indent=2, sort_keys=True), encoding="utf-8")


def read_readiness(project: Path) -> dict[str, dict[str, Any]]:
    """Stored results by role; empty when nothing was probed yet."""
    try:
        raw = json.loads((Path(project) / _STORE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def roles_not_ready(project: Path) -> dict[str, str]:
    """Role -> the line naming its failed check and the fix, for roles whose probe failed."""
    return {
        role: ReadinessResult(**rec).line()
        for role, rec in read_readiness(project).items()
        if isinstance(rec, dict) and rec.get("ready") is False
    }
