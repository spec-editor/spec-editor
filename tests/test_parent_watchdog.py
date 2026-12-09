"""Tests for the parent watchdog (COM-528)."""

import os
import signal
import time

import pytest

from src.mcp import server as mcp_server_module


@pytest.fixture(autouse=True)
def _restore_sigterm():
    previous = signal.getsignal(signal.SIGTERM)
    yield
    signal.signal(signal.SIGTERM, previous)


def test_parent_watchdog_disarmed_without_e2e_env(monkeypatch):
    monkeypatch.delenv("E2E_PROJECT_DIR", raising=False)
    monkeypatch.delenv("E2E_MCP_PORT", raising=False)
    for key in list(os.environ):
        if key.startswith("E2E_"):
            monkeypatch.delenv(key, raising=False)

    started = []
    monkeypatch.setattr(
        mcp_server_module.threading,
        "Thread",
        lambda *a, **k: started.append((a, k)) or _FakeThread(),
    )

    mcp_server_module._start_parent_watchdog()

    assert started == []


def test_parent_watchdog_exits_with_ordinary_code_when_parent_gone(monkeypatch):
    monkeypatch.setenv("E2E_PROJECT_DIR", "/tmp/whatever")
    monkeypatch.setenv("E2E_MCP_PORT", "1")
    monkeypatch.setattr(mcp_server_module, "_PARENT_WATCHDOG_INTERVAL_SECONDS", 0.01)
    monkeypatch.setattr(mcp_server_module.os, "getppid", lambda: 1)

    raised = []
    monkeypatch.setattr(mcp_server_module.signal, "raise_signal", raised.append)

    mcp_server_module._start_parent_watchdog()

    deadline = time.time() + 2
    while not raised and time.time() < deadline:
        time.sleep(0.01)

    assert raised == [signal.SIGTERM]

    with pytest.raises(SystemExit) as exc_info:
        signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
    assert exc_info.value.code == mcp_server_module.EXIT_OK


class _FakeThread:
    def start(self):
        pass
