""""""

import pytest

from src.mcp.validator import _pytest_k_without_path
from src.tracing import implements_module

implements_module("COM-503")


@pytest.mark.parametrize(
    "command",
    ['pytest -q -k "foo"', "pytest -k foo", "cd x && pytest -q -k 'a or b'"],
)
def test_k_without_path_rejected(command):
    assert _pytest_k_without_path(command)


@pytest.mark.parametrize(
    "command",
    [
        'pytest -q tests -k "foo"',
        "pytest -q plugins/a/tests/t.py -k foo",
        "pytest -q",
        "pytest -q tests",
    ],
)
def test_accepted(command):
    assert not _pytest_k_without_path(command)
