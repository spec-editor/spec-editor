"""Model content language: the project setting and the rule that checks it."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from src.config.settings import Settings
from src.tracing import implements, implements_module

implements_module("MOD-005")


_CYRILLIC_LANGUAGES = frozenset({"ru", "uk", "bg", "be", "sr", "mk"})
_PROSE_SUFFIXES = frozenset({".md", ".txt", ".rst"})
_CODE_TEXT_SUFFIXES = frozenset(
    {
        ".py",
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
        ".html",
        ".htm",
        ".vue",
        ".svelte",
        ".json",
        ".yaml",
        ".yml",
        ".toml",
    }
)
_SKIP_DIRS = frozenset(
    {
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        "dist",
        "build",
        "target",
        "vendor",
        "skills",
        "journal",
        "runtime",
        "logs",
        "config",
    }
)
_SKIP_FILES = frozenset(
    {
        "methodology.yaml",
        "agents.yaml",
        "agents.composed.yaml",
        "local.yaml",
        "project.yaml",
    }
)
_MAX_SAMPLE_BYTES = 64 * 1024
_MAX_FILE_BYTES = 4 * 1024


@dataclass(frozen=True)
class ContentLanguageWarning:
    element_id: str
    language: str
    message: str
    severity: str = "warning"


@implements("MOD-005.resolve_content_language", "COM-859")
def resolve_content_language(
    settings: Settings | None = None,
    project_path: str | Path | None = None,
) -> str:
    """The language code model content is written in (default ``en``)."""
    active = settings or Settings()
    if "content_language" in active.model_fields_set:
        value = active.content_language
    else:
        proj = project_path if project_path is not None else active.project_path
        project_value = None
        if proj is not None:
            from src.config.layered_settings import read_project_settings

            raw = read_project_settings(proj).get("content_language")
            if isinstance(raw, str) and raw.strip():
                project_value = raw
        value = project_value or active.content_language
    return (value or "en").strip().lower() or "en"


def _has_cyrillic(text: str) -> bool:
    return any("\u0400" <= c <= "\u04ff" for c in text)


def _count_scripts(text: str) -> tuple[int, int, int, int]:
    cyrillic = 0
    hangul = 0
    cjk = 0
    latin = 0
    for c in text:
        if "\u0400" <= c <= "\u04ff":
            cyrillic += 1
        elif "\uac00" <= c <= "\ud7af":
            hangul += 1
        elif "\u4e00" <= c <= "\u9fff":
            cjk += 1
        elif c.isascii() and c.isalpha():
            latin += 1
    return cyrillic, hangul, cjk, latin


@implements("COM-859")
def detect_project_content_language(project_path: str | Path) -> str | None:
    """Detect the dominant content language from a project folder's own texts.

    Returns a supported language code (e.g. ``ru``, ``ko``, ``zh``, ``en``) when
    readable project texts are found, or ``None`` for an empty folder so the
    caller can fall back to the locale.
    """
    root = Path(project_path)
    if not root.is_dir():
        return None

    prose_files: list[Path] = []
    code_files: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d for d in dirnames if not d.startswith(".") and d not in _SKIP_DIRS
        )
        base = Path(dirpath)
        for name in sorted(filenames):
            if name.startswith(".") or name in _SKIP_FILES:
                continue
            p = base / name
            suffix = p.suffix.lower()
            if suffix in _PROSE_SUFFIXES:
                prose_files.append(p)
            elif suffix in _CODE_TEXT_SUFFIXES:
                code_files.append(p)

    def _sample(paths: list[Path]) -> str:
        chunks: list[str] = []
        total = 0
        for p in paths:
            try:
                text = p.read_text(encoding="utf-8", errors="ignore")[:_MAX_FILE_BYTES]
            except OSError:
                continue
            if not text:
                continue
            chunks.append(text)
            total += len(text)
            if total >= _MAX_SAMPLE_BYTES:
                break
        return "\n".join(chunks)

    prose_sample = _sample(prose_files)
    p_cyr, p_han, p_cjk, p_lat = _count_scripts(prose_sample)
    if p_cyr >= 10 or (p_cyr > 0 and p_cyr >= p_lat * 0.1):
        return "ru"
    if p_han >= 10:
        return "ko"
    if p_cjk >= 10:
        return "zh"

    code_sample = _sample(code_files)
    c_cyr, c_han, c_cjk, c_lat = _count_scripts(code_sample)
    if p_cyr + c_cyr >= 10:
        return "ru"
    if p_han + c_han >= 10:
        return "ko"
    if p_cjk + c_cjk >= 10:
        return "zh"
    if p_lat + c_lat >= 10:
        return "en"
    return None


@implements("MOD-005.check_content_language")
def check_content_language(
    element_id: str, title: str, content: str = "", language: str | None = None
) -> list[ContentLanguageWarning]:
    """Warning when an element's text is in another script than the content language.

    Only the Cyrillic/Latin split is detected: a Cyrillic title under a
    non-Cyrillic language, or Latin-only text under a Cyrillic one.


    """
    language = language or resolve_content_language()
    text = f"{title}\n{content}"
    cyrillic = _has_cyrillic(text)
    if language in _CYRILLIC_LANGUAGES:
        wrong = not cyrillic and any(c.isascii() and c.isalpha() for c in title)
    else:
        wrong = cyrillic
    if not wrong:
        return []
    return [
        ContentLanguageWarning(
            element_id,
            language,
            f"{element_id}: text is not in the project content language '{language}'",
        )
    ]
