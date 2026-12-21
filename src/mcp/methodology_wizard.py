"""Read-only MCP tool for the start-time methodology selection wizard."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from src.config.methodology import Methodology, MethodologyManager
from src.config.methodology_catalog import (
    CatalogEntry,
    Match,
    describe_catalog,
    select_methodology,
)
from src.config.methodology_gen import MethodologyGenerationError, MethodologyGenerator
from src.tracing import implements, implements_module

implements_module("WID-169")

_REPO_METADATA_FILES: tuple[str, ...] = (
    "README.md",
    "README.rst",
    "README.txt",
    "pyproject.toml",
    "package.json",
    "Cargo.toml",
    "go.mod",
    "pom.xml",
    "build.gradle",
)

_IGNORED_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        "dist",
        "build",
        "target",
        ".next",
        ".pytest_cache",
    }
)

_MAX_FILE_BYTES = 4096
_MAX_ALTERNATIVES = 4


def _humanize_topic_name(name: str) -> str:
    return name.replace("_", " ").replace("-", " ").strip().title() or name


def _scan_repository_signals(repo_dir: Path) -> tuple[str, list[str]]:
    """Extract lightweight domain text and human-readable signals from a repository."""
    signals: list[str] = []
    text_parts: list[str] = [repo_dir.name]

    found_files: list[str] = []
    for filename in _REPO_METADATA_FILES:
        candidate = repo_dir / filename
        if not candidate.is_file():
            continue
        found_files.append(filename)
        try:
            raw = candidate.read_text(encoding="utf-8", errors="ignore")[
                :_MAX_FILE_BYTES
            ]
        except OSError:
            continue
        if filename == "package.json":
            try:
                pkg = json.loads(raw)
                pkg_bits = [
                    str(pkg.get("name", "")),
                    str(pkg.get("description", "")),
                    " ".join(str(k) for k in (pkg.get("keywords") or [])),
                ]
                text_parts.append(" ".join(b for b in pkg_bits if b))
            except ValueError:
                text_parts.append(raw)
        else:
            text_parts.append(raw)

    if found_files:
        signals.append(f"Detected repository files: {', '.join(found_files)}")

    try:
        top_dirs = sorted(
            entry.name
            for entry in repo_dir.iterdir()
            if entry.is_dir()
            and not entry.name.startswith(".")
            and entry.name not in _IGNORED_DIRS
        )[:12]
    except OSError:
        top_dirs = []

    if top_dirs:
        signals.append(f"Top-level folders: {', '.join(top_dirs)}")
        text_parts.append(" ".join(top_dirs))

    if not signals:
        signals.append(f"Scanned repository directory: {repo_dir.name}")

    return "\n".join(p for p in text_parts if p.strip()), signals


def _build_topic_reasons(
    methodology: Methodology,
    *,
    match_reasons: list[str],
    domain_text: str,
    input_mode: str,
) -> list[dict[str, Any]]:
    """Build per-topic (aspect) explanations for why each topic is proposed."""
    primary_context = "; ".join(
        r for r in match_reasons if r and r != "no word overlap"
    ) or (
        f"domain '{methodology.domain}'"
        if methodology.domain
        else "project start baseline"
    )
    source_phrase = {
        "description": "your product description",
        "repository": "the scanned repository",
        "both": "your product description and repository",
        "default": "the default project-start baseline",
    }.get(input_mode, "your project context")

    topics: list[dict[str, Any]] = []
    for aspect in methodology.aspects:
        element_types = [et.name for et in aspect.element_types]
        title = _humanize_topic_name(aspect.name)
        desc = (aspect.description or "").strip()
        type_summary = ", ".join(element_types[:5])
        if len(element_types) > 5:
            type_summary += f" (+{len(element_types) - 5} more)"

        if desc:
            reason = f"{desc} Included for {source_phrase} ({primary_context})."
        elif type_summary:
            reason = f"Covers {type_summary} for {source_phrase} ({primary_context})."
        else:
            reason = f"Core topic of '{methodology.name}' for {source_phrase} ({primary_context})."

        topics.append(
            {
                "name": aspect.name,
                "title": title,
                "description": desc,
                "element_types": element_types,
                "reason": reason,
            }
        )
    return topics


def _select_catalog_entries_for_language(
    entries: list[CatalogEntry], language: str
) -> list[CatalogEntry]:
    """Keep valid catalog entries, preferring the requested language per methodology title."""
    valid = [e for e in entries if e.error is None]
    lang = (language or "en").strip().lower() or "en"
    by_title: dict[str, list[CatalogEntry]] = {}
    for entry in valid:
        by_title.setdefault(entry.title, []).append(entry)

    selected: list[CatalogEntry] = []
    for group in by_title.values():
        chosen = next((e for e in group if e.language == lang), None)
        if chosen is None:
            chosen = next((e for e in group if e.language == "en"), group[0])
        selected.append(chosen)
    return selected


def _run_generator_sync(
    generator: MethodologyGenerator, domain_text: str, *, language: str
) -> Any:
    coro = generator.generate(domain_text, language=language)
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


@implements("WID-169", "WID-169.propose_start_methodology", read_only=True)
def propose_start_methodology(
    *,
    product_description: str = "",
    repository_path: str = "",
    language: str = "en",
    use_generator: bool = False,
    project_path: str = "",
    manager: MethodologyManager | None = None,
    llm_provider: Any = None,
) -> dict[str, Any]:
    """Propose a start-time methodology with topic reasons for human confirmation.

    Read-only: never writes files to disk. Combines deterministic catalog ranking
    (:func:`select_methodology`) with optional LLM generation
    (:meth:`MethodologyGenerator.generate`) when ``use_generator=True`` and an
    LLM provider is available.
    """
    desc = (product_description or "").strip()
    repo_raw = (repository_path or "").strip()
    repo_signals: list[str] = []
    repo_text = ""

    if repo_raw:
        repo_candidate = Path(repo_raw)
        if not repo_candidate.is_absolute() and project_path:
            repo_candidate = Path(project_path) / repo_candidate
        if not repo_candidate.exists() or not repo_candidate.is_dir():
            return {
                "status": "error",
                "error": f"Repository path does not exist or is not a directory: {repo_raw}",
                "product_description": desc,
                "repository_path": repo_raw,
                "repository_signals": [],
                "requires_confirmation": True,
            }
        repo_text, repo_signals = _scan_repository_signals(repo_candidate)

    if desc and repo_raw:
        input_mode = "both"
    elif desc:
        input_mode = "description"
    elif repo_raw:
        input_mode = "repository"
    else:
        input_mode = "default"

    combined_text = "\n".join(part for part in (desc, repo_text) if part).strip()

    mgr = manager or MethodologyManager()
    catalog_all = describe_catalog(mgr)
    catalog_entries = _select_catalog_entries_for_language(catalog_all, language)
    entry_by_name = {entry.name: entry for entry in catalog_entries}

    matches: list[Match] = select_methodology(catalog_entries, combined_text)
    generator_note: str | None = None

    if use_generator and combined_text and llm_provider is not None:
        try:
            gen = MethodologyGenerator(llm_provider, project_path=project_path or None)
            generated = _run_generator_sync(gen, combined_text, language=language)
            gen_method: Methodology = generated.methodology
            gen_reasons = (
                [generated.summary]
                if generated.summary
                else ["Generated from product context"]
            )
            topics = _build_topic_reasons(
                gen_method,
                match_reasons=gen_reasons,
                domain_text=combined_text,
                input_mode=input_mode,
            )
            alternatives = [
                _format_alternative(m, entry_by_name.get(m.name))
                for m in matches[:_MAX_ALTERNATIVES]
            ]
            return {
                "status": "ok",
                "source": "generated",
                "input_mode": input_mode,
                "product_description": desc,
                "repository_path": repo_raw,
                "repository_signals": repo_signals,
                "proposed_methodology": {
                    "name": gen_method.name,
                    "title": gen_method.name,
                    "description": gen_method.description,
                    "domain": gen_method.domain,
                    "industry": "",
                    "language": language or "en",
                    "score": 1.0,
                    "paid": False,
                    "price_usd": 0.0,
                    "reasons": gen_reasons,
                    "topics": topics,
                },
                "alternatives": alternatives,
                "requires_confirmation": True,
            }
        except MethodologyGenerationError as exc:
            generator_note = f"Generator fallback to catalog: {exc}"
    elif use_generator and llm_provider is None:
        generator_note = "No LLM provider configured; proposed best match from catalog."

    if not matches:
        return {
            "status": "error",
            "error": "No valid methodologies found in catalog.",
            "product_description": desc,
            "repository_path": repo_raw,
            "repository_signals": repo_signals,
            "requires_confirmation": True,
        }

    top_match = matches[0]
    top_entry = entry_by_name.get(top_match.name)
    try:
        loaded_methodology = mgr.load(top_match.name)
    except Exception as exc:  # noqa: BLE001
        return {
            "status": "error",
            "error": f"Failed to load proposed methodology '{top_match.name}': {exc}",
            "product_description": desc,
            "repository_path": repo_raw,
            "repository_signals": repo_signals,
            "requires_confirmation": True,
        }

    reasons = list(top_match.reasons)
    if generator_note:
        reasons.append(generator_note)

    topics = _build_topic_reasons(
        loaded_methodology,
        match_reasons=reasons,
        domain_text=combined_text,
        input_mode=input_mode,
    )

    alternatives = [
        _format_alternative(m, entry_by_name.get(m.name))
        for m in matches[1 : 1 + _MAX_ALTERNATIVES]
    ]

    return {
        "status": "ok",
        "source": "catalog",
        "input_mode": input_mode,
        "product_description": desc,
        "repository_path": repo_raw,
        "repository_signals": repo_signals,
        "proposed_methodology": {
            "name": top_match.name,
            "title": top_entry.title if top_entry else loaded_methodology.name,
            "description": loaded_methodology.description,
            "domain": loaded_methodology.domain,
            "industry": top_entry.industry if top_entry else "",
            "language": top_entry.language if top_entry else (language or "en"),
            "score": top_match.score,
            "paid": top_entry.paid if top_entry else False,
            "price_usd": top_entry.price_usd if top_entry else 0.0,
            "reasons": reasons,
            "topics": topics,
        },
        "alternatives": alternatives,
        "requires_confirmation": True,
    }


def _format_alternative(match: Match, entry: CatalogEntry | None) -> dict[str, Any]:
    return {
        "name": match.name,
        "title": entry.title if entry else match.name,
        "description": entry.description if entry else "",
        "domain": entry.domain if entry else "",
        "industry": entry.industry if entry else "",
        "score": match.score,
        "paid": entry.paid if entry else False,
        "price_usd": entry.price_usd if entry else 0.0,
        "reasons": list(match.reasons),
    }


@implements("WID-169", "WID-169.propose_start_methodology", read_only=True)
def propose_start_methodology_schema() -> dict[str, Any]:
    """Return MCP tool schema for ``propose_start_methodology``."""
    return {
        "name": "propose_start_methodology",
        "description": (
            "[Spec] Read-only start-time methodology selection wizard tool. "
            "Accepts a product description in words and/or a repository path, "
            "ranks installed methodologies (or generates one when requested), "
            "and returns the proposed methodology with reasons for its topics "
            "for human confirmation."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {
                    "type": "string",
                    "description": (
                        "Path to spec-editor project (directory with methodology.yaml)."
                    ),
                },
                "product_description": {
                    "type": "string",
                    "description": (
                        "Natural-language description of the product, domain, or goals."
                    ),
                },
                "repository_path": {
                    "type": "string",
                    "description": (
                        "Optional path to a repository directory to scan for domain signals."
                    ),
                },
                "language": {
                    "type": "string",
                    "description": "Preferred methodology language code (default: 'en').",
                },
                "use_generator": {
                    "type": "boolean",
                    "description": (
                        "When true and an LLM provider is configured, generate a custom "
                        "methodology proposal instead of only ranking the catalog."
                    ),
                },
            },
            "required": ["project_path"],
        },
    }


@implements("WID-169", "WID-169.propose_start_methodology", read_only=True)
def propose_start_methodology_tool(
    project_path: str = "",
    product_description: str = "",
    repository_path: str = "",
    language: str = "en",
    use_generator: bool = False,
    *,
    llm_provider: Any = None,
    **_extra: Any,
) -> dict[str, Any]:
    """Read-only MCP tool handler for ``propose_start_methodology``."""
    return propose_start_methodology(
        product_description=product_description,
        repository_path=repository_path,
        language=language,
        use_generator=bool(use_generator),
        project_path=project_path,
        llm_provider=llm_provider,
    )
