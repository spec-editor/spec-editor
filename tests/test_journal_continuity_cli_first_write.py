""""""

import pytest

from src.journal import writer as writer_mod
from src.journal.continuity import journal_size, save_marker
from src.journal.reader import JournalReader
from src.journal.writer import JournalContinuityError, JournalWriter
from src.tracing import implements_module, verifies
from tests.test_journal_continuity_on_start import _seed, _truncate

implements_module("COM-603")


@verifies("REQ-376", note="COM-556: refusal must protect the active store.")
def test_journal_continuity_cli_first_write_rejected_when_shorter(tmp_path):
    _seed(tmp_path, 3)
    save_marker(tmp_path)

    _truncate(tmp_path)
    writer_mod._continuity_checked.clear()  # a fresh short-lived CLI process
    with pytest.raises(JournalContinuityError):
        JournalWriter(tmp_path).append("cli/test", {})
    # only the record naming the refusal is stored (COM-2427) ...
    kinds = [e.kind for e in JournalReader(tmp_path).iter_events()]
    assert kinds == ["a/b", "error/journal-continuity"]
    assert journal_size(tmp_path) == (2, 2)
    # ... and it does not fill the shortfall: the next write is refused too
    writer_mod._continuity_checked.clear()
    with pytest.raises(JournalContinuityError):
        JournalWriter(tmp_path).append("cli/test", {})
