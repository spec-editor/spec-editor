"""Tests for src/storage/content_store.py — ContentStore text mode (Phase 6.1a)."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.storage.content_store import ContentStore


class TestPutGetExists:
    def test_put_then_get_roundtrips(self, tmp_path: Path) -> None:
        store = ContentStore(tmp_path, subdir="blobs")
        sha = store.put("hello world")
        assert sha == ContentStore.hash_of("hello world")
        assert store.get(sha) == "hello world"
        assert store.exists(sha)

    def test_get_missing_hash_returns_none(self, tmp_path: Path) -> None:
        store = ContentStore(tmp_path, subdir="blobs")
        assert store.get("0" * 64) is None
        assert store.exists("0" * 64) is False

    def test_path_layout_is_sha_prefix_sharded(self, tmp_path: Path) -> None:
        store = ContentStore(tmp_path, subdir="blobs")
        sha = store.put("some content")
        expected = tmp_path / "journal" / "blobs" / sha[:2] / f"{sha}.md"
        assert expected.is_file()
        assert expected.read_text(encoding="utf-8") == "some content"


class TestDedup:
    def test_identical_text_produces_one_blob(self, tmp_path: Path) -> None:
        store = ContentStore(tmp_path, subdir="blobs")
        sha1 = store.put("same content")
        sha2 = store.put("same content")
        assert sha1 == sha2

        blob_dir = tmp_path / "journal" / "blobs"
        md_files = list(blob_dir.rglob("*.md"))
        assert len(md_files) == 1

    def test_different_text_produces_different_blobs(self, tmp_path: Path) -> None:
        store = ContentStore(tmp_path, subdir="blobs")
        sha1 = store.put("content A")
        sha2 = store.put("content B")
        assert sha1 != sha2

        blob_dir = tmp_path / "journal" / "blobs"
        md_files = list(blob_dir.rglob("*.md"))
        assert len(md_files) == 2

    def test_second_put_does_not_rewrite_existing_blob(self, tmp_path: Path) -> None:
        store = ContentStore(tmp_path, subdir="blobs")
        sha = store.put("stable content")
        path = tmp_path / "journal" / "blobs" / sha[:2] / f"{sha}.md"
        mtime_before = path.stat().st_mtime_ns

        store.put("stable content")
        assert path.stat().st_mtime_ns == mtime_before


class TestAtomicity:
    def test_no_leftover_temp_files_after_put(self, tmp_path: Path) -> None:
        store = ContentStore(tmp_path, subdir="blobs")
        sha = store.put("atomic write test")
        shard_dir = tmp_path / "journal" / "blobs" / sha[:2]
        names = [p.name for p in shard_dir.iterdir()]
        assert names == [f"{sha}.md"]  # no "blob-*" tempfile left behind

    def test_write_once_content_is_immutable_on_disk(self, tmp_path: Path) -> None:
        store = ContentStore(tmp_path, subdir="blobs")
        sha = store.put("v1")
        # Even if a caller (incorrectly) tries to store different content
        # under a hash that doesn't match it, put() only ever writes to the
        # path derived from the *actual* content's own hash — so v1's blob
        # is never touched by an unrelated put().
        store.put("v2")
        assert store.get(sha) == "v1"


class TestDisabledKillSwitch:
    def test_put_returns_none_and_writes_nothing_when_disabled(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("SPEC_EDITOR_JOURNAL", "0")
        store = ContentStore(tmp_path, subdir="blobs")
        assert store.enabled is False

        result = store.put("should not be written")
        assert result is None
        assert not (tmp_path / "journal").exists()

    def test_enabled_when_env_var_absent_or_not_zero(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("SPEC_EDITOR_JOURNAL", raising=False)
        assert ContentStore(tmp_path, subdir="blobs").enabled is True

        monkeypatch.setenv("SPEC_EDITOR_JOURNAL", "1")
        assert ContentStore(tmp_path, subdir="blobs").enabled is True

    def test_get_still_works_when_disabled_after_the_fact(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        store = ContentStore(tmp_path, subdir="blobs")
        sha = store.put("written while enabled")

        monkeypatch.setenv("SPEC_EDITOR_JOURNAL", "0")
        # get()/exists() are not gated by the kill switch — only put() is,
        # mirroring how a disabled journal still lets existing files be read.
        assert store.get(sha) == "written while enabled"
        assert store.exists(sha)


class TestSuffixParameter:
    """Contract 8.1: breakpoint state snapshots are stored as ``.json``
    blobs (``src/breakpoints/ingest.py``) alongside the default ``.md``
    element-version blobs — same store, an optional ``suffix`` picks the
    on-disk extension. Default behaviour (no suffix passed) is unchanged.
    """

    def test_default_suffix_is_still_md(self, tmp_path: Path) -> None:
        store = ContentStore(tmp_path, subdir="blobs")
        sha = store.put("hello")
        expected = tmp_path / "journal" / "blobs" / sha[:2] / f"{sha}.md"
        assert expected.is_file()

    def test_custom_suffix_changes_on_disk_extension(self, tmp_path: Path) -> None:
        store = ContentStore(tmp_path, subdir="blobs")
        text = '{"entities": []}'
        sha = store.put(text, suffix=".json")
        assert sha == ContentStore.hash_of(text)
        expected = tmp_path / "journal" / "blobs" / sha[:2] / f"{sha}.json"
        assert expected.is_file()
        assert expected.read_text(encoding="utf-8") == text
        # not written under the default .md extension
        assert not (tmp_path / "journal" / "blobs" / sha[:2] / f"{sha}.md").exists()

    def test_get_requires_matching_suffix(self, tmp_path: Path) -> None:
        store = ContentStore(tmp_path, subdir="blobs")
        sha = store.put('{"a": 1}', suffix=".json")
        assert store.get(sha, suffix=".json") == '{"a": 1}'
        # default suffix (.md) doesn't find the .json-suffixed blob
        assert store.get(sha) is None

    def test_exists_requires_matching_suffix(self, tmp_path: Path) -> None:
        store = ContentStore(tmp_path, subdir="blobs")
        sha = store.put('{"a": 1}', suffix=".json")
        assert store.exists(sha, suffix=".json") is True
        assert store.exists(sha) is False

    def test_same_text_different_suffix_are_independent_dedup_buckets(
        self, tmp_path: Path
    ) -> None:
        store = ContentStore(tmp_path, subdir="blobs")
        text = "same bytes either way"
        sha_md = store.put(text)
        sha_json = store.put(text, suffix=".json")
        assert sha_md == sha_json  # same content -> same digest
        blob_dir = tmp_path / "journal" / "blobs" / sha_md[:2]
        assert (blob_dir / f"{sha_md}.md").is_file()
        assert (blob_dir / f"{sha_md}.json").is_file()
