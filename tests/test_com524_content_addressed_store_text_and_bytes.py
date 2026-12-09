"""Acceptance test for COM-524.



Confirms one ContentStore API handles both text and bytes by hash, and that
the old two-class split (BlobStore/AssetStore) no longer exists in the code.
"""

from __future__ import annotations

from pathlib import Path

from src.storage.content_store import ContentStore
from src.tracing import implements_module

implements_module("COM-524")


def test_content_addressed_store_text_and_bytes(tmp_path: Path) -> None:
    text_store = ContentStore(tmp_path, subdir="blobs")
    text_sha = text_store.put("hello world")
    assert text_store.get(text_sha) == "hello world"

    bytes_store = ContentStore(tmp_path, subdir="assets")
    data = b"\x89PNG\r\n\x1a\n" + b"\x00" * 4
    bytes_sha = bytes_store.put(data, ext="png")
    assert bytes_store.get(bytes_sha, mode="bytes") == data

    # Same class, same API, mode picked per call.
    assert type(text_store) is type(bytes_store) is ContentStore

    storage_dir = Path(__file__).resolve().parents[1] / "src" / "storage"
    assert not (storage_dir / "blobs.py").exists()
    assert not (storage_dir / "assets.py").exists()
