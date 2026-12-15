"""Tests for LLM profiles + suspension policy (circuit breaker).

Covers: src/providers/health.py (LLMHealthStore), src/providers/profiles.py
(ProfileProvider, NonRetryableProviderError, is_non_retryable,
AllRoutesSuspendedError), and src/providers/__init__.py's
create_provider_for_agent/create_provider_for_role factories.

All provider calls go through FakeProvider — no network, no sleeping
(a FakeClock drives the suspension window deterministically).
"""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import pytest

from src.agents.registry import AgentRegistry, LLMRoute, SuspensionPolicy
from src.journal import reset_journal_cache
from src.journal.reader import JournalReader
from src.providers import create_provider_for_agent, create_provider_for_role
from src.providers.base import LLMProvider, LLMResponse, Message, MessageRole, ToolDef
from src.providers.health import LLMHealthStore
from src.providers.profiles import (
    AllRoutesSuspendedError,
    NonRetryableProviderError,
    ProfileProvider,
    is_non_retryable,
)
from src.tracing import verifies

DATA_AGENTS_EXAMPLE = (
    Path(__file__).resolve().parent.parent / "data" / "agents.example.yaml"
)


@pytest.fixture(autouse=True)
def _clean_journal_cache():
    reset_journal_cache()
    yield
    reset_journal_cache()


# ──────────────────────────────────────────────────────────────────
# Test doubles
# ──────────────────────────────────────────────────────────────────


class FakeClock:
    """Deterministic stand-in for time.time() — advance() instead of sleep()."""

    def __init__(self, start: float = 1_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeProvider(LLMProvider):
    """Deterministic fake LLM provider driven by a scripted results list.

    Each ``complete()`` call consumes one entry from ``results`` (the
    last entry repeats once exhausted):
      - "ok"          -> a canned successful LLMResponse
      - "fail"        -> raises RuntimeError (ordinary transient failure)
      - "bad_request" -> raises NonRetryableProviderError
      - "hang"        -> never returns before the caller's own timeout
    """

    def __init__(
        self,
        results: list[str],
        *,
        supports_tools: bool = True,
        model: str = "fake-model",
    ) -> None:
        self._results = list(results) or ["ok"]
        self._calls = 0
        self._supports_tools_flag = supports_tools
        self._model = model

    @property
    def calls(self) -> int:
        return self._calls

    async def complete(
        self,
        messages: list[Message],
        tools: list[ToolDef] | None = None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
    ) -> LLMResponse:
        idx = min(self._calls, len(self._results) - 1)
        outcome = self._results[idx]
        self._calls += 1
        if outcome == "ok":
            return LLMResponse(content=f"ok-{self._calls}")
        if outcome == "fail":
            raise RuntimeError("transient provider failure")
        if outcome == "bad_request":
            raise NonRetryableProviderError("400 Bad Request: invalid schema")
        if outcome == "hang":
            await asyncio.sleep(3600)
            return LLMResponse(content="unreachable")
        raise AssertionError(f"unknown scripted outcome: {outcome!r}")

    def supports_tools(self) -> bool:
        return self._supports_tools_flag


def _msgs() -> list[Message]:
    return [Message(role=MessageRole.USER, content="hello")]


def _decisions(provider: ProfileProvider) -> list[str]:
    return [d["decision"] for d in provider.last_decisions]


# ──────────────────────────────────────────────────────────────────
# LLMHealthStore
# ──────────────────────────────────────────────────────────────────


class TestLLMHealthStore:
    def test_fresh_route_is_not_suspended(self, tmp_path: Path) -> None:
        store = LLMHealthStore(tmp_path / "health.sqlite")
        state = store.state("p", 0, now=100.0)
        assert state == {
            "suspended": False,
            "recovery_admitted": False,
            "failures_in_window": 0,
        }

    def test_failures_below_threshold_are_counted_not_suspended(
        self, tmp_path: Path
    ) -> None:
        store = LLMHealthStore(tmp_path / "health.sqlite")
        result1 = store.record_failure(
            "p", 0, now=100.0, window_s=60, failures=3, suspend_s=30
        )
        assert result1 == "counted"
        result2 = store.record_failure(
            "p", 0, now=101.0, window_s=60, failures=3, suspend_s=30
        )
        assert result2 == "counted"
        state = store.state("p", 0, now=102.0)
        assert state["suspended"] is False
        assert state["failures_in_window"] == 2

    def test_threshold_suspends_and_stays_suspended_until_deadline(
        self, tmp_path: Path
    ) -> None:
        store = LLMHealthStore(tmp_path / "health.sqlite")
        store.record_failure("p", 0, now=100.0, window_s=60, failures=3, suspend_s=30)
        store.record_failure("p", 0, now=101.0, window_s=60, failures=3, suspend_s=30)
        result = store.record_failure(
            "p", 0, now=102.0, window_s=60, failures=3, suspend_s=30
        )
        assert result == "suspended"

        assert store.state("p", 0, now=110.0)["suspended"] is True
        # Right before the deadline: still suspended, no recovery yet.
        assert store.state("p", 0, now=131.9)["suspended"] is True

    def test_recovery_admitted_exactly_once_after_deadline(
        self, tmp_path: Path
    ) -> None:
        store = LLMHealthStore(tmp_path / "health.sqlite")
        for t in (100.0, 101.0, 102.0):
            store.record_failure("p", 0, now=t, window_s=60, failures=3, suspend_s=30)

        first = store.state("p", 0, now=133.0)
        assert first == {
            "suspended": False,
            "recovery_admitted": True,
            "failures_in_window": 3,
        }

        # A second check before the recovery resolves must not admit again.
        second = store.state("p", 0, now=133.5)
        assert second == {
            "suspended": True,
            "recovery_admitted": False,
            "failures_in_window": 3,
        }

    def test_record_success_clears_window_and_suspension(self, tmp_path: Path) -> None:
        store = LLMHealthStore(tmp_path / "health.sqlite")
        for t in (100.0, 101.0, 102.0):
            store.record_failure("p", 0, now=t, window_s=60, failures=3, suspend_s=30)
        store.state("p", 0, now=133.0)  # admits recovery
        store.record_success("p", 0, now=133.1)

        state = store.state("p", 0, now=133.2)
        assert state == {
            "suspended": False,
            "recovery_admitted": False,
            "failures_in_window": 0,
        }

    def test_failed_recovery_resuspends_immediately(self, tmp_path: Path) -> None:
        store = LLMHealthStore(tmp_path / "health.sqlite")
        for t in (100.0, 101.0, 102.0):
            store.record_failure("p", 0, now=t, window_s=60, failures=3, suspend_s=30)
        store.state("p", 0, now=133.0)  # admits recovery

        result = store.record_failure(
            "p", 0, now=133.1, window_s=60, failures=3, suspend_s=30
        )
        # One failure, not three, re-suspends during recovery.
        assert result == "suspended"

        state = store.state("p", 0, now=140.0)
        assert state["suspended"] is True

    def test_window_prunes_old_failures(self, tmp_path: Path) -> None:
        store = LLMHealthStore(tmp_path / "health.sqlite")
        store.record_failure("p", 0, now=0.0, window_s=10, failures=3, suspend_s=30)
        store.record_failure("p", 0, now=1.0, window_s=10, failures=3, suspend_s=30)
        # Far outside the 10s window relative to the first two -> they expire.
        result = store.record_failure(
            "p", 0, now=100.0, window_s=10, failures=3, suspend_s=30
        )
        assert result == "counted"
        assert store.state("p", 0, now=100.0)["failures_in_window"] == 1

    def test_persists_across_store_instances_same_path(self, tmp_path: Path) -> None:
        path = tmp_path / "health.sqlite"
        store_a = LLMHealthStore(path)
        for t in (100.0, 101.0, 102.0):
            store_a.record_failure("p", 0, now=t, window_s=60, failures=3, suspend_s=30)

        store_b = LLMHealthStore(path)
        assert store_b.state("p", 0, now=105.0)["suspended"] is True

    def test_routes_are_independent(self, tmp_path: Path) -> None:
        store = LLMHealthStore(tmp_path / "health.sqlite")
        for t in (100.0, 101.0, 102.0):
            store.record_failure("p", 0, now=t, window_s=60, failures=3, suspend_s=30)
        assert store.state("p", 0, now=103.0)["suspended"] is True
        assert store.state("p", 1, now=103.0)["suspended"] is False


# ──────────────────────────────────────────────────────────────────
# is_non_retryable
# ──────────────────────────────────────────────────────────────────


class TestIsNonRetryable:
    def test_non_retryable_provider_error_instance(self) -> None:
        assert is_non_retryable(NonRetryableProviderError("bad request")) is True

    def test_status_code_attribute(self) -> None:
        class FakeHTTPError(Exception):
            status_code = 401

        assert is_non_retryable(FakeHTTPError("nope")) is True

    def test_class_name_token(self) -> None:
        class BadRequestError(Exception):
            pass

        assert is_non_retryable(BadRequestError("malformed")) is True

    def test_message_pattern_fallback(self) -> None:
        exc = RuntimeError(
            "LiteLLM: all retry attempts exhausted for model x after 3 attempts. "
            "Last error: Error code: 400 - invalid request"
        )
        assert is_non_retryable(exc) is True

    def test_ordinary_error_is_retryable(self) -> None:
        assert is_non_retryable(RuntimeError("connection reset")) is False

    def test_never_raises_on_odd_input(self) -> None:
        class WeirdError(Exception):
            status_code = "not-an-int"

        assert is_non_retryable(WeirdError("x")) is False


# ──────────────────────────────────────────────────────────────────
# ProfileProvider
# ──────────────────────────────────────────────────────────────────


def _policy(**overrides) -> SuspensionPolicy:
    base = {
        "enabled": True,
        "failures": 3,
        "window_s": 60,
        "suspend_s": 30,
        "first_output_s": 1,
    }
    base.update(overrides)
    return SuspensionPolicy(**base)


class TestProfileProviderSuspension:
    async def test_route_suspends_after_threshold_then_falls_back(
        self, tmp_path: Path
    ) -> None:
        route1 = LLMRoute(provider="fake", model="m1")
        route2 = LLMRoute(provider="fake", model="m2")
        p1 = FakeProvider(["fail", "fail", "fail"])
        p2 = FakeProvider(["ok", "ok", "ok", "ok"])
        clock = FakeClock()
        store = LLMHealthStore(tmp_path / "health.sqlite")
        profile = ProfileProvider(
            "reasoning",
            [(route1, p1), (route2, p2)],
            _policy(),
            store,
            tmp_path,
            clock=clock,
        )

        # Calls 1-3: route1 fails each time, falls through to route2.
        for _ in range(3):
            resp = await profile.complete(_msgs())
            assert resp.content is not None and resp.content.startswith("ok")
            assert _decisions(profile)[0] == "failed"
            assert _decisions(profile)[-1] == "used"
            clock.advance(1)

        # The 3rd failure crossed the threshold -> a "suspended" decision fired too.
        assert "suspended" in _decisions(profile)
        assert p1.calls == 3

        # Call 4: route1 must now be skipped as suspended (not re-tried).
        resp = await profile.complete(_msgs())
        assert _decisions(profile) == ["skipped_suspended", "used"]
        assert p1.calls == 3  # unchanged — route1 was not invoked again

    async def test_recovery_success_resumes_route(self, tmp_path: Path) -> None:
        route1 = LLMRoute(provider="fake", model="m1")
        route2 = LLMRoute(provider="fake", model="m2")
        p1 = FakeProvider(["fail", "fail", "fail", "ok"])
        p2 = FakeProvider(["ok", "ok", "ok"])
        clock = FakeClock()
        store = LLMHealthStore(tmp_path / "health.sqlite")
        policy = _policy(suspend_s=30)
        profile = ProfileProvider(
            "reasoning",
            [(route1, p1), (route2, p2)],
            policy,
            store,
            tmp_path,
            clock=clock,
        )

        for _ in range(3):
            await profile.complete(_msgs())
            clock.advance(1)

        # Not yet past suspend_s -> still skipped.
        await profile.complete(_msgs())
        assert _decisions(profile)[0] == "skipped_suspended"

        # Advance past suspend_s -> exactly one recovery attempt is admitted,
        # and route1's 4th scripted result ("ok") resumes it.
        clock.advance(31)
        resp = await profile.complete(_msgs())
        decisions = _decisions(profile)
        assert "recovery_attempt" in decisions
        assert "resumed" in decisions
        assert decisions[-1] == "used"
        assert profile.last_decisions[0]["route_index"] == 0
        assert resp.content == "ok-4"  # route1's own response was used, not route2's
        assert profile.model == "m1"

    async def test_recovery_failure_resuspends_immediately(
        self, tmp_path: Path
    ) -> None:
        route1 = LLMRoute(provider="fake", model="m1")
        route2 = LLMRoute(provider="fake", model="m2")
        p1 = FakeProvider(["fail", "fail", "fail", "fail"])
        p2 = FakeProvider(["ok", "ok", "ok", "ok"])
        clock = FakeClock()
        store = LLMHealthStore(tmp_path / "health.sqlite")
        policy = _policy(suspend_s=30)
        profile = ProfileProvider(
            "reasoning",
            [(route1, p1), (route2, p2)],
            policy,
            store,
            tmp_path,
            clock=clock,
        )

        for _ in range(3):
            await profile.complete(_msgs())
            clock.advance(1)

        clock.advance(31)
        resp = await profile.complete(_msgs())  # recovery attempt fails
        decisions = _decisions(profile)
        assert "recovery_attempt" in decisions
        assert decisions.count("suspended") == 1
        assert "resumed" not in decisions
        assert resp.content is not None and resp.content.startswith("ok")  # route2

        # Immediately after, still suspended (no sleep needed for a 2nd recovery).
        await profile.complete(_msgs())
        assert _decisions(profile)[0] == "skipped_suspended"

    async def test_timeout_counts_as_failure_and_can_suspend(
        self, tmp_path: Path
    ) -> None:
        # SuspensionPolicy.first_output_s is typed as int (see
        # src/agents/registry.py), so the smallest usable deadline for a
        # real asyncio.wait_for race is 1 second; failures=2 keeps the
        # real wall-clock cost of this test to ~2s.
        route1 = LLMRoute(provider="fake", model="m1")
        route2 = LLMRoute(provider="fake", model="m2")
        p1 = FakeProvider(["hang", "hang"])
        p2 = FakeProvider(["ok", "ok"])
        clock = FakeClock()
        store = LLMHealthStore(tmp_path / "health.sqlite")
        policy = _policy(failures=2, first_output_s=1)
        profile = ProfileProvider(
            "reasoning",
            [(route1, p1), (route2, p2)],
            policy,
            store,
            tmp_path,
            clock=clock,
        )

        for _ in range(2):
            resp = await profile.complete(_msgs())
            assert _decisions(profile)[0] == "timeout"
            assert resp.content is not None and resp.content.startswith("ok")
            clock.advance(1)

        assert "suspended" in _decisions(profile)

        await profile.complete(_msgs())
        assert _decisions(profile)[0] == "skipped_suspended"

    async def test_bad_request_does_not_count_toward_suspension(
        self, tmp_path: Path
    ) -> None:
        route1 = LLMRoute(provider="fake", model="m1")
        route2 = LLMRoute(provider="fake", model="m2")
        p1 = FakeProvider(["bad_request"] * 10)
        p2 = FakeProvider(["ok"] * 10)
        clock = FakeClock()
        store = LLMHealthStore(tmp_path / "health.sqlite")
        policy = _policy(failures=3)
        profile = ProfileProvider(
            "reasoning",
            [(route1, p1), (route2, p2)],
            policy,
            store,
            tmp_path,
            clock=clock,
        )

        for _ in range(6):
            await profile.complete(_msgs())
            decisions = _decisions(profile)
            assert decisions[0] == "failed"
            assert "suspended" not in decisions
            assert "skipped_suspended" not in decisions
            assert profile.last_decisions[0]["failures_in_window"] == 0
            clock.advance(1)

        # Never suspended, even after far more than `failures` bad requests.
        assert store.state("reasoning", 0, now=clock.now)["suspended"] is False

    async def test_all_routes_suspended_raises(self, tmp_path: Path) -> None:
        route1 = LLMRoute(provider="fake", model="m1")
        route2 = LLMRoute(provider="fake", model="m2")
        p1 = FakeProvider(["fail"] * 10)
        p2 = FakeProvider(["fail"] * 10)
        clock = FakeClock()
        store = LLMHealthStore(tmp_path / "health.sqlite")
        policy = _policy(failures=2, suspend_s=1000)
        profile = ProfileProvider(
            "reasoning",
            [(route1, p1), (route2, p2)],
            policy,
            store,
            tmp_path,
            clock=clock,
        )

        # Two failures each -> both routes suspended (route2 is the last
        # attempted each round so it fails twice before route1 does too).
        for _ in range(2):
            with pytest.raises(RuntimeError):
                await profile.complete(_msgs())
            clock.advance(1)

        with pytest.raises(AllRoutesSuspendedError) as exc_info:
            await profile.complete(_msgs())
        assert exc_info.value.profile == "reasoning"
        # Both routes are reported skipped (health-check only, never
        # attempted "as a last resort") before the profile-level
        # all_suspended decision is journaled.
        decisions = _decisions(profile)
        assert decisions == ["skipped_suspended", "skipped_suspended", "all_suspended"]
        assert exc_info.value.decisions == profile.last_decisions
        assert exc_info.value.decisions[-1] == {
            "profile": "reasoning",
            "route_index": -1,
            "provider": "fake",
            "model": "m1",
            "decision": "all_suspended",
            "failures_in_window": 0,
            "attempt": 0,
        }

    async def test_suspension_disabled_never_suspends(self, tmp_path: Path) -> None:
        route1 = LLMRoute(provider="fake", model="m1")
        route2 = LLMRoute(provider="fake", model="m2")
        p1 = FakeProvider(["fail"] * 10)
        p2 = FakeProvider(["ok"] * 10)
        clock = FakeClock()
        policy = SuspensionPolicy(
            enabled=False, failures=3, window_s=60, suspend_s=30, first_output_s=1
        )
        # No store needed at all when suspension is disabled.
        profile = ProfileProvider(
            "cheap", [(route1, p1), (route2, p2)], policy, None, tmp_path, clock=clock
        )

        for _ in range(6):
            resp = await profile.complete(_msgs())
            decisions = _decisions(profile)
            assert decisions == ["failed", "used"]
            assert resp.content is not None and resp.content.startswith("ok")
            clock.advance(1)

        assert p1.calls == 6  # route1 is tried every single time, never skipped

    async def test_supports_tools_true_if_any_route_supports(
        self, tmp_path: Path
    ) -> None:
        route1 = LLMRoute(provider="fake", model="m1")
        route2 = LLMRoute(provider="fake", model="m2")
        p1 = FakeProvider(["ok"], supports_tools=False)
        p2 = FakeProvider(["ok"], supports_tools=True)
        store = LLMHealthStore(tmp_path / "health.sqlite")
        profile = ProfileProvider(
            "mixed", [(route1, p1), (route2, p2)], _policy(), store, tmp_path
        )

        assert profile.supports_tools() is True

        tools = [ToolDef(name="t", description="d")]
        resp = await profile.complete(_msgs(), tools=tools)
        assert p1.calls == 0  # route1 skipped silently — no tool support
        assert p2.calls == 1
        assert resp.content == "ok-1"

    async def test_no_route_supports_tools_raises(self, tmp_path: Path) -> None:
        route1 = LLMRoute(provider="fake", model="m1")
        p1 = FakeProvider(["ok"], supports_tools=False)
        profile = ProfileProvider("no-tools", [(route1, p1)], _policy(), None, tmp_path)

        with pytest.raises(RuntimeError):
            await profile.complete(_msgs(), tools=[ToolDef(name="t", description="d")])

    async def test_model_property_reflects_last_used_route(
        self, tmp_path: Path
    ) -> None:
        route1 = LLMRoute(provider="fake", model="m1")
        route2 = LLMRoute(provider="fake", model="m2")
        p1 = FakeProvider(["fail", "fail", "fail"])
        p2 = FakeProvider(["ok"])
        clock = FakeClock()
        store = LLMHealthStore(tmp_path / "health.sqlite")
        profile = ProfileProvider(
            "reasoning",
            [(route1, p1), (route2, p2)],
            _policy(),
            store,
            tmp_path,
            clock=clock,
        )

        assert profile.model == "m1"  # before any call: chain's first route
        await profile.complete(_msgs())
        assert profile.model == "m2"  # route2 actually served the response

    async def test_health_store_persists_across_profile_provider_instances(
        self, tmp_path: Path
    ) -> None:
        path = tmp_path / "health.sqlite"
        route1 = LLMRoute(provider="fake", model="m1")
        route2 = LLMRoute(provider="fake", model="m2")
        p1 = FakeProvider(["fail", "fail", "fail"])
        p2 = FakeProvider(["ok", "ok", "ok"])
        clock = FakeClock()
        store_a = LLMHealthStore(path)
        profile_a = ProfileProvider(
            "reasoning",
            [(route1, p1), (route2, p2)],
            _policy(),
            store_a,
            tmp_path,
            clock=clock,
        )
        for _ in range(3):
            await profile_a.complete(_msgs())
            clock.advance(1)
        assert "suspended" in _decisions(profile_a)

        # Brand-new ProfileProvider + brand-new LLMHealthStore, same sqlite file.
        p1_b = FakeProvider(["ok", "ok"])  # would succeed if ever tried
        p2_b = FakeProvider(["ok", "ok"])
        store_b = LLMHealthStore(path)
        profile_b = ProfileProvider(
            "reasoning",
            [(route1, p1_b), (route2, p2_b)],
            _policy(),
            store_b,
            tmp_path,
            clock=clock,
        )
        await profile_b.complete(_msgs())
        assert _decisions(profile_b)[0] == "skipped_suspended"
        assert p1_b.calls == 0

    @verifies("COM-609", "COM-2523.stamp_build_revision")
    async def test_journal_events_written_for_decisions(self, tmp_path: Path) -> None:
        route1 = LLMRoute(provider="fake", model="m1")
        route2 = LLMRoute(provider="fake", model="m2")
        p1 = FakeProvider(["fail"])
        p2 = FakeProvider(["ok"])
        store = LLMHealthStore(tmp_path / "health.sqlite")
        profile = ProfileProvider(
            "reasoning", [(route1, p1), (route2, p2)], _policy(), store, tmp_path
        )

        await profile.complete(_msgs())

        reader = JournalReader(tmp_path)
        events = list(reader.iter_events(kinds=["llm/profile-decision"]))
        assert [e.payload["decision"] for e in events] == ["failed", "used"]
        for e in events:
            assert e.payload["profile"] == "reasoning"
            assert set(e.payload) == {
                "profile",
                "route_index",
                "provider",
                "model",
                "decision",
                "failures_in_window",
                "attempt",
                "project",
                "copy",
                "writer_id",
                "build_revision",  # COM-2523: every event payload carries it
            }


# ──────────────────────────────────────────────────────────────────
# create_provider_for_agent / create_provider_for_role
# ──────────────────────────────────────────────────────────────────


def _fake_create_provider(config, settings=None, *, project_path=None):
    # project_path is what a claude-code role provider needs to resolve MCP
    # access at all (COM-162) — the factory must always pass it on.
    assert project_path is not None
    return FakeProvider(["ok"], model=config.model)


class TestCreateProviderForAgent:
    def test_agent_with_profile_returns_profile_provider_with_chain_routes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        shutil.copy(DATA_AGENTS_EXAMPLE, tmp_path / "agents.yaml")
        monkeypatch.setattr(
            "src.config.settings.create_provider", _fake_create_provider
        )

        provider = create_provider_for_agent(tmp_path, "coder-1")

        assert isinstance(provider, ProfileProvider)
        # "reasoning" profile's chain in agents.example.yaml has 2 routes.
        assert len(provider._routes) == 2
        # "reasoning" profile has suspension.enabled: true.
        assert provider._store is not None

    def test_agent_with_cheap_profile_has_no_health_store(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        shutil.copy(DATA_AGENTS_EXAMPLE, tmp_path / "agents.yaml")
        monkeypatch.setattr(
            "src.config.settings.create_provider", _fake_create_provider
        )

        # qa-1's llm_profile is "cheap", whose suspension is left at the
        # SuspensionPolicy default (enabled: false).
        provider = create_provider_for_agent(tmp_path, "qa-1")

        assert isinstance(provider, ProfileProvider)
        assert provider._store is None

    def test_agent_with_direct_llm_returns_plain_provider(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        registry = AgentRegistry.from_dict(
            {
                "version": 2,
                "agents": {
                    "solo": {
                        "name": "Solo",
                        "role": "coding",
                        "llm": {"provider": "fake", "model": "solo-model"},
                    },
                },
            }
        )
        monkeypatch.setattr(
            "src.config.settings.create_provider", _fake_create_provider
        )

        provider = create_provider_for_agent(tmp_path, "solo", registry=registry)

        assert not isinstance(provider, ProfileProvider)
        assert isinstance(provider, FakeProvider)
        assert provider._model == "solo-model"

    def test_unknown_agent_falls_back_to_get_provider_for_project(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        registry = AgentRegistry.from_dict({"version": 2, "agents": {}})
        sentinel = FakeProvider(["ok"])
        monkeypatch.setattr(
            "src.agents.tools._get_provider_for_project",
            lambda project_path="": sentinel,
        )

        provider = create_provider_for_agent(
            tmp_path, "does-not-exist", registry=registry
        )
        assert provider is sentinel

    def test_create_provider_for_role_finds_matching_agent(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        shutil.copy(DATA_AGENTS_EXAMPLE, tmp_path / "agents.yaml")
        monkeypatch.setattr(
            "src.config.settings.create_provider", _fake_create_provider
        )

        provider = create_provider_for_role(tmp_path, "coding")

        assert isinstance(provider, ProfileProvider)  # resolves to coder-1 or coder-2

    def test_create_provider_for_role_unknown_role_falls_back(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        registry = AgentRegistry.from_dict({"version": 2, "agents": {}})
        sentinel = FakeProvider(["ok"])
        monkeypatch.setattr(
            "src.agents.tools._get_provider_for_project",
            lambda project_path="": sentinel,
        )

        provider = create_provider_for_role(tmp_path, "no-such-role", registry=registry)
        assert provider is sentinel

    async def test_end_to_end_profile_provider_from_factory_journals_decisions(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        shutil.copy(DATA_AGENTS_EXAMPLE, tmp_path / "agents.yaml")
        monkeypatch.setattr(
            "src.config.settings.create_provider", _fake_create_provider
        )

        provider = create_provider_for_agent(tmp_path, "coder-1")
        request = [Message(role=MessageRole.USER, content="hi")]
        response = await provider.complete(request)
        assert response.content is not None

        reader = JournalReader(tmp_path)
        events = list(reader.iter_events(kinds=["llm/profile-decision"]))
        assert len(events) >= 1
        assert events[0].payload["profile"] == "reasoning"


@verifies("COM-2016", note="agents commands without the commercial plugin.")
class TestAgentsWithoutPlugin:
    """"""

    ARGS = (["start"], ["stop"], ["status"], ["restart"])

    @staticmethod
    def _plugin(monkeypatch, commands):
        monkeypatch.setattr(
            "src.mcp.system_tools._get_plugin_system_commands", lambda: commands
        )

    def test_agents_without_plugin_oss_profile(self, monkeypatch, tmp_path):
        from click.testing import CliRunner

        from src.cli.commands_agents import PLUGIN_MISSING_EXIT, agents_group

        monkeypatch.setenv("SPEC_EDITOR_PROFILE", "oss")
        self._plugin(monkeypatch, {})
        monkeypatch.setattr("src.hooks.get_plugins", lambda: [])
        for args in self.ARGS:
            r = CliRunner().invoke(agents_group, [*args, "-p", str(tmp_path)])
            assert "Unknown command" not in r.output
            assert "Traceback" not in r.output
            if args != ["restart"]:
                # COM-2451: under oss these cover the open-core analyst roles.
                assert r.exit_code == 0, r.output
                assert "commercial plugin" not in r.output
                continue
            assert r.exit_code == PLUGIN_MISSING_EXIT not in (0, 1, 2)
            assert len(r.output.strip().splitlines()) == 1
            assert "commercial plugin" in r.output

    def test_agents_without_plugin_project_lifecycle_oss(self, monkeypatch, tmp_path):
        from src.cli import commands_dispatcher

        monkeypatch.setenv("SPEC_EDITOR_PROFILE", "oss")
        self._plugin(monkeypatch, {})
        ops = commands_dispatcher._registered_ops(
            "k", {"path": str(tmp_path), "port": 1}
        )
        assert ops.start("loop") == 0  # skipped; no process spawned

    def test_agents_without_plugin_with_plugin(self, monkeypatch, tmp_path):
        from click.testing import CliRunner

        from src.cli import commands_agents

        self._plugin(
            monkeypatch,
            {c: (lambda a: {"status": "ok"}) for c in commands_agents._PLUGIN_COMMANDS},
        )
        r = CliRunner().invoke(
            commands_agents.agents_group, ["stop", "-p", str(tmp_path)]
        )
        assert "commercial plugin" not in r.output
        assert r.exit_code == 0


def _free_port() -> int:
    """A local port nothing listens on (bound once, then released)."""
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _stand_in_queue(project: Path):
    """The plugin's enqueue, list and cancel commands on a file queue in ``project``."""
    import uuid

    pending = project / "tasks" / "pending"

    def command(arguments):
        name = arguments["command"]
        if name == "enqueue_task":
            pending.mkdir(parents=True, exist_ok=True)
            task_id = uuid.uuid4().hex
            (pending / f"{task_id}.json").write_text("{}", encoding="utf-8")
            return {"status": "ok", "task_id": task_id}
        if name == "cancel_task":
            (pending / f"{arguments['task_id']}.json").unlink()
            return {"status": "ok"}
        assert name == "list_tasks", name
        items = [{"id": p.stem, "status": "pending"} for p in pending.glob("*.json")]
        return {"status": "ok", "items": items}

    return command


def _refused_reengineer(project: Path, monkeypatch, started, cancel_failures=0):
    """Run ``spec-editor reengineer --json`` whose start the configuration check refuses.

    The plugin's system commands queue, list and cancel the task in the
    project's file queue, and a stand-in does so in a core-only install;
    ``worker_start`` answers ``started`` without spawning, and the first ``cancel_failures`` cancels fail as a busy queue would.
    Returns the CLI result, its JSON outcome and the queued task id.
    """
    import json

    from click.testing import CliRunner

    from src.cli.commands import cli
    from src.cli.commands_agents import commercial_plugin_present
    from src.config.release_config_check import (
        ConfigRefusedError,
        refuse_unloadable_config,
    )
    from src.mcp import system_tools
    from src.tracing import drain_op_events

    project.mkdir(parents=True, exist_ok=True)
    manifest = project / "project.yaml"
    if not manifest.exists():  # a nested project needs its own identity
        manifest.write_text(f"key: {project.name}\n", encoding="utf-8")
    (project / "methodology.yaml").write_text("name: t\n", encoding="utf-8")
    (project / "local.yaml").write_text(
        f"project_path: {project}\nqueue_url: file://tasks\n", encoding="utf-8"
    )
    # An unsupported agents.yaml schema: the loop refuses its start.
    (project / "agents.yaml").write_text("version: 1\nagents: []\n", encoding="utf-8")
    real = system_tools.handle_system_command
    if not commercial_plugin_present():
        real = _stand_in_queue(project)
    left = {"cancel": cancel_failures, "refused": False}
    queued: list[str] = []

    def routed(arguments, storage=None):
        command = arguments["command"]
        if command == "worker_start":
            return dict(started)
        if command == "list_tasks":
            if not left["refused"]:
                left["refused"] = True
                try:  # the loop's own start check journals config/start-refused once
                    refuse_unloadable_config(project, process="execution_loop")
                except ConfigRefusedError:
                    pass
                drain_op_events(timeout=30.0)
        if command == "cancel_task" and left["cancel"]:
            left["cancel"] -= 1
            return {"status": "error", "message": "queue busy"}
        result = real(arguments)
        if command == "enqueue_task":
            queued.append(result["task_id"])
        return result

    import time as _time

    _real_sleep = _time.sleep
    monkeypatch.setattr(system_tools, "handle_system_command", routed)
    monkeypatch.setattr(
        "src.cli.commands_agents.time.sleep", lambda _s: _real_sleep(0.01)
    )
    out = CliRunner().invoke(
        cli,
        ["reengineer", "--json", str(project), "-p", str(project)],
        env={"SPEC_EDITOR_QUIET": "1"},
    )
    lines = [ln for ln in out.output.splitlines() if ln.startswith("{")]
    assert lines, (out.exit_code, out.output, out.exception)
    assert len(queued) == 1, out.output
    return out, json.loads(lines[-1]), queued[0]


def _queued_records(root: Path, task_id: str) -> list[Path]:
    """The queue records of ``task_id`` under ``root``, wherever its file queue lives."""
    return [
        record
        for record in root.rglob(f"{task_id}.json")
        if record.parent.name in ("pending", "in_progress")
    ]


def _suggested_commands(*texts: str | None) -> list[str]:
    """Every ``spec-editor ...`` command the texts name, as written."""
    import re

    return [
        found.strip()
        for text in texts
        for found in re.findall(r"spec-editor [^;\n]+", text or "")
    ]


@verifies(
    "COM-2783",
    note="check_suggested_commands: the refusal and status line commands run as written.",
)
@pytest.mark.usefixtures("agent_runtime", "usable_model_pool", "answering_mcp")
def test_refusal_suggested_commands_exist(tmp_path, monkeypatch):
    """

    A refused reengineer start whose own abandon failed names the cancel
    command, and its status line names the stop command for the MCP server
    still listening. Each named command is run as written through the CLI:
    none answers Unknown command or a usage error, and the cancel removes the
    task it names.
    """
    import shlex
    import socket

    from click.testing import CliRunner

    from src.cli.commands import cli

    with socket.socket() as live:
        live.bind(("127.0.0.1", 0))
        live.listen()
        started = {
            "status": "ok",
            "control_loop": "running",
            "control_port": live.getsockname()[1],
        }
        out, outcome, task_id = _refused_reengineer(
            tmp_path, monkeypatch, started, cancel_failures=1
        )
        assert out.exit_code == 1, out.output
        assert "start refused" in outcome["message"]
        assert "task kept in the queue" in outcome["message"]
        assert [r.parent.name for r in _queued_records(tmp_path, task_id)] == [
            "pending"
        ]

        commands = _suggested_commands(outcome["message"], outcome.get("notice"))
        assert any(
            c.startswith(f"spec-editor agents cancel {task_id} ") for c in commands
        )
        assert any(c.startswith("spec-editor agents stop --services") for c in commands)
        for command in commands:
            args = shlex.split(command)
            assert args[0] == "spec-editor"
            ran = CliRunner().invoke(cli, args[1:], env={"SPEC_EDITOR_QUIET": "1"})
            assert ran.exit_code == 0, (command, ran.output)
            for answer in ("Unknown command", "No such command", "No such option"):
                assert answer not in ran.output, (command, ran.output)
    assert _queued_records(tmp_path, task_id) == []


@verifies(
    "COM-2784",
    note="report_live_processes: the status line after a refusal lists only live processes.",
)
@pytest.mark.usefixtures("agent_runtime", "usable_model_pool", "answering_mcp")
def test_status_after_refusal_live_processes(tmp_path, monkeypatch):
    """

    The start reported the MCP server, the loop and the UI as running, and all
    of them have exited by the time the start is refused: the status line
    lists none of them as still running. With the MCP server still listening
    only it is listed, not the exited loop and UI beside it.
    """
    import socket

    ui_port = _free_port()
    monkeypatch.setattr("src.cli.commands_agents._ui_port", lambda _path: ui_port)
    exited = {
        "status": "ok",
        "control_loop": "running",
        "control_port": _free_port(),
        "execution_loop": "running",
        "web_interface": "running",
    }
    out, outcome, _task = _refused_reengineer(tmp_path / "exited", monkeypatch, exited)
    assert out.exit_code == 1, out.output
    assert "start refused" in outcome["message"]
    assert "notice" not in outcome and "started" not in outcome
    assert "still running" not in out.output

    with socket.socket() as live:
        live.bind(("127.0.0.1", 0))
        live.listen()
        mcp_port = live.getsockname()[1]
        out, outcome, _task = _refused_reengineer(
            tmp_path / "live", monkeypatch, {**exited, "control_port": mcp_port}
        )
    assert out.exit_code == 1, out.output
    assert outcome["started"] == {"mcp": mcp_port}
    assert outcome["notice"].startswith(f"still running: mcp (port {mcp_port});")
