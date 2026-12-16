"""Structural parity of translated prompt and methodology files with English."""

from __future__ import annotations

import re
import string
from pathlib import Path
from typing import Any

import yaml

from src.config._data_path import data_path
from src.tracing import implements, implements_module

implements_module(
    "COM-1545",
    "COM-1544",
    "COM-2321",
    "COM-1548",
    note="(prompt key set and placeholders match en.yaml); (structure and values of translated methodology files); (shared language-version difference paths); (size band and structure counts of translated prompts)",
)


SUPPORTED_LANGUAGES = ("en", "es", "pt", "fr", "de", "ru", "tr", "id", "zh", "ko")

_ID_FIELDS = ("name", "id")


def _load(path: Path) -> Any:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def key_paths(data: Any, prefix: str = "") -> set[str]:
    """Every nested mapping key as a dotted path."""
    paths: set[str] = set()
    if isinstance(data, dict):
        for key, value in data.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            paths.add(path)
            paths |= key_paths(value, path)
    return paths


def placeholders(text: str) -> list[str]:
    """Sorted format fields of a template, e.g. ``{round_num}`` -> ``round_num``."""
    try:
        parsed = list(string.Formatter().parse(text))
    except ValueError:
        return ["<unparseable>"]
    return sorted(
        f"{name}{'!' + conv if conv else ''}{':' + spec if spec else ''}"
        for _, name, spec, conv in parsed
        if name is not None
    )


def _templates(data: Any, prefix: str = "") -> dict[str, str]:
    out: dict[str, str] = {}
    if isinstance(data, dict):
        for key, value in data.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            out.update(_templates(value, path))
    elif isinstance(data, str):
        out[prefix] = data
    return out


def prompt_differences(en_path: Path, lang_path: Path) -> list[str]:
    """Differences of a translated prompt file against en.yaml (empty = parity)."""
    en = _load(en_path) or {}
    other = _load(lang_path) or {}
    diffs = [f"missing key {k}" for k in sorted(key_paths(en) - key_paths(other))]
    diffs += [f"extra key {k}" for k in sorted(key_paths(other) - key_paths(en))]
    en_t, other_t = _templates(en), _templates(other)
    for key in sorted(en_t.keys() & other_t.keys()):
        want, got = placeholders(en_t[key]), placeholders(other_t[key])
        if want != got:
            diffs.append(f"placeholders of {key}: expected {want}, got {got}")
    return diffs


def verify_prompt_parity(prompts_dir: Path, language: str) -> list[str]:
    """COM-1545: key set and placeholders of ``<language>.yaml`` against en.yaml."""
    require_supported(language)
    path = prompts_dir / f"{language}.yaml"
    if not path.is_file():
        return [f"{language}: {path.name} is missing"]
    return [
        f"{language}: {d}" for d in prompt_differences(prompts_dir / "en.yaml", path)
    ]


# Character count of a translation relative to the English template, in percent.
SIZE_BANDS = {
    **dict.fromkeys(("de", "es", "fr", "pt", "tr", "id", "ru"), (80, 130)),
    "zh": (35, 70),
    "ko": (35, 70),
}

_NUMBERED = re.compile(r"^\s*\d+[.)]\s", re.M)
_BULLET = re.compile(r"^\s*[-*\u2022]\s", re.M)
_SECTION = re.compile(r"^#{1,6}\s", re.M)


def structure_counts(text: str) -> dict[str, int]:
    """Numbered rules, bullet items, sections and paragraphs of a template."""
    return {
        "numbered rules": len(_NUMBERED.findall(text)),
        "bullet items": len(_BULLET.findall(text)),
        "sections": len(_SECTION.findall(text)),
        "paragraphs": len([p for p in re.split(r"\n\s*\n", text) if p.strip()]),
    }


def verify_prompt_completeness(prompts_dir: Path, language: str) -> list[str]:
    """COM-1548: size band and structure counts of every template against en.yaml.

    Each violation names the language, the template key and the measured value.
    """
    require_supported(language)
    if language == "en":
        return []
    path = prompts_dir / f"{language}.yaml"
    if not path.is_file():
        return [f"{language}: {path.name} is missing"]
    en_t = _templates(_load(prompts_dir / "en.yaml") or {})
    other_t = _templates(_load(path) or {})
    low, high = SIZE_BANDS[language]
    out: list[str] = []
    for key in sorted(en_t.keys() & other_t.keys()):
        if not en_t[key]:
            continue
        pct = 100 * len(other_t[key]) / len(en_t[key])
        if not low <= pct <= high:
            out.append(f"{language}: {key}: size {pct:.0f}% outside {low}-{high}%")
        want, got = structure_counts(en_t[key]), structure_counts(other_t[key])
        for what in want:
            if want[what] != got[what]:
                out.append(
                    f"{language}: {key}: {what} {got[what]}, expected {want[what]}"
                )
    return out


# Human text: the only methodology fields a translation may change.
HUMAN_TEXT_FIELDS = frozenset({"title", "description", "label", "when_absent"})


def skeleton(data: Any, key: str = "") -> Any:
    """Structure with values; human text fields are masked, list items keyed by id/name."""
    if isinstance(data, dict):
        return {str(k): skeleton(v, str(k)) for k, v in data.items()}
    if isinstance(data, list):
        if data and all(isinstance(i, dict) for i in data):
            return {
                str(next((i[f] for f in _ID_FIELDS if f in i), idx)): skeleton(i)
                for idx, i in enumerate(data)
            }
        if key == "tags":  # the language code is the one tag a translation adds
            data = [t for t in data if t not in SUPPORTED_LANGUAGES]
        return [skeleton(i, key) for i in data]
    return "<text>" if key in HUMAN_TEXT_FIELDS else data


@implements("COM-1544", note="report every differing value, including list items.")
def _diff_skeleton(want: Any, got: Any, prefix: str = "") -> list[str]:
    """"""
    if isinstance(want, dict) and isinstance(got, dict):
        diffs: list[str] = []
        for key in sorted(want.keys() | got.keys()):
            path = f"{prefix}.{key}" if prefix else key
            if key not in got:
                diffs.append(f"missing {path}")
            elif key not in want:
                diffs.append(f"extra {path}")
            else:
                diffs += _diff_skeleton(want[key], got[key], path)
        return diffs
    if isinstance(want, list) and isinstance(got, list):
        diffs = []
        for index in range(max(len(want), len(got))):
            path = f"{prefix}[{index}]"
            if index >= len(got):
                diffs.append(f"missing {path}")
            elif index >= len(want):
                diffs.append(f"extra {path}")
            else:
                diffs += _diff_skeleton(want[index], got[index], path)
        return diffs
    if isinstance(want, dict) != isinstance(got, dict):
        return [f"shape differs at {prefix}"]
    if type(want) is not type(got) or want != got:
        return [f"value differs at {prefix}: expected {want!r}, got {got!r}"]
    return []


def _resolve_text_target(root: Any, dotted_path: str) -> tuple[bool, bool]:
    """Check whether ``dotted_path`` resolves to a dict containing its leaf key.

    Returns ``(parent_found, leaf_present)``.
    """
    parts = dotted_path.split(".")
    leaf = parts[-1]
    current = root
    for segment in parts[:-1]:
        if isinstance(current, dict):
            if segment not in current:
                return False, False
            current = current[segment]
        elif isinstance(current, list):
            match = None
            for item in current:
                if isinstance(item, dict) and (
                    item.get("name") == segment or item.get("id") == segment
                ):
                    match = item
                    break
            if match is None:
                return False, False
            current = match
        else:
            return False, False
    if isinstance(current, dict):
        return True, leaf in current
    return False, False


def _language_layer_differences(
    en_path: Path, en_data: Any, layer_data: dict[str, Any]
) -> list[str]:
    """Validate a path-keyed language text layer against the English base."""
    from src.config.methodology import merge_language_layer

    if not isinstance(en_data, dict):
        return ["shape differs at root"]

    diffs: list[str] = []
    base_ref = layer_data.get("base")
    if isinstance(base_ref, str) and base_ref.strip() not in (
        en_path.name,
        en_path.stem,
    ):
        diffs.append(
            f"value differs at base: expected {en_path.name!r}, got {base_ref!r}"
        )

    if "texts" in layer_data:
        for extra_key in sorted(set(layer_data) - {"base", "language", "texts"}):
            diffs.append(f"extra {extra_key}")
        raw_texts = layer_data["texts"]
        if not isinstance(raw_texts, dict):
            diffs.append("shape differs at texts")
            return diffs
        texts = raw_texts
    else:
        texts = {k: v for k, v in layer_data.items() if k not in ("base", "language")}

    for path_key in sorted(texts, key=str):
        text_val = texts[path_key]
        if text_val is None:
            continue
        if not isinstance(path_key, str) or not path_key.strip():
            diffs.append(f"invalid text path {path_key!r}")
            continue
        leaf = path_key.rsplit(".", 1)[-1]
        if leaf not in HUMAN_TEXT_FIELDS:
            diffs.append(f"non-text field at {path_key}")
            continue
        if not isinstance(text_val, str):
            diffs.append(f"non-string text at {path_key}")
            continue
        parent_found, leaf_present = _resolve_text_target(en_data, path_key)
        if not parent_found or not leaf_present:
            diffs.append(f"extra {path_key}")

    if not diffs:
        merged = merge_language_layer(en_data, layer_data)
        if "tags" not in en_data and isinstance(merged.get("tags"), list):
            if all(t in SUPPORTED_LANGUAGES for t in merged["tags"]):
                merged.pop("tags")
        diffs += _diff_skeleton(skeleton(en_data), skeleton(merged))

    return diffs


@implements("COM-1544", "COM-2321", "COM-3043")
def methodology_differences(en_path: Path, lang_path: Path) -> list[str]:
    """Differences of a translated methodology file against English.

    Compares structure and values (source_aspects, target_aspects, cardinality,
    types, flags); only human text fields are excluded. Path-keyed language
    text layers are validated against the English base and merged before
    structural comparison. One entry per path.
    """
    from src.config.methodology import _is_language_layer

    en_data = _load(en_path)
    lang_data = _load(lang_path)
    if _is_language_layer(lang_data):
        return _language_layer_differences(en_path, en_data, lang_data)
    return _diff_skeleton(skeleton(en_data), skeleton(lang_data))


def methodology_file(language: str) -> str:
    return "waterfall.yaml" if language == "en" else f"waterfall-{language}.yaml"


def require_supported(language: str) -> str:
    """Return the code, or refuse an unsupported one."""
    if language not in SUPPORTED_LANGUAGES:
        raise ValueError(
            f"Unsupported language '{language}'; supported: "
            f"{', '.join(SUPPORTED_LANGUAGES)}"
        )
    return language


_DRIFT_CACHE: dict[tuple[str, str], tuple[tuple[int, int], list[str]]] = {}


def _cached_differences(kind: str, en_path: Path, lang_path: Path) -> list[str]:
    """Differences of one language copy, re-read only when a file's mtime changed."""
    stamp = (en_path.stat().st_mtime_ns, lang_path.stat().st_mtime_ns)
    key = (str(en_path), str(lang_path))
    hit = _DRIFT_CACHE.get(key)
    if hit is not None and hit[0] == stamp:
        return hit[1]
    compare = methodology_differences if kind == "methodology" else prompt_differences
    try:
        diffs = compare(en_path, lang_path)
    except (OSError, yaml.YAMLError) as exc:
        diffs = [f"unreadable: {exc}"]
    _DRIFT_CACHE[key] = (stamp, diffs)
    return diffs


@implements("COM-2321.report_translation_drift")
def report_translation_drift(*folders: Path) -> list[str]:
    """Warnings for every difference between language versions in ``folders``.

    A methodology ``<name>.yaml`` is compared with each ``<name>-<lang>.yaml``
    next to it; a prompt folder's ``en.yaml`` with each ``<lang>.yaml``. The
    result per file pair is cached by modification time.


    """
    warnings: list[str] = []
    seen: set[Path] = set()
    for folder in folders:
        folder = Path(folder).resolve()
        if folder in seen or not folder.is_dir():
            continue
        seen.add(folder)
        en_prompts = folder / "en.yaml"
        for path in sorted(folder.glob("*.yaml")):
            stem = path.stem
            if stem in SUPPORTED_LANGUAGES and stem != "en" and en_prompts.is_file():
                pair = ("prompt", en_prompts, path)
            else:
                base, _, lang = stem.rpartition("-")
                if lang == "en" or lang not in SUPPORTED_LANGUAGES or not base:
                    continue
                english = folder / f"{base}.yaml"
                if base.startswith("_") or not english.is_file():
                    continue
                pair = ("methodology", english, path)
            warnings += [
                f"translation_drift: {path}: {d}" for d in _cached_differences(*pair)
            ]
    return warnings


@implements("COM-2321.report_translation_drift")
def translation_drift_warnings(*user_folders: str | Path) -> list[str]:
    """Drift of the bundled catalog and prompts plus user methodology folders."""
    bundled = [data_path("methodologies"), data_path("prompts")]
    return report_translation_drift(*bundled, *map(Path, user_folders))
