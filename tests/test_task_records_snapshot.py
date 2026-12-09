import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from src.journal import projections
from src.journal.projections.task_records import task_records_snapshot
from src.tracing import verifies


@pytest.mark.parametrize("warm", [False, True])
@verifies("REQ-099")
@verifies("COM-378")
def test_concurrent_snapshot_rebuild_is_shared(tmp_path: Path, monkeypatch, warm):
    state = {"seq": 1}
    monkeypatch.setattr(projections, "load_projection", lambda *args: state)
    if warm:
        task_records_snapshot(tmp_path, "records", lambda state: object())
        state = {"seq": 2}

    builds = []
    barrier = threading.Barrier(8)

    def build(state):
        value = object()
        builds.append(value)
        time.sleep(0.05)
        return value

    def read():
        barrier.wait(timeout=5)
        return task_records_snapshot(tmp_path, "records", build)

    with ThreadPoolExecutor(max_workers=8) as pool:
        values = list(pool.map(lambda _: read(), range(8)))

    assert len(builds) == 1
    assert all(value is builds[0] for value in values)


@verifies("REQ-099")
@pytest.mark.parametrize("other_project", [False, True])
def test_snapshot_keys_build_independently(tmp_path: Path, monkeypatch, other_project):
    monkeypatch.setattr(projections, "load_projection", lambda *args: {"seq": 1})
    other_path = tmp_path / "other" if other_project else tmp_path
    other_name = "records" if other_project else "economy"
    value = object()

    with ThreadPoolExecutor(max_workers=1) as pool:

        def build(state):
            return pool.submit(
                task_records_snapshot, other_path, other_name, lambda state: value
            ).result(timeout=5)

        assert task_records_snapshot(tmp_path, "records", build) is value


@verifies("REQ-099")
def test_snapshot_build_failure_can_retry(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(projections, "load_projection", lambda *args: {"seq": 1})

    def fail(state):
        raise ValueError("build failed")

    with pytest.raises(ValueError, match="build failed"):
        task_records_snapshot(tmp_path, "records", fail)

    value = object()
    with ThreadPoolExecutor(max_workers=1) as pool:
        assert (
            pool.submit(
                task_records_snapshot, tmp_path, "records", lambda state: value
            ).result(timeout=5)
            is value
        )


@verifies("REQ-099")
def test_stale_while_revalidate_returns_cached_and_refreshes_in_background(
    tmp_path: Path, monkeypatch
):
    state = {"seq": 1}
    monkeypatch.setattr(projections, "load_projection", lambda *args: state)

    first = object()
    assert (
        task_records_snapshot(
            tmp_path, "economy", lambda s: first, stale_while_revalidate=True
        )
        is first
    )

    state = {"seq": 2}
    started = threading.Event()
    release = threading.Event()
    rebuilt = object()
    builds: list[int] = []

    def slow_build(s):
        builds.append(s["seq"])
        started.set()
        assert release.wait(timeout=5)
        return rebuilt

    t0 = time.monotonic()
    got = task_records_snapshot(
        tmp_path, "economy", slow_build, stale_while_revalidate=True
    )
    elapsed = time.monotonic() - t0
    assert got is first
    assert elapsed < 0.5
    assert started.wait(timeout=5)

    # Concurrent callers while refresh is in flight also return stale immediately
    # and never spawn a second refresh.
    assert (
        task_records_snapshot(
            tmp_path, "economy", slow_build, stale_while_revalidate=True
        )
        is first
    )
    assert builds == [2]

    release.set()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if (
            task_records_snapshot(
                tmp_path, "economy", slow_build, stale_while_revalidate=True
            )
            is rebuilt
        ):
            break
        time.sleep(0.01)
    assert (
        task_records_snapshot(
            tmp_path, "economy", slow_build, stale_while_revalidate=True
        )
        is rebuilt
    )
    assert builds == [2]


@verifies("REQ-099")
def test_slow_snapshot_refreshes_in_background_after_min_age(
    tmp_path: Path, monkeypatch
):
    from src.journal.projections import task_records as tr

    state = {"seq": 1}
    monkeypatch.setattr(projections, "load_projection", lambda *args: state)
    monkeypatch.setattr(tr, "SLOW_BUILD_S", 0.0)
    monkeypatch.setattr(tr, "SNAPSHOT_MIN_AGE_S", 0.05)

    first = object()
    assert task_records_snapshot(tmp_path, "slow", lambda s: first) is first

    state = {"seq": 2}
    # Within SNAPSHOT_MIN_AGE_S: reused without triggering a rebuild.
    builds: list[int] = []
    assert (
        task_records_snapshot(tmp_path, "slow", lambda s: builds.append(s["seq"]))
        is first
    )
    assert builds == []

    # Past SNAPSHOT_MIN_AGE_S: returns stale immediately and refreshes in background.
    time.sleep(0.06)
    started = threading.Event()
    release = threading.Event()
    rebuilt = object()

    def slow_build(s):
        builds.append(s["seq"])
        started.set()
        assert release.wait(timeout=5)
        return rebuilt

    assert task_records_snapshot(tmp_path, "slow", slow_build) is first
    assert started.wait(timeout=5)
    release.set()

    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if task_records_snapshot(tmp_path, "slow", slow_build) is rebuilt:
            break
        time.sleep(0.01)
    assert task_records_snapshot(tmp_path, "slow", slow_build) is rebuilt
    assert builds == [2]


@verifies("REQ-409", "REQ-409.hold_screen_load_budget")
def test_stale_while_revalidate_does_not_block_on_load_projection(
    tmp_path: Path, monkeypatch
):
    state = {"seq": 1}
    monkeypatch.setattr(projections, "load_projection", lambda *args: state)

    first = object()
    assert (
        task_records_snapshot(
            tmp_path,
            "economy",
            lambda s: first,
            stale_while_revalidate=True,
            incremental=True,
        )
        is first
    )

    load_started = threading.Event()
    load_release = threading.Event()
    loads = 0
    rebuilt = object()
    builds: list[int] = []

    def blocked_load(project_path, key):
        nonlocal loads
        loads += 1
        load_started.set()
        assert load_release.wait(timeout=5)
        return {"seq": 2}

    def build_rebuilt(s):
        builds.append(s["seq"])
        return rebuilt

    monkeypatch.setattr(projections, "load_projection", blocked_load)

    t0 = time.monotonic()
    got = task_records_snapshot(
        tmp_path,
        "economy",
        build_rebuilt,
        stale_while_revalidate=True,
        incremental=True,
    )
    elapsed = time.monotonic() - t0
    assert got is first
    assert elapsed < 0.5
    assert load_started.wait(timeout=5)

    # A second warm caller while load_projection is still blocked also returns
    # immediately without triggering a duplicate background load.
    t1 = time.monotonic()
    got2 = task_records_snapshot(
        tmp_path,
        "economy",
        build_rebuilt,
        stale_while_revalidate=True,
        incremental=True,
    )
    assert got2 is first
    assert time.monotonic() - t1 < 0.5
    assert loads == 1

    load_release.set()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if (
            task_records_snapshot(
                tmp_path,
                "economy",
                build_rebuilt,
                stale_while_revalidate=True,
                incremental=True,
            )
            is rebuilt
        ):
            break
        time.sleep(0.01)
    assert (
        task_records_snapshot(
            tmp_path,
            "economy",
            build_rebuilt,
            stale_while_revalidate=True,
            incremental=True,
        )
        is rebuilt
    )
    assert builds == [2]


@verifies("REQ-409", "REQ-409.hold_screen_load_budget")
def test_stale_while_revalidate_evaluates_inputs_fn_in_background(
    tmp_path: Path, monkeypatch
):
    state = {"seq": 1}
    monkeypatch.setattr(projections, "load_projection", lambda *args: state)

    first = object()
    assert (
        task_records_snapshot(
            tmp_path,
            "pool_spend",
            lambda s: first,
            inputs_fn=lambda: ("run-1", 1),
            stale_while_revalidate=True,
            incremental=True,
        )
        is first
    )

    inputs_started = threading.Event()
    inputs_release = threading.Event()
    rebuilt = object()
    builds: list[int] = []

    def blocked_inputs():
        inputs_started.set()
        assert inputs_release.wait(timeout=5)
        return ("run-2", 1)

    def build_rebuilt(s):
        builds.append(s["seq"])
        return rebuilt

    t0 = time.monotonic()
    got = task_records_snapshot(
        tmp_path,
        "pool_spend",
        build_rebuilt,
        inputs_fn=blocked_inputs,
        stale_while_revalidate=True,
        incremental=True,
    )
    assert got is first
    assert time.monotonic() - t0 < 0.5
    assert inputs_started.wait(timeout=5)

    inputs_release.set()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if (
            task_records_snapshot(
                tmp_path,
                "pool_spend",
                build_rebuilt,
                inputs_fn=lambda: ("run-2", 1),
                stale_while_revalidate=True,
                incremental=True,
            )
            is rebuilt
        ):
            break
        time.sleep(0.01)
    assert (
        task_records_snapshot(
            tmp_path,
            "pool_spend",
            build_rebuilt,
            inputs_fn=lambda: ("run-2", 1),
            stale_while_revalidate=True,
            incremental=True,
        )
        is rebuilt
    )
    assert builds == [1]
