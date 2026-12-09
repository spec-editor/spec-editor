"""Catalog selection for ``spec-editor init`` (contract 6.5b).

Owner decision 9 (``Product/v1-design-and-plan.md`` line 768): a whole
methodology is chosen or generated only at ``init``, with human
confirmation — never at runtime. This module supplies the deterministic
half of that (catalog listing + ranking); generation is
``src.config.methodology_gen`` (6.5c).

No LLM call happens here — :func:`select_methodology` is a pure function
of a catalog description and a domain-text string (word overlap against
each entry's ``domain``/``tags``/``description``), so the same input always
ranks the same way and a caller (``spec-editor init``, tests) never has to
guess why a methodology was suggested.
"""

from __future__ import annotations

import os
import re

from pydantic import BaseModel, Field

from src.config.languages import SUPPORTED_LANGUAGES
from src.config.methodology import MethodologyManager, load_methodology
from src.tracing import implements

_WORD_RE = re.compile(r"[A-Za-z0-9']+")

#: The catalog name ``select_methodology`` falls back to for an empty/blank
#: domain description — matches ``MethodologyManager.get_default()``.
DEFAULT_NAME = "waterfall"


class CatalogEntry(BaseModel):
    """One installed methodology, as offered to ``init``'s domain selector.

    ``name`` is the catalog key (the file stem — pass it to
    ``MethodologyManager.load()``/``find()``), distinct from ``title``
    (the methodology's own declared ``name:``, which can differ — e.g. both
    ``waterfall`` and ``waterfall-ru`` declare ``name: waterfall``).
    """

    name: str
    title: str
    description: str = ""
    domain: str = ""
    tags: list[str] = Field(default_factory=list)
    language: str = "en"
    label: str = ""
    roles_count: int = 0
    aspects: list[str] = Field(default_factory=list)
    error: str | None = Field(
        default=None,
        description=(
            "Set (instead of the fields above) when this catalog entry "
            "failed to load — describe_catalog() never raises, so a "
            "broken template still shows up in the listing rather than "
            "silently vanishing."
        ),
    )


_LANGUAGES = SUPPORTED_LANGUAGES


def _language_of(stem: str, tags: list[str]) -> str:
    """Language code of a version: the language tag, else English."""
    for tag in tags:
        if tag in _LANGUAGES:
            return tag
    return "en"


@implements("COM-1313", note="one row per (name, language) version, each")
def list_methodology_versions(manager: MethodologyManager) -> list[CatalogEntry]:
    """
    with a distinct ``label`` (English name plus language)."""
    return describe_catalog(manager)


@implements("COM-1313", note="load the file of the chosen (name, language).")
def load_methodology_version(manager: MethodologyManager, name: str, language: str):
    """"""
    for entry in describe_catalog(manager):
        if entry.error is None and entry.title == name and entry.language == language:
            return manager.load(entry.name)
    raise FileNotFoundError(f"Methodology '{name}' in language '{language}' not found")


@implements("COM-1313", note="language code of the locale (``ru_RU.UTF-8`` ->")
def locale_language(locale_name: str | None = None) -> str:
    """
    ``ru``); English when the locale is unset or has no bundled version."""
    if locale_name is None:
        import locale

        locale_name = locale.getlocale()[0] or os.environ.get("LANG", "")
    code = re.split(r"[_.@-]", locale_name or "")[0].lower()
    return code if code in _LANGUAGES else "en"


@implements("COM-1313", note="file stem of the version of ``stem``'s")
def version_stem(entries: list[CatalogEntry], stem: str, language: str) -> str:
    """
    methodology in ``language``; ``stem`` itself when that language has none."""
    base = next((e for e in entries if e.name == stem and e.error is None), None)
    if base is None:
        return stem
    for entry in entries:
        if (
            entry.error is None
            and entry.title == base.title
            and entry.language == language
        ):
            return entry.name
    return stem


def describe_catalog(manager: MethodologyManager) -> list[CatalogEntry]:
    """Describe every installed methodology (``manager.list_available()``),
    without letting one broken template's load error break the listing —
    see :attr:`CatalogEntry.error`.
    """
    entries: list[CatalogEntry] = []
    for name in manager.list_available():
        path = manager.find(name)
        if path is None:
            entries.append(CatalogEntry(name=name, title=name, error="not found"))
            continue
        try:
            method = load_methodology(path)
        except Exception as exc:  # noqa: BLE001 — a broken template must not crash the catalog
            entries.append(CatalogEntry(name=name, title=name, error=str(exc)))
            continue
        lang = _language_of(name, method.tags)
        entries.append(
            CatalogEntry(
                name=name,
                title=method.name,
                description=method.description,
                domain=method.domain,
                tags=list(method.tags),
                language=lang,
                label=f"{method.name} ({lang})",
                roles_count=len(method.roles),
                aspects=[aspect.name for aspect in method.aspects],
            )
        )
    return entries


class Match(BaseModel):
    """One catalog entry's rank against a domain-text query."""

    name: str
    score: float
    reasons: list[str] = Field(default_factory=list)


def _words(text: str) -> set[str]:
    return {w.lower() for w in _WORD_RE.findall(text or "") if len(w) > 1}


#: Per-field weights for the overlap-count score below. `domain` and
#: `tags` are short, curated, language-neutral vocabulary (the methodology
#: author's own classification); `description` is free prose that may be
#: written in any language and of any length. A plain overlap COUNT
#: (rather than a Jaccard ratio over a combined bag of words) is used
#: deliberately — the contract allows either, and a ratio's denominator
#: would otherwise be skewed by description length/language (e.g. a
#: non-English description contributes ~0 matches to an English query
#: not because it's a worse match, but because :data:`_WORD_RE` only
#: tokenizes ASCII words — a shorter/foreign-language haystack would then
#: win purely from a smaller union, not genuine relevance).
_DOMAIN_WEIGHT = 3
_TAG_WEIGHT = 2
_DESCRIPTION_WEIGHT = 1


def select_methodology(entries: list[CatalogEntry], domain_text: str) -> list[Match]:
    """Rank `entries` against `domain_text`, best match first.

    Deterministic: a weighted word-overlap COUNT between the lowercased
    `domain_text` and each entry's own ``domain`` (weight
    :data:`_DOMAIN_WEIGHT`), ``tags`` (:data:`_TAG_WEIGHT`), and
    ``description`` (:data:`_DESCRIPTION_WEIGHT`) — same inputs always
    produce the same ranking/scores. Ties (including "everything scored
    0") keep the catalog's own order (``sorted`` is stable, and the
    comparison key is score alone).

    An empty/whitespace-only `domain_text` is a special case (an unwilling
    or undecided user during `init`, in a blank answer): every entry
    scores ``0.0`` and the catalog's :data:`DEFAULT_NAME` entry
    (``waterfall``, when present) is moved to the front with reason
    ``"default"`` — this is "as before" for ``spec-editor init``'s prior
    no-question default.
    """
    text = (domain_text or "").strip()

    if not text:
        ordered = sorted(entries, key=lambda e: e.name != DEFAULT_NAME)
        return [
            Match(
                name=e.name,
                score=0.0,
                reasons=["default"] if e.name == DEFAULT_NAME else [],
            )
            for e in ordered
        ]

    query = _words(text)
    results: list[Match] = []
    for entry in entries:
        domain_words = _words(entry.domain)
        tag_words: set[str] = set()
        for tag in entry.tags:
            tag_words |= _words(tag)
        desc_words = _words(entry.description)

        domain_hit = query & domain_words
        tag_hit = query & tag_words
        desc_hit = query & desc_words

        score = (
            _DOMAIN_WEIGHT * len(domain_hit)
            + _TAG_WEIGHT * len(tag_hit)
            + _DESCRIPTION_WEIGHT * len(desc_hit)
        )

        reasons: list[str] = []
        if domain_hit:
            reasons.append(f"domain '{entry.domain}' matches: {sorted(domain_hit)}")
        if tag_hit:
            reasons.append(f"tags match: {sorted(tag_hit)}")
        if desc_hit:
            reasons.append(f"description matches: {sorted(desc_hit)}")
        if not reasons:
            reasons.append("no word overlap")

        results.append(Match(name=entry.name, score=float(score), reasons=reasons))

    # Stable sort on score alone preserves catalog order for ties (Python's
    # sort is guaranteed stable), so no separate tie-break key is needed.
    return sorted(results, key=lambda m: -m.score)
