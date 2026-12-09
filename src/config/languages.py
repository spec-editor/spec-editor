"""Supported content languages and language-based file selection."""

from __future__ import annotations

from pathlib import Path

from src.tracing import implements, implements_module

implements_module("COM-1544")


SUPPORTED_LANGUAGES = ("en", "es", "pt", "fr", "de", "ru", "tr", "id", "zh", "ko")


class UnsupportedLanguageError(ValueError):
    """The language code is not one of SUPPORTED_LANGUAGES."""


def _check(language: str) -> str:
    code = (language or "").strip().lower()
    if code not in SUPPORTED_LANGUAGES:
        raise UnsupportedLanguageError(
            f"Unsupported language '{language}'; supported: {', '.join(SUPPORTED_LANGUAGES)}"
        )
    return code


@implements("COM-1544")
def methodology_filename(language: str) -> str:
    """waterfall.yaml for English, waterfall-<lang>.yaml otherwise."""
    code = _check(language)
    return "waterfall.yaml" if code == "en" else f"waterfall-{code}.yaml"


@implements("COM-1545")
def prompt_filename(language: str) -> str:
    """"""
    return f"{_check(language)}.yaml"


@implements("COM-1544")
def select_language_files(language: str, data_dir: Path) -> tuple[Path, Path]:
    """(methodology file, prompts file) of a supported language; refuses others."""
    return (
        data_dir / "methodologies" / methodology_filename(language),
        data_dir / "prompts" / prompt_filename(language),
    )
