"""Await deadlines fail the test while leaving its xdist worker alive."""

from pathlib import Path

import pytest

from src.tracing import implements_module

implements_module("REQ-294", "REQ-287")


pytest_plugins = ["pytester"]


@pytest.mark.parametrize("workers", [0, 2])
def test_unfinished_await_is_bounded_without_replacing_worker(
    pytester, monkeypatch, workers
):
    root = Path(__file__).resolve().parents[1]
    monkeypatch.setenv("PYTHONPATH", str(root))
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    # The guard also inventories a fake live installation in the child.
    monkeypatch.setenv("HOME", str(pytester.path / "user"))
    pytester.makeconftest((root / "conftest.py").read_text())
    pytester.makeini("[pytest]\nasyncio_mode = auto\naddopts = --dist=loadgroup\n")
    pytester.makepyfile("""
import asyncio
import os
from pathlib import Path
import pytest
import pytest_asyncio

pytestmark = [pytest.mark.timeout(2), pytest.mark.xdist_group("awaits")]

def test_sync_await():
    asyncio.run(asyncio.Event().wait())

async def test_async_await():
    await asyncio.Event().wait()

@pytest_asyncio.fixture
async def blocked_setup():
    await asyncio.Event().wait()

def test_fixture_await(blocked_setup):
    pass

@pytest_asyncio.fixture
async def blocked_teardown():
    yield
    await asyncio.Event().wait()

def test_fixture_teardown_await(blocked_teardown):
    pass

def test_worker_still_alive():
    assert os.getpid() > 0
""")
    result = pytester.runpytest_subprocess(
        "-n",
        str(workers),
        "--max-worker-restart=0",
        "-q",
        "--tb=short",
        "-p",
        "no:cacheprovider",
        timeout=40,
    )
    result.assert_outcomes(failed=2, errors=2, passed=2)
    output = result.stdout.str() + result.stderr.str()
    assert "TimeoutError" in output
    assert "INTERNALERROR" not in output
    assert "replacing crashed worker" not in output
    assert "Timeout (>" not in output
