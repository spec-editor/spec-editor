"""Regression test verifying ProjectionCache avoids legacy events.db after migration."""

from pathlib import Path
from types import SimpleNamespace

from src import legacy_db
from src.journal import store
from src.journal.consolidation import is_consolidated
from src.journal.models import JournalEvent
from src.journal.projections.cache import ProjectionCache
from src.runtime_stores import _deployed_revision, ensure_store_version


def test_projection_cache_uses_projections_cache_db_after_migration(
    tmp_path: Path,
) -> None:
    proj = tmp_path / "proj"
    rt = proj / "runtime"
    (rt / "tracestorage").mkdir(parents=True)
    # Create legacy events.db AND migrated tracestorage marker.
    (rt / "events.db").write_bytes(b"")
    (rt / "op_events.db").write_bytes(b"")
    (rt / "tracestorage" / "events.sqlite").write_bytes(b"")

    legacy_db.install()

    assert is_consolidated(proj) is True
    ensure_store_version(rt / "op_events.db", 1)
    assert _deployed_revision(proj) == ""
    assert (
        store._spill_id_stored(
            proj,
            JournalEvent(
                seq=1,
                ts="2026-12-18T00:00:00Z",
                kind="op/finished",
                payload={"spill_id": "test-spill-1"},
            ),
        )
        is False
    )
    assert store.projection_db_path(proj) == rt / "projections_cache.db"
    with store.projection_read_snapshot(proj) as snap:
        assert snap is None

    sample = SimpleNamespace(
        key="sample_migrated",
        version=1,
        initial=lambda: {"items": {}},
        apply=lambda state, event: state,
    )

    conn = store.projection_connect(proj, create=True)
    assert conn is not None
    record = '{"key": "sample_migrated", "version": 1, "last_seq": 0, "state": {"items": {"a": 1}}}'
    conn.execute(
        "INSERT OR REPLACE INTO journal_projections (slot, data) VALUES (?, ?)",
        ("sample_migrated", record),
    )
    conn.commit()

    cache = ProjectionCache(proj)
    assert cache.stored_last_seq("sample_migrated") == 0

    committed = cache.committed(sample)
    assert committed == {"items": {"a": 1}}


def test_mark_storage_owner_evicts_precached_remote_storage(tmp_path: Path) -> None:
    from src.storage import filesystem
    from src.storage.remote import RemoteStorage

    proj = tmp_path / "proj_owner"
    (proj / "runtime").mkdir(parents=True)
    (proj / "runtime" / "storage-call.token").write_text("tok", encoding="utf-8")
    key = str(proj.resolve())
    remote = RemoteStorage(proj, 8087, 0.1)
    filesystem._shared_storage_cache[key] = remote
    try:
        filesystem.mark_storage_owner(proj)
        assert filesystem.is_storage_owner(proj)
        assert key not in filesystem._shared_storage_cache
    finally:
        filesystem._shared_storage_cache.pop(key, None)
        filesystem._STORAGE_OWNER.discard(key)
