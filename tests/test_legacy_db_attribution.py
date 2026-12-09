"""Obsolete-store refusals identify callers without depending on their package name."""

import pytest

from src import legacy_db


@pytest.mark.parametrize("module_name", ["src.reader", "example_extension.reader"])
def test_database_refusal_attributes_application_callers(module_name):
    def check():
        return legacy_db._module()

    namespace = {"__name__": module_name, "check": check}
    exec("def read():\n    return check()\n", namespace)
    assert namespace["read"]() == module_name
