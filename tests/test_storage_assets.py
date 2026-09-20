"""Tests for src/storage/assets.py — AssetStore (contract 8.1).

Sibling of tests/test_blobs.py for BlobStore, adapted to a binary,
content-addressed, extension-aware store — see the module docstring in
src/storage/assets.py for why this is a separate store from BlobStore.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.storage.assets import AssetStore, sniff_content_type

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_JPEG_MAGIC = b"\xff\xd8\xff"


class TestPutGetExists:
    def test_put_then_get_roundtrips(self, tmp_path: Path) -> None:
        store = AssetStore(tmp_path)
        data = _PNG_MAGIC + b"\x00" * 20
        sha = store.put(data, ext="png")
        assert sha == AssetStore.hash_of(data)

        got = store.get(sha)
        assert got is not None
        got_data, got_ext = got
        assert got_data == data
        assert got_ext == "png"
        assert store.exists(sha)

    def test_get_missing_hash_returns_none(self, tmp_path: Path) -> None:
        store = AssetStore(tmp_path)
        assert store.get("0" * 64) is None
        assert store.exists("0" * 64) is False

    def test_path_layout_is_sha_prefix_sharded(self, tmp_path: Path) -> None:
        store = AssetStore(tmp_path)
        data = b"some binary content"
        sha = store.put(data, ext="bin")
        expected = tmp_path / "journal" / "assets" / sha[:2] / f"{sha}.bin"
        assert expected.is_file()
        assert expected.read_bytes() == data


class TestExtensionSanitization:
    def test_unsafe_extension_is_coerced_to_bin(self, tmp_path: Path) -> None:
        store = AssetStore(tmp_path)
        sha = store.put(b"x", ext="../../evil")
        _data, ext = store.get(sha)
        assert ext == "bin"

    def test_uppercase_extension_is_lowercased(self, tmp_path: Path) -> None:
        store = AssetStore(tmp_path)
        sha = store.put(b"x", ext="PNG")
        _data, ext = store.get(sha)
        assert ext == "png"

    def test_missing_extension_defaults_to_bin(self, tmp_path: Path) -> None:
        store = AssetStore(tmp_path)
        sha = store.put(b"x", ext="")
        _data, ext = store.get(sha)
        assert ext == "bin"


class TestDedup:
    def test_identical_bytes_produce_one_asset(self, tmp_path: Path) -> None:
        store = AssetStore(tmp_path)
        data = b"same bytes"
        sha1 = store.put(data, ext="png")
        sha2 = store.put(data, ext="png")
        assert sha1 == sha2

        asset_dir = tmp_path / "journal" / "assets"
        files = [p for p in asset_dir.rglob("*") if p.is_file()]
        assert len(files) == 1

    def test_second_put_does_not_rewrite_existing_asset(self, tmp_path: Path) -> None:
        store = AssetStore(tmp_path)
        data = b"stable bytes"
        sha = store.put(data, ext="png")
        path = tmp_path / "journal" / "assets" / sha[:2] / f"{sha}.png"
        mtime_before = path.stat().st_mtime_ns

        store.put(data, ext="png")
        assert path.stat().st_mtime_ns == mtime_before

    def test_dedup_ignores_the_extension_passed_on_the_second_put(
        self, tmp_path: Path
    ) -> None:
        """First write wins the extension — a second put() of the same
        bytes under a different ext is still a dedup hit (same digest),
        not a second file."""
        store = AssetStore(tmp_path)
        data = b"identical payload"
        sha1 = store.put(data, ext="png")
        sha2 = store.put(data, ext="jpg")
        assert sha1 == sha2
        _data, ext = store.get(sha1)
        assert ext == "png"  # first write's extension sticks


class TestAtomicity:
    def test_no_leftover_temp_files_after_put(self, tmp_path: Path) -> None:
        store = AssetStore(tmp_path)
        sha = store.put(b"atomic write test", ext="png")
        shard_dir = tmp_path / "journal" / "assets" / sha[:2]
        names = [p.name for p in shard_dir.iterdir()]
        assert names == [f"{sha}.png"]


class TestDisabledKillSwitch:
    def test_put_returns_none_and_writes_nothing_when_disabled(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("SPEC_EDITOR_JOURNAL", "0")
        store = AssetStore(tmp_path)
        assert store.enabled is False

        result = store.put(b"should not be written", ext="png")
        assert result is None
        assert not (tmp_path / "journal").exists()

    def test_enabled_when_env_var_absent_or_not_zero(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("SPEC_EDITOR_JOURNAL", raising=False)
        assert AssetStore(tmp_path).enabled is True
        monkeypatch.setenv("SPEC_EDITOR_JOURNAL", "1")
        assert AssetStore(tmp_path).enabled is True


class TestSniffContentType:
    def test_png_magic(self) -> None:
        assert sniff_content_type(_PNG_MAGIC + b"...") == "image/png"

    def test_jpeg_magic(self) -> None:
        assert sniff_content_type(_JPEG_MAGIC + b"...") == "image/jpeg"

    def test_gif_magic(self) -> None:
        assert sniff_content_type(b"GIF89a...") == "image/gif"

    def test_webp_magic(self) -> None:
        data = b"RIFF" + b"\x00\x00\x00\x00" + b"WEBP" + b"..."
        assert sniff_content_type(data) == "image/webp"

    def test_pdf_magic(self) -> None:
        assert sniff_content_type(b"%PDF-1.4...") == "application/pdf"

    def test_unknown_bytes_fall_back_to_octet_stream(self) -> None:
        assert sniff_content_type(b"not a known format") == "application/octet-stream"

    def test_riff_without_webp_marker_is_not_misclassified(self) -> None:
        data = b"RIFF" + b"\x00\x00\x00\x00" + b"AVI " + b"..."
        assert sniff_content_type(data) == "application/octet-stream"
