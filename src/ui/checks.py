"""Deterministic UI checks shared by the MCP/UI config layer and the web UI.

Three pure functions, no I/O and no project dependencies (stdlib only), so the
MCP server, the config layer and tests can all import them cheaply:

- ``stand_url_self_reference`` —
  rendered by the frontend components module MOD-007) must never embed the
  spec-editor into itself, at any nesting depth.
- ``ui_language_consistency`` —
  screen, no pair of comparable controls labelled in different languages.
- ``loading_state_contract`` —
  transient state; past the waiting limit it becomes data, empty or a timeout
  error carrying the source name and the retry marker the UI's retry button
  needs.

All three are total functions: unknown or malformed input produces an explicit
``unknown``/fail-closed verdict instead of an exception, because the callers are
render paths that must still produce a finite state.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence, Sized
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urljoin, urlsplit

from src.tracing import implements, implements_module

implements_module(
    "REQ-054",
    "REQ-055",
    "CON-020",
    note="the stand panel (WID-065,; one interface language per; a loading indicator is a",
)


__all__ = [
    "DEFAULT_LOADING_LIMIT_SECONDS",
    "DEFAULT_LOADING_SOURCE",
    "LANGUAGE_EN",
    "LANGUAGE_MIXED",
    "LANGUAGE_RU",
    "LANGUAGE_UNKNOWN",
    "LOADING_STATE_DATA",
    "LOADING_STATE_EMPTY",
    "LOADING_STATE_LOADING",
    "LOADING_STATE_TIMEOUT_ERROR",
    "PENDING",
    "RETRY_MARKER",
    "STAND_URL_ATTRIBUTE",
    "VERDICT_EXTERNAL",
    "VERDICT_SELF",
    "VERDICT_UNKNOWN",
    "VIOLATION_COMPARABLE_CONTROLS",
    "VIOLATION_MIXED_SCREEN",
    "LanguageViolation",
    "LoadingState",
    "StandUrlVerdict",
    "label_language",
    "loading_state_contract",
    "stand_url_self_reference",
    "timeout_error_payload",
    "ui_language_consistency",
]


# =============================================================================
# (a) Stand URL self-reference — REQ-054
# =============================================================================

#: Name of the HOST-* attribute the panel tells the user to fix.
STAND_URL_ATTRIBUTE = "base_url"

VERDICT_SELF = "self"
VERDICT_EXTERNAL = "external"
VERDICT_UNKNOWN = "unknown"

_EMBEDDABLE_SCHEMES = ("http", "https")
_DEFAULT_PORTS = {"http": "80", "https": "443"}

#: Markup/metadata fingerprints of the spec-editor interface itself. A fetched
#: document carrying any of them is the app, whatever its address claims.
SPEC_EDITOR_DOCUMENT_MARKERS = (
    "data-spec-id",
    "spec-editor",
    "spec editor",
    "__spec_editor__",
)

_DOCUMENT_TEXT_KEYS = ("markup", "html", "body", "text", "content")
_DOCUMENT_FRAME_KEYS = ("frames", "children", "nested", "iframes")


@dataclass(frozen=True)
class StandUrlVerdict:
    """Outcome of comparing an HOST-* stand address with the running app.

    ``reason`` is the explanatory text of the placeholder, ``attribute`` the
    HOST-* attribute the user has to fix, ``depth`` the nesting level at which a
    self-reference was found (0 = the configured address itself).
    """

    verdict: str
    reason: str
    attribute: str = STAND_URL_ATTRIBUTE
    checked_url: str | None = None
    depth: int = 0

    @property
    def embeddable(self) -> bool:
        """Only a proven-external address may be put into the iframe."""
        return self.verdict == VERDICT_EXTERNAL

    def payload(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict,
            "reason": self.reason,
            "attribute": self.attribute,
            "checked_url": self.checked_url,
            "depth": self.depth,
            "embeddable": self.embeddable,
        }


@implements("REQ-054")
def stand_url_self_reference(
    env_url: Any,
    app_url: Any,
    fetched_document: Any = None,
) -> StandUrlVerdict:
    """Decide whether a stand address points back at the spec-editor itself.



    Returns ``self`` when the configured address matches the running app by
    origin **and** route, or when the fetched document (or any document nested
    inside it, at any depth) is the spec-editor interface; ``external`` when the
    address is a usable http(s) address elsewhere; ``unknown`` when there is
    nothing to compare — an empty address, a non-embeddable scheme, or a
    relative address with no app address to resolve it against. Only
    ``external`` is embeddable, so ``unknown`` also renders the placeholder.
    """
    raw_env = env_url.strip() if isinstance(env_url, str) else ""
    raw_app = app_url.strip() if isinstance(app_url, str) else ""
    doc_hit = _document_self_reference(fetched_document, depth=0)

    if not raw_env:
        if doc_hit is not None:
            return StandUrlVerdict(
                verdict=VERDICT_SELF,
                reason=doc_hit[1],
                checked_url=None,
                depth=doc_hit[0],
            )
        return StandUrlVerdict(
            verdict=VERDICT_UNKNOWN,
            reason=f"\u0410\u0434\u0440\u0435\u0441 \u0441\u0442\u0435\u043d\u0434\u0430 \u043d\u0435 \u0437\u0430\u0434\u0430\u043d: \u0430\u0442\u0440\u0438\u0431\u0443\u0442 {STAND_URL_ATTRIBUTE} \u043f\u0443\u0441\u0442.",
            checked_url=None,
        )

    resolved = _resolve(raw_env, raw_app)
    if resolved is None:
        if doc_hit is not None:
            return StandUrlVerdict(
                verdict=VERDICT_SELF,
                reason=doc_hit[1],
                checked_url=raw_env,
                depth=doc_hit[0],
            )
        return StandUrlVerdict(
            verdict=VERDICT_UNKNOWN,
            reason=(
                f"\u041f\u0440\u043e\u0432\u0435\u0440\u0435\u043d\u043d\u044b\u0439 \u0430\u0434\u0440\u0435\u0441 {raw_env!r} \u043d\u0435 \u0440\u0430\u0437\u043e\u0431\u0440\u0430\u043d \u043a\u0430\u043a http(s)-\u0430\u0434\u0440\u0435\u0441, "
                f"\u043f\u043e\u044d\u0442\u043e\u043c\u0443 \u0432\u0441\u0442\u0440\u0430\u0438\u0432\u0430\u043d\u0438\u0435 \u043d\u0435 \u0432\u044b\u043f\u043e\u043b\u043d\u044f\u0435\u0442\u0441\u044f; "
                f"\u0438\u0441\u043f\u0440\u0430\u0432\u044c\u0442\u0435 \u0430\u0442\u0440\u0438\u0431\u0443\u0442 {STAND_URL_ATTRIBUTE} \u043e\u043a\u0440\u0443\u0436\u0435\u043d\u0438\u044f."
            ),
            checked_url=raw_env,
        )

    app_parts = _url_parts(raw_app) if raw_app else None
    if (
        app_parts is not None
        and _same_origin(resolved, app_parts)
        and _same_route(resolved, app_parts)
    ):
        return StandUrlVerdict(
            verdict=VERDICT_SELF,
            reason=(
                f"\u041f\u0440\u043e\u0432\u0435\u0440\u0435\u043d\u043d\u044b\u0439 \u0430\u0434\u0440\u0435\u0441 {resolved.url} \u0441\u043e\u0432\u043f\u0430\u0434\u0430\u0435\u0442 \u0441 \u0430\u0434\u0440\u0435\u0441\u043e\u043c \u0441\u0430\u043c\u043e\u0433\u043e "
                f"spec-editor \u043f\u043e origin \u0438 \u043c\u0430\u0440\u0448\u0440\u0443\u0442\u0443 — \u0432\u0441\u0442\u0440\u043e\u0435\u043d \u0431\u044b\u043b \u0431\u044b \u0441\u0430\u043c \u0440\u0435\u0434\u0430\u043a\u0442\u043e\u0440. "
                f"\u0418\u0441\u043f\u0440\u0430\u0432\u044c\u0442\u0435 \u0430\u0442\u0440\u0438\u0431\u0443\u0442 {STAND_URL_ATTRIBUTE} \u043e\u043a\u0440\u0443\u0436\u0435\u043d\u0438\u044f."
            ),
            checked_url=resolved.url,
        )

    if doc_hit is not None:
        depth, _ = doc_hit
        where = (
            "\u0437\u0430\u0433\u0440\u0443\u0436\u0435\u043d\u043d\u044b\u0439 \u0434\u043e\u043a\u0443\u043c\u0435\u043d\u0442"
            if depth == 0
            else f"\u0434\u043e\u043a\u0443\u043c\u0435\u043d\u0442 \u043d\u0430 {depth}-\u043c \u0443\u0440\u043e\u0432\u043d\u0435 \u0432\u043b\u043e\u0436\u0435\u043d\u043d\u043e\u0441\u0442\u0438 \u0432\u0441\u0442\u0440\u043e\u0435\u043d\u043d\u044b\u0445 \u0440\u0430\u043c\u043e\u043a"
        )
        return StandUrlVerdict(
            verdict=VERDICT_SELF,
            reason=(
                f"\u041f\u0440\u043e\u0432\u0435\u0440\u0435\u043d\u043d\u044b\u0439 \u0430\u0434\u0440\u0435\u0441 {resolved.url} \u043e\u0442\u0434\u0430\u0451\u0442 \u0438\u043d\u0442\u0435\u0440\u0444\u0435\u0439\u0441 spec-editor: "
                f"{where} \u043e\u043a\u0430\u0437\u0430\u043b\u0441\u044f \u0441\u0430\u043c\u0438\u043c \u043f\u0440\u0438\u043b\u043e\u0436\u0435\u043d\u0438\u0435\u043c. "
                f"\u0418\u0441\u043f\u0440\u0430\u0432\u044c\u0442\u0435 \u0430\u0442\u0440\u0438\u0431\u0443\u0442 {STAND_URL_ATTRIBUTE} \u043e\u043a\u0440\u0443\u0436\u0435\u043d\u0438\u044f."
            ),
            checked_url=resolved.url,
            depth=depth,
        )

    return StandUrlVerdict(
        verdict=VERDICT_EXTERNAL,
        reason=f"\u041f\u0440\u043e\u0432\u0435\u0440\u0435\u043d\u043d\u044b\u0439 \u0430\u0434\u0440\u0435\u0441 {resolved.url} \u0432\u0435\u0434\u0451\u0442 \u043d\u0430 \u0441\u0442\u0435\u043d\u0434 \u043f\u0440\u043e\u0434\u0443\u043a\u0442\u0430.",
        checked_url=resolved.url,
    )


@dataclass(frozen=True)
class _UrlParts:
    url: str
    scheme: str
    host: str
    port: str
    route: str


def _url_parts(raw: str) -> _UrlParts | None:
    """Split an absolute http(s) address into origin + normalized route."""
    try:
        split = urlsplit(raw)
    except ValueError:
        return None
    scheme = split.scheme.lower()
    if scheme not in _EMBEDDABLE_SCHEMES or not split.hostname:
        return None
    port = str(split.port) if split.port else _DEFAULT_PORTS[scheme]
    return _UrlParts(
        url=raw,
        scheme=scheme,
        host=split.hostname.lower(),
        port=port,
        route=_route(split.path),
    )


def _resolve(raw_env: str, raw_app: str) -> _UrlParts | None:
    """Parse the env address, resolving a relative one against the app address."""
    direct = _url_parts(raw_env)
    if direct is not None:
        return direct
    if not raw_app or urlsplit(raw_env).scheme:
        # An explicit non-http(s) scheme (``about:``, ``javascript:``, …) is
        # never resolved against the app address — it is simply not embeddable.
        return None
    joined = urljoin(raw_app, raw_env)
    return _url_parts(joined)


def _route(path: str) -> str:
    """Normalize a URL path: leading slash, no duplicate or trailing slashes."""
    segments = [seg for seg in path.split("/") if seg]
    return "/" + "/".join(segments) if segments else "/"


def _same_origin(a: _UrlParts, b: _UrlParts) -> bool:
    return (a.scheme, a.host, a.port) == (b.scheme, b.host, b.port)


def _same_route(env: _UrlParts, app: _UrlParts) -> bool:
    """The env route is the app's own route, or lives underneath it.

    The app route is taken as-is: an app served at ``/`` only collides with
    ``/`` itself, so a genuine stand hosted on the same origin under another
    path stays embeddable — a document that turns out to be the app anyway is
    still caught by the fetched-document check.
    """
    if env.route == app.route:
        return True
    if app.route == "/":
        return False
    return env.route.startswith(app.route + "/")


def _document_self_reference(document: Any, depth: int) -> tuple[int, str] | None:
    """Find the shallowest depth at which a document is the spec-editor.

    Walks nested frames, so an embedded stand that loads the app through its own
    iframe is rejected too (REQ-054: no self-embedding at any nesting depth).
    Returns ``(depth, reason)`` or ``None``.
    """
    if document is None:
        return None

    if isinstance(document, str):
        if _has_spec_editor_marker(document):
            return depth, _document_reason(depth)
        return None

    if isinstance(document, Mapping):
        haystack = [document.get(key) for key in ("title", "url", *_DOCUMENT_TEXT_KEYS)]
        markers = document.get("markers")
        if isinstance(markers, str):
            haystack.append(markers)
        elif isinstance(markers, Iterable):
            haystack.extend(markers)
        if any(isinstance(v, str) and _has_spec_editor_marker(v) for v in haystack):
            return depth, _document_reason(depth)
        if document.get("is_spec_editor") is True:
            return depth, _document_reason(depth)
        for key in _DOCUMENT_FRAME_KEYS:
            hit = _frames_self_reference(document.get(key), depth + 1)
            if hit is not None:
                return hit
        return None

    if isinstance(document, Sequence):
        return _frames_self_reference(document, depth)

    return None


def _frames_self_reference(frames: Any, depth: int) -> tuple[int, str] | None:
    if frames is None or isinstance(frames, str) or not isinstance(frames, Iterable):
        return None
    for frame in frames:
        hit = _document_self_reference(frame, depth)
        if hit is not None:
            return hit
    return None


def _has_spec_editor_marker(text: str) -> bool:
    lowered = text.lower()
    return any(marker in lowered for marker in SPEC_EDITOR_DOCUMENT_MARKERS)


def _document_reason(depth: int) -> str:
    if depth == 0:
        return (
            "\u0417\u0430\u0433\u0440\u0443\u0436\u0435\u043d\u043d\u044b\u0439 \u0434\u043e\u043a\u0443\u043c\u0435\u043d\u0442 \u043e\u043a\u0430\u0437\u0430\u043b\u0441\u044f \u0438\u043d\u0442\u0435\u0440\u0444\u0435\u0439\u0441\u043e\u043c spec-editor. "
            f"\u0418\u0441\u043f\u0440\u0430\u0432\u044c\u0442\u0435 \u0430\u0442\u0440\u0438\u0431\u0443\u0442 {STAND_URL_ATTRIBUTE} \u043e\u043a\u0440\u0443\u0436\u0435\u043d\u0438\u044f."
        )
    return (
        f"\u0418\u043d\u0442\u0435\u0440\u0444\u0435\u0439\u0441 spec-editor \u043d\u0430\u0439\u0434\u0435\u043d \u043d\u0430 {depth}-\u043c \u0443\u0440\u043e\u0432\u043d\u0435 \u0432\u043b\u043e\u0436\u0435\u043d\u043d\u043e\u0441\u0442\u0438 "
        f"\u0432\u0441\u0442\u0440\u043e\u0435\u043d\u043d\u044b\u0445 \u0440\u0430\u043c\u043e\u043a. \u0418\u0441\u043f\u0440\u0430\u0432\u044c\u0442\u0435 \u0430\u0442\u0440\u0438\u0431\u0443\u0442 {STAND_URL_ATTRIBUTE} \u043e\u043a\u0440\u0443\u0436\u0435\u043d\u0438\u044f."
    )


# =============================================================================
# (b) Interface language consistency — REQ-055
# =============================================================================

LANGUAGE_RU = "ru"
LANGUAGE_EN = "en"
LANGUAGE_MIXED = "mixed"
LANGUAGE_UNKNOWN = "unknown"

VIOLATION_MIXED_SCREEN = "mixed_screen"
VIOLATION_COMPARABLE_CONTROLS = "comparable_controls"

_LABEL_TEXT_KEYS = ("label", "text", "title", "caption")
_LABEL_CONTROL_KEYS = ("control", "id", "name", "key")
_LABEL_MEANING_KEYS = ("meaning", "comparable", "role", "action")


@dataclass(frozen=True)
class LanguageViolation:
    """One violation of the single-interface-language rule."""

    kind: str
    screens: tuple[str, ...]
    languages: tuple[str, ...]
    labels: tuple[str, ...]
    message: str
    meaning: str | None = None

    def payload(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "screens": list(self.screens),
            "languages": list(self.languages),
            "labels": list(self.labels),
            "meaning": self.meaning,
            "message": self.message,
        }


@dataclass(frozen=True)
class _Label:
    screen: str
    control: str | None
    text: str
    meaning: str | None
    languages: tuple[str, ...] = field(default_factory=tuple)


@implements("REQ-055")
def ui_language_consistency(labels_by_screen: Any) -> list[LanguageViolation]:
    """Report interface-language violations over the web UI's label sources.



    ``labels_by_screen`` maps a screen name to its labels; a label is a plain
    string, a ``control -> label`` mapping, or a mapping with ``label``/``text``
    plus an optional ``control`` and ``meaning``. Two violations are reported:
    mixed languages within one screen (including a single label that mixes
    them), and two controls of comparable meaning labelled in different
    languages, wherever they live. Labels with no detectable language
    (punctuation, numbers, acronyms) are ignored rather than guessed at.

    The result is sorted, so callers get the same list for the same input.
    """
    labels = _normalize_labels(labels_by_screen)
    violations: list[LanguageViolation] = []

    by_screen: dict[str, list[_Label]] = {}
    for label in labels:
        by_screen.setdefault(label.screen, []).append(label)

    for screen, screen_labels in by_screen.items():
        languages = sorted({lang for lab in screen_labels for lang in lab.languages})
        if len(languages) > 1:
            offenders = tuple(lab.text for lab in screen_labels if lab.languages)
            violations.append(
                LanguageViolation(
                    kind=VIOLATION_MIXED_SCREEN,
                    screens=(screen,),
                    languages=tuple(languages),
                    labels=offenders,
                    message=(
                        f"\u042d\u043a\u0440\u0430\u043d {screen}: \u043f\u043e\u0434\u043f\u0438\u0441\u0438 \u0432\u044b\u043f\u043e\u043b\u043d\u0435\u043d\u044b \u043d\u0430 \u0440\u0430\u0437\u043d\u044b\u0445 \u044f\u0437\u044b\u043a\u0430\u0445 "
                        f"({', '.join(languages)}) — \u0438\u043d\u0442\u0435\u0440\u0444\u0435\u0439\u0441 \u0434\u043e\u043b\u0436\u0435\u043d \u0431\u044b\u0442\u044c \u043e\u0434\u043d\u043e\u044f\u0437\u044b\u0447\u043d\u044b\u043c."
                    ),
                )
            )

    by_meaning: dict[str, list[_Label]] = {}
    for label in labels:
        if label.meaning:
            by_meaning.setdefault(label.meaning, []).append(label)

    for meaning, group in by_meaning.items():
        languages = sorted({lang for lab in group for lang in lab.languages})
        if len(languages) > 1:
            violations.append(
                LanguageViolation(
                    kind=VIOLATION_COMPARABLE_CONTROLS,
                    screens=tuple(sorted({lab.screen for lab in group})),
                    languages=tuple(languages),
                    labels=tuple(lab.text for lab in group if lab.languages),
                    message=(
                        f"\u0421\u043e\u043f\u043e\u0441\u0442\u0430\u0432\u0438\u043c\u044b\u0435 \u044d\u043b\u0435\u043c\u0435\u043d\u0442\u044b «{meaning}» \u043f\u043e\u0434\u043f\u0438\u0441\u0430\u043d\u044b \u043d\u0430 \u0440\u0430\u0437\u043d\u044b\u0445 \u044f\u0437\u044b\u043a\u0430\u0445 "
                        f"({', '.join(languages)})."
                    ),
                    meaning=meaning,
                )
            )

    violations.sort(key=lambda v: (v.kind, v.screens, v.meaning or "", v.labels))
    return violations


def _normalize_labels(labels_by_screen: Any) -> list[_Label]:
    if not isinstance(labels_by_screen, Mapping):
        return []
    labels: list[_Label] = []
    for screen, raw_labels in labels_by_screen.items():
        screen_name = str(screen)
        if isinstance(raw_labels, Mapping):
            items: Iterable[Any] = [
                {"control": key, "label": value} for key, value in raw_labels.items()
            ]
        elif isinstance(raw_labels, str) or not isinstance(raw_labels, Iterable):
            continue
        else:
            items = raw_labels
        for item in items:
            label = _normalize_label(screen_name, item)
            if label is not None:
                labels.append(label)
    return labels


def _normalize_label(screen: str, item: Any) -> _Label | None:
    control: str | None = None
    meaning: str | None = None
    if isinstance(item, str):
        text = item
    elif isinstance(item, Mapping):
        text_value = next(
            (item[key] for key in _LABEL_TEXT_KEYS if isinstance(item.get(key), str)),
            None,
        )
        if text_value is None:
            return None
        text = text_value
        control = next(
            (
                str(item[key])
                for key in _LABEL_CONTROL_KEYS
                if item.get(key) is not None
            ),
            None,
        )
        meaning = next(
            (
                str(item[key])
                for key in _LABEL_MEANING_KEYS
                if item.get(key) is not None
            ),
            None,
        )
    else:
        return None

    if meaning is None and control is not None:
        meaning = control
    if meaning is not None:
        meaning = meaning.strip().lower() or None

    language = label_language(text)
    if language == LANGUAGE_MIXED:
        languages: tuple[str, ...] = (LANGUAGE_EN, LANGUAGE_RU)
    elif language == LANGUAGE_UNKNOWN:
        languages = ()
    else:
        languages = (language,)
    return _Label(
        screen=screen, control=control, text=text, meaning=meaning, languages=languages
    )


def label_language(text: Any) -> str:
    """Classify a label as ``ru``, ``en``, ``mixed`` or ``unknown``.

    Script-based and therefore deterministic. Tokens that carry no language —
    digits, identifiers such as ``REQ-054`` and all-uppercase latin acronyms
    (``URL``, ``MCP``) — are ignored, so a Russian label mentioning one is not
    reported as mixed.
    """
    if not isinstance(text, str):
        return LANGUAGE_UNKNOWN
    found: set[str] = set()
    for token in _tokenize(text):
        language = _token_language(token)
        if language != LANGUAGE_UNKNOWN:
            found.add(language)
    if found == {LANGUAGE_RU, LANGUAGE_EN}:
        return LANGUAGE_MIXED
    if found:
        return next(iter(found))
    return LANGUAGE_UNKNOWN


def _tokenize(text: str) -> list[str]:
    tokens: list[str] = []
    current: list[str] = []
    for char in text:
        if char.isalnum():
            current.append(char)
        elif current:
            tokens.append("".join(current))
            current = []
    if current:
        tokens.append("".join(current))
    return tokens


def _token_language(token: str) -> str:
    if any(char.isdigit() for char in token):
        return LANGUAGE_UNKNOWN
    cyrillic = sum(1 for char in token if _is_cyrillic(char))
    latin = sum(1 for char in token if _is_latin(char))
    if cyrillic and not latin:
        return LANGUAGE_RU
    if latin and not cyrillic:
        # An all-caps latin token inside a label is an acronym or a product
        # name, not a translation of the label.
        return LANGUAGE_UNKNOWN if token.isupper() and len(token) > 1 else LANGUAGE_EN
    return LANGUAGE_UNKNOWN


def _is_cyrillic(char: str) -> bool:
    return "\u0400" <= char <= "\u04ff"


def _is_latin(char: str) -> bool:
    return ("a" <= char <= "z") or ("A" <= char <= "Z")


# =============================================================================
# (c) Finite loading state — CON-020
# =============================================================================

LOADING_STATE_LOADING = "loading"
LOADING_STATE_DATA = "data"
LOADING_STATE_EMPTY = "empty"
LOADING_STATE_TIMEOUT_ERROR = "timeout_error"

DEFAULT_LOADING_LIMIT_SECONDS = 10.0
DEFAULT_LOADING_SOURCE = "\u0438\u0441\u0442\u043e\u0447\u043d\u0438\u043a \u0434\u0430\u043d\u043d\u044b\u0445"

#: Marker the UI keys its retry button on; the payload carries it so the button
#: can be rendered from the payload alone.
RETRY_MARKER = "retry"


class _Pending:
    """Sentinel: the request has not produced a result yet."""

    __slots__ = ()

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return "PENDING"


PENDING = _Pending()


@dataclass(frozen=True)
class LoadingState:
    """A finite state for a panel, tab or list that showed a loading indicator."""

    state: str
    source: str | None = None
    retry: bool = False
    reason: str = ""
    elapsed_seconds: float | None = None

    @property
    def is_final(self) -> bool:
        return self.state != LOADING_STATE_LOADING

    def payload(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "state": self.state,
            "source": self.source,
            "reason": self.reason,
            "elapsed_seconds": self.elapsed_seconds,
        }
        if self.retry:
            data["retry"] = True
            data["retry_marker"] = RETRY_MARKER
        return data


@implements("CON-020")
def timeout_error_payload(
    source: Any = None,
    *,
    reason: str = "",
    elapsed_seconds: float | None = None,
) -> dict[str, Any]:
    """The timeout payload the UI renders its retry button from."""
    return _timeout_state(
        source, reason=reason, elapsed_seconds=elapsed_seconds
    ).payload()


@implements("CON-020")
def loading_state_contract(
    started_at: Any,
    now: Any,
    limit_seconds: Any = DEFAULT_LOADING_LIMIT_SECONDS,
    *,
    result: Any = PENDING,
    source: Any = None,
) -> LoadingState:
    """Resolve a loading indicator into ``data``, ``empty`` or ``timeout_error``.



    ``started_at``/``now`` are either both ``datetime`` (naive ones are read as
    UTC) or both numbers of seconds. ``result`` stays ``PENDING`` while the
    source has not answered; anything else resolves to ``empty`` (``None`` or an
    empty collection) or ``data``.

    ``loading`` is returned only while the request is still inside the waiting
    limit. Past the limit — and whenever the elapsed time cannot be computed at
    all, which is exactly the endless-indicator case — the result is a
    ``timeout_error`` naming the source and carrying the retry marker, so no
    panel, tab or list can stay in an endless loading indicator.
    """
    elapsed = _elapsed_seconds(started_at, now)
    limit = _limit_seconds(limit_seconds)

    if not isinstance(result, _Pending):
        if _is_empty_result(result):
            return LoadingState(
                state=LOADING_STATE_EMPTY,
                source=_source_name(source),
                reason=f"{_source_name(source)} \u043d\u0435 \u0432\u0435\u0440\u043d\u0443\u043b \u043d\u0438 \u043e\u0434\u043d\u043e\u0439 \u0437\u0430\u043f\u0438\u0441\u0438.",
                elapsed_seconds=elapsed,
            )
        return LoadingState(
            state=LOADING_STATE_DATA,
            source=_source_name(source),
            elapsed_seconds=elapsed,
        )

    if elapsed is None:
        return _timeout_state(
            source,
            reason=(
                f"\u0412\u0440\u0435\u043c\u044f \u0437\u0430\u0433\u0440\u0443\u0437\u043a\u0438 \u0438\u0437 \u0438\u0441\u0442\u043e\u0447\u043d\u0438\u043a\u0430 «{_source_name(source)}» \u043d\u0435\u0438\u0437\u0432\u0435\u0441\u0442\u043d\u043e, "
                "\u0438\u043d\u0434\u0438\u043a\u0430\u0442\u043e\u0440 \u0437\u0430\u0433\u0440\u0443\u0437\u043a\u0438 \u043e\u0441\u0442\u0430\u043d\u043e\u0432\u043b\u0435\u043d."
            ),
            elapsed_seconds=None,
        )

    if limit is None or elapsed >= limit:
        shown = limit if limit is not None else DEFAULT_LOADING_LIMIT_SECONDS
        return _timeout_state(
            source,
            reason=(
                f"\u0418\u0441\u0442\u043e\u0447\u043d\u0438\u043a «{_source_name(source)}» \u043d\u0435 \u043e\u0442\u0432\u0435\u0442\u0438\u043b "
                f"\u0437\u0430 {_format_seconds(shown)} \u0441."
            ),
            elapsed_seconds=elapsed,
        )

    return LoadingState(
        state=LOADING_STATE_LOADING,
        source=_source_name(source),
        elapsed_seconds=elapsed,
    )


def _timeout_state(
    source: Any,
    *,
    reason: str,
    elapsed_seconds: float | None,
) -> LoadingState:
    name = _source_name(source)
    return LoadingState(
        state=LOADING_STATE_TIMEOUT_ERROR,
        source=name,
        retry=True,
        reason=reason
        or f"\u0418\u0441\u0442\u043e\u0447\u043d\u0438\u043a «{name}» \u043d\u0435 \u043e\u0442\u0432\u0435\u0442\u0438\u043b \u0432\u043e\u0432\u0440\u0435\u043c\u044f.",
        elapsed_seconds=elapsed_seconds,
    )


def _source_name(source: Any) -> str:
    if isinstance(source, str) and source.strip():
        return source.strip()
    return DEFAULT_LOADING_SOURCE


def _is_empty_result(result: Any) -> bool:
    if result is None:
        return True
    if isinstance(result, Sized):
        return len(result) == 0
    return False


def _limit_seconds(limit_seconds: Any) -> float | None:
    """The effective limit; ``None`` means "unknown", i.e. fail closed."""
    if limit_seconds is None:
        return DEFAULT_LOADING_LIMIT_SECONDS
    value = _as_number(limit_seconds)
    if value is None or value != value:  # non-numeric or NaN
        return None
    return max(value, 0.0)


def _elapsed_seconds(started_at: Any, now: Any) -> float | None:
    """Seconds between the two moments, or ``None`` if they are not comparable."""
    if isinstance(started_at, datetime) and isinstance(now, datetime):
        delta = (_as_utc(now) - _as_utc(started_at)).total_seconds()
        return max(delta, 0.0)
    start = _as_number(started_at)
    end = _as_number(now)
    if start is None or end is None or start != start or end != end:
        return None
    return max(end - start, 0.0)


def _as_utc(moment: datetime) -> datetime:
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def _as_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _format_seconds(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else str(value)
