"""Language selection for methodology and prompt files."""

from pathlib import Path

from src.config._data_path import data_path
from src.tracing import implements_module

implements_module("COM-1544", "COM-1545")


SUPPORTED_LANGUAGES = ("en", "es", "pt", "fr", "de", "ru", "tr", "id", "zh", "ko")


class UnsupportedLanguageError(ValueError):
    """Raised for a language code outside SUPPORTED_LANGUAGES."""


def select_language_files(
    language: str, data_dir: Path | None = None
) -> tuple[Path, Path]:
    """Return (methodology_file, prompt_file) for a project language.

    Each file falls back to the English one when the language's file is
    absent. Unsupported codes are refused with the list of supported codes.
    """
    if language not in SUPPORTED_LANGUAGES:
        raise UnsupportedLanguageError(
            f"Unsupported language '{language}'. "
            f"Supported codes: {', '.join(SUPPORTED_LANGUAGES)}"
        )
    base = Path(data_dir) if data_dir is not None else data_path("")
    methodology = (
        base
        / "methodologies"
        / ("waterfall.yaml" if language == "en" else f"waterfall-{language}.yaml")
    )
    prompt = base / "prompts" / f"{language}.yaml"
    if not methodology.exists():
        methodology = base / "methodologies" / "waterfall.yaml"
    if not prompt.exists():
        prompt = base / "prompts" / "en.yaml"
    return methodology, prompt
