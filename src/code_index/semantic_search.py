"""``search_semantic`` of a run with the core alone: search code by meaning.

Needs the optional ``embeddings`` extra; without it the answer is one line
saying so. The index is held in memory, so nothing is written into the code
folder. Only files the folder guard allows are opened.
"""

from __future__ import annotations

import importlib.util
import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np

from src.agents.evidence.ignored_paths import is_ignored
from src.code_index.folder_guard import CodeReadRefusedError, guard_code_folder_read
from src.tracing import implements, implements_module

implements_module("COM-2827", "WID-168")

NOT_INSTALLED = (
    "Semantic search is not installed: install the embeddings extra "
    "(pip install 'spec-editor[embeddings]')."
)
_MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"
_SUFFIXES = frozenset({".py", ".ts", ".tsx", ".js", ".jsx", ".go", ".java", ".rs"})
#: A line that starts a function, class or type; the name is the last group.
_DEFINITION = re.compile(
    r"^[ \t]*(?:(?:export|default|public|private|protected|static|abstract|final"
    r"|async|pub(?:\([a-z]+\))?)\s+)*"
    r"(def|class|function|func|fn|interface|struct|trait|enum)\b"
    r"(?:\s*\([^)\n]*\))?[\s*]*([A-Za-z_$][\w$]*)",
    re.MULTILINE,
)
_CLASS_KEYWORDS = frozenset({"class", "interface", "struct", "trait", "enum"})

_model: Any = None
#: Code folder -> (file signature, chunks, their vectors).
_INDEXES: dict[Path, tuple[tuple, list[dict[str, Any]], np.ndarray]] = {}
#: Trimmed text corpus -> (model object, their vectors).
_TEXT_INDEXES: dict[tuple[str, ...], tuple[Any, np.ndarray]] = {}


def _extra_installed() -> bool:
    return all(importlib.util.find_spec(m) for m in ("fastembed", "onnxruntime"))


def _embed(texts: list[str]) -> np.ndarray:
    global _model
    if _model is None:
        from fastembed import TextEmbedding

        # fastembed's default cache is under the OS temp dir, which gets purged.
        cache = os.environ.get("FASTEMBED_CACHE_PATH") or str(
            Path.home() / ".cache" / "spec-editor" / "fastembed"
        )
        _model = TextEmbedding(model_name=_MODEL_NAME, cache_dir=cache, threads=1)
    return np.array(list(_model.embed(texts)), dtype=np.float32)


def _readable_files(root: Path) -> Iterator[tuple[str, Path]]:
    """``(relative name, path to open)`` of each source file the guard allows."""
    for dirpath, dirnames, filenames in os.walk(root):
        base = Path(dirpath).relative_to(root)
        dirnames[:] = sorted(d for d in dirnames if not is_ignored(base / d))
        for name in sorted(filenames):
            rel = base / name
            if rel.suffix not in _SUFFIXES:
                continue
            try:
                path = guard_code_folder_read(root, rel)
            except CodeReadRefusedError:
                continue
            if path.is_file():
                yield rel.as_posix(), path


def _chunks(rel: str, text: str) -> list[dict[str, Any]]:
    """One chunk per definition: from its line up to the next definition."""
    found = list(_DEFINITION.finditer(text))
    ends = [m.start() for m in found[1:]] + [len(text)]
    return [
        {
            "rel_path": rel,
            "symbol": match.group(2),
            "kind": "class" if match.group(1) in _CLASS_KEYWORDS else "function",
            "text": text[match.start() : end][:2000],
            "docstring": "",
            "line": text.count("\n", 0, match.start()) + 1,
        }
        for match, end in zip(found, ends, strict=True)
    ]


def _index(root: Path, rebuild: bool) -> tuple[list[dict[str, Any]], np.ndarray]:
    files = list(_readable_files(root))
    signature = tuple(
        (rel, str(path), path.stat().st_mtime_ns, path.stat().st_size)
        for rel, path in files
    )
    held = _INDEXES.get(root)
    if held and held[0] == signature and not rebuild:
        return held[1], held[2]
    chunks = [
        chunk
        for rel, path in files
        for chunk in _chunks(rel, path.read_text(encoding="utf-8", errors="replace"))
    ]
    vectors = _embed([c["text"][:500] for c in chunks]) if chunks else np.empty((0, 0))
    _INDEXES[root] = (signature, chunks, vectors)
    return chunks, vectors


@implements("COM-2827.answer_semantic_search", "COM-2827", read_only=True)
def answer_semantic_search(
    code_dir: str | Path, query: str, top_k: int = 10, rebuild: bool = False
) -> dict[str, Any]:
    """Search the code of ``code_dir`` by meaning.

    ``status`` is ``ok``, ``not_installed`` or ``error``; a failure is
    answered, never raised, so the run goes on.

    """
    answer: dict[str, Any] = {"query": query, "results": []}
    if not _extra_installed():
        return {**answer, "status": "not_installed", "message": NOT_INSTALLED}
    if not query or not query.strip():
        return {**answer, "status": "error", "error": "query is required"}
    root = Path(code_dir)
    if not root.is_dir():
        error = f"Code directory not found: {code_dir}"
        return {**answer, "status": "error", "error": error}
    try:
        chunks, vectors = _index(root.resolve(), rebuild)
        if chunks:
            wanted = _embed([query])[0]
            scores = (
                vectors
                @ wanted
                / (np.linalg.norm(vectors, axis=1) * np.linalg.norm(wanted) + 1e-10)
            )
            best = np.argsort(scores)[::-1][: min(max(1, top_k), 50)]
            answer["results"] = [
                {**chunks[i], "score": round(float(scores[i]), 4)}
                for i in best
                if scores[i] >= 0.15
            ]
    except Exception as exc:  # noqa: BLE001 - e.g. the model cannot be downloaded
        return {**answer, "status": "error", "error": str(exc)}
    return {**answer, "status": "ok", "chunks_total": len(chunks), "stale": False}


@implements("COM-2827", "WID-168", read_only=True)
def extract_code_chunks(rel_path: str, text: str) -> list[dict[str, Any]]:
    """Extract definition chunks from ``text`` using the semantic code chunker."""
    return _chunks(rel_path, text)


@implements("COM-2827", "WID-168", read_only=True)
def rank_texts_semantically(texts: list[str], query: str) -> dict[str, Any]:
    """Score ``texts`` against ``query`` by semantic embedding cosine similarity.

    ``status`` is ``ok``, ``not_installed`` or ``error``; a failure is answered,
    never raised.
    """
    answer: dict[str, Any] = {"query": query, "scores": []}
    if not _extra_installed():
        return {**answer, "status": "not_installed", "message": NOT_INSTALLED}
    if not query or not query.strip():
        return {**answer, "status": "error", "error": "query is required"}
    if not texts:
        return {**answer, "status": "ok"}
    try:
        wanted = _embed([query])[0]
        trimmed = tuple(str(t)[:500] for t in texts)
        cached = _TEXT_INDEXES.get(trimmed)
        if cached is not None and cached[0] is _model:
            vectors = cached[1]
        else:
            if len(_TEXT_INDEXES) >= 64:
                _TEXT_INDEXES.clear()
            vectors = _embed(list(trimmed))
            _TEXT_INDEXES[trimmed] = (_model, vectors)
        scores = (
            vectors
            @ wanted
            / (np.linalg.norm(vectors, axis=1) * np.linalg.norm(wanted) + 1e-10)
        )
        answer["scores"] = [round(float(s), 4) for s in scores]
    except Exception as exc:  # noqa: BLE001
        return {**answer, "status": "error", "error": str(exc)}
    return {**answer, "status": "ok"}
