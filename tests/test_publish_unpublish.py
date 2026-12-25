"""Unit tests for local published-snapshot record helpers and unpublish URL derivation."""

from __future__ import annotations

import stat

from src.export.publish_snapshot import (
    derive_unpublish_url,
    load_published_record,
    remove_published_record,
    save_published_record,
)


def test_derive_unpublish_url():
    assert (
        derive_unpublish_url(
            "https://publish.spec-editor.com/api/v1/publish", "snap_abc123"
        )
        == "https://publish.spec-editor.com/api/v1/snapshots/snap_abc123"
    )
    assert (
        derive_unpublish_url("http://127.0.0.1:8090/publish", "id-with-dash")
        == "http://127.0.0.1:8090/api/v1/snapshots/id-with-dash"
    )


def test_published_record_save_load_remove_and_mode(tmp_path):
    assert load_published_record(tmp_path) is None
    saved = save_published_record(
        tmp_path,
        snapshot_id="snap_1",
        url="https://publish.spec-editor.com/s/snap_1",
        endpoint="https://publish.spec-editor.com/api/v1/publish",
        delete_token="tok_secret_1",
        expires_at="2027-01-01T00:00:00+00:00",
    )
    assert saved["snapshot_id"] == "snap_1"
    record_file = tmp_path / ".spec-editor" / "published.json"
    assert record_file.is_file()
    mode = stat.S_IMODE(record_file.stat().st_mode)
    assert mode == 0o600

    loaded = load_published_record(tmp_path)
    assert loaded is not None
    assert loaded["delete_token"] == "tok_secret_1"

    save_published_record(
        tmp_path,
        snapshot_id="snap_2",
        url="https://publish.spec-editor.com/s/snap_2",
        endpoint="https://publish.spec-editor.com/api/v1/publish",
        delete_token="tok_secret_2",
    )
    assert load_published_record(tmp_path)["snapshot_id"] == "snap_2"
    assert load_published_record(tmp_path, "snap_1")["delete_token"] == "tok_secret_1"

    assert remove_published_record(tmp_path, "snap_2") is True
    assert remove_published_record(tmp_path, "snap_2") is False
    assert load_published_record(tmp_path)["snapshot_id"] == "snap_1"
