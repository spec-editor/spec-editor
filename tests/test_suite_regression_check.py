""""""

from src.agents.operator_on_duty import check_suite_regression
from src.tracing import implements_module

implements_module("COM-1673")


def _run(candidate: int, blue: int):
    records: list[tuple[str, dict]] = []
    result = check_suite_regression(
        candidate, blue, lambda kind, payload: records.append((kind, payload))
    )
    return result, records


def test_more_failures_refused_and_journaled():
    result, records = _run(5, 4)
    assert result and "refused" in result
    assert records == [
        ("release/suite-regression", {"candidate_failed": 5, "blue_failed": 4})
    ]


def test_equal_or_fewer_failures_pass():
    for candidate in (4, 3):
        result, records = _run(candidate, 4)
        assert result is None
        assert records == []
