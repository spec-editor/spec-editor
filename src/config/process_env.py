"""Inherited test-process identity."""

import os
import sys

from src.tracing import implements, implements_module

implements_module("COM-2789", "COM-2790")


TEST_PROCESS_ENV = "SPEC_EDITOR_TEST_PROCESS"


@implements("COM-2789", note="pytest and descendants retain their test identity.")
def is_test_process() -> bool:
    """"""
    return (
        "pytest" in sys.modules
        or "PYTEST_CURRENT_TEST" in os.environ
        or bool(os.environ.get(TEST_PROCESS_ENV))
    )


@implements(
    "COM-2790.mark_test_process_env",
    "COM-2790",
    note="mark a child environment without marking its parent.",
)
def mark_test_process_env(env: dict[str, str]) -> dict[str, str]:
    """"""
    return {**env, TEST_PROCESS_ENV: "1"}
