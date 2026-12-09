""""""

import json

from src.journal.continuity import journal_matches_marker, journal_size, save_marker
from src.tracing import implements_module, verifies
from tests.test_journal_continuity_on_start import _seed, _truncate

implements_module("COM-603")


def test_journal_continuity_size_from_index(tmp_path, monkeypatch):
    _seed(tmp_path, 3)
    # COM-603/COM-2137: the aggregate must not parse any event payload.
    journal_size(tmp_path)
    calls = []
    real = json.loads
    monkeypatch.setattr(
        json, "loads", lambda s, *a, **k: calls.append(s) or real(s, *a, **k)
    )
    assert journal_size(tmp_path) == (3, 3)
    assert not [c for c in calls if "a/b" in str(c)]


def test_journal_continuity_size_from_index_marker(tmp_path):
    _seed(tmp_path, 1)
    save_marker(tmp_path)
    assert journal_matches_marker(tmp_path)


@verifies(
    "COM-603",
    "REQ-376",
    note="shortening fails the check unless the archive rewrote the marker.; compare the active store with its saved marker.",
)
def test_journal_continuity_after_archive(tmp_path):
    """"""
    from src.journal.continuity import (
        _write_marker,
        check_journal_continuity,
        read_marker,
    )

    _seed(tmp_path, 3)
    save_marker(tmp_path)
    assert read_marker(tmp_path) == {"count": 3, "last_seq": 3}

    _truncate(tmp_path, keep_first=False)
    assert journal_size(tmp_path) == (1, 3)
    assert not journal_matches_marker(tmp_path)
    # the archive rewrites the marker: count = rows left, last_seq kept
    _write_marker(tmp_path, 1, 3)
    assert journal_matches_marker(tmp_path)
    assert check_journal_continuity(tmp_path)
