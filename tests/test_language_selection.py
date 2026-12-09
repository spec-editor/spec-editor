""""""

from pathlib import Path

import pytest

from src.config.languages import UnsupportedLanguageError, select_language_files
from src.tracing import implements_module

implements_module("COM-1544")


def test_language_selection_files():
    m, p = select_language_files("de", Path("data"))
    assert m.name == "waterfall-de.yaml" and p.name == "de.yaml"
    assert select_language_files("en", Path("data"))[0].name == "waterfall.yaml"


def test_language_selection_refuses_unsupported():
    with pytest.raises(UnsupportedLanguageError):
        select_language_files("xx", Path("data"))
