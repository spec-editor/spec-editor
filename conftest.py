"""Load installation isolation once, before collecting any suite.

@implements REQ-159
@implements REQ-223
"""

import pytest

pytest_plugins = ["tests.installation_isolation"]
# Isolation precedes application imports (REQ-223): tests.conftest imports src,
# and pytest loads pytest_plugins only after this module has run.
pytest.register_assert_rewrite(*pytest_plugins)
import tests.installation_isolation

# Use the same fixture for core tests, plugin suites and nested pytester runs.
from tests.conftest import bound_project
