"""Execution-based integration tests.

A package (like ``tests`` itself), so ``tests/integration/conftest.py`` is
imported exactly once — as ``tests.integration.conftest``, the name the
tests here import :class:`~tests.integration.conftest.CliRecorder` from.
Without this file pytest also imports the same conftest under the bare
name ``conftest``, giving two distinct ``CliRecorder`` classes for one
fixture.
"""
