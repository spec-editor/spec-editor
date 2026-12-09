"""COM-2685 / COM-2686: criterion ids are never read as element ids."""

import pytest

from src.agents.questions import acceptance_failure_context
from src.storage.filesystem import FilesystemStorage
from src.storage.models import NonElementIdError, is_non_element_id


@pytest.mark.parametrize("eid", ["AC-3", "COM-1#AC-3", ""])
def test_non_element_id_form(eid):
    assert is_non_element_id(eid)


@pytest.mark.parametrize("eid", ["COM-2685", "MOD-004.read_element"])
def test_element_id_form(eid):
    assert not is_non_element_id(eid)


def test_read_element_refuses_criterion_id_without_index():
    st = FilesystemStorage.__new__(FilesystemStorage)

    def boom(*a, **k):
        raise AssertionError("index touched")

    st._resolve_path = boom
    with pytest.raises(NonElementIdError):
        st.read_element("AC-3")


def test_question_requires_whole_refs():
    ctx = acceptance_failure_context(["COM-1"], "P1", ["COM-1#AC-3"], 2)
    assert ctx["failing_criteria"] == ["COM-1#AC-3"]
    with pytest.raises(ValueError):
        acceptance_failure_context(["COM-1"], "P1", ["AC-3"], 2)
