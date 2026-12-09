"""Normalization, fingerprint matching and the denylist store (COM-103)."""

from __future__ import annotations

from data.rejected_adaptations import (
    FINGERPRINT_LENGTH,
    AdaptationCandidate,
    AdaptationKind,
    RejectedAdaptation,
    RejectedAdaptationStore,
    RejectionReason,
    fingerprint,
    is_same_edit,
    normalize_text,
)

RULE = "Validate output against the required format/schema before finishing."


def _candidate(text: str = RULE, **overrides: str) -> AdaptationCandidate:
    fields: dict[str, str] = {
        "kind": AdaptationKind.LEARNED_RULE,
        "target": "analyst",
        "text": text,
    }
    fields.update(overrides)
    return AdaptationCandidate(**fields)


# ── normalization ──


def test_normalization_drops_case_and_collapses_whitespace() -> None:
    assert normalize_text("  Validate   the\n OUTPUT  ") == "validate the output"


def test_normalization_drops_a_leading_list_marker() -> None:
    for bullet in ("- ", "* ", "+ ", "1. ", "2) ", "• "):
        assert normalize_text(f"{bullet}{RULE}") == normalize_text(RULE)


def test_normalization_drops_the_soul_origin_and_score_annotation() -> None:
    rendered = f"- {RULE} (origin=output_format_error, score=2)"

    assert normalize_text(rendered) == normalize_text(RULE)


def test_normalization_folds_typographic_punctuation_and_trailing_stops() -> None:
    assert normalize_text("Re-read the “brief”—twice!") == normalize_text(
        'Re-read the "brief"-twice'
    )


def test_normalization_keeps_edits_that_say_different_things_apart() -> None:
    assert normalize_text("Validate the output.") != normalize_text(
        "Do not validate the output."
    )
    assert normalize_text("Read the brief") != normalize_text("Read the log")


# ── fingerprints ──


def test_fingerprint_is_a_stable_truncated_hex_digest() -> None:
    once = fingerprint(RULE)

    assert once == fingerprint(RULE)
    assert len(once) == FINGERPRINT_LENGTH
    assert all(char in "0123456789abcdef" for char in once)


def test_fingerprint_is_shared_by_texts_that_normalize_the_same() -> None:
    assert fingerprint(f"- {RULE} (origin=phrase_no_idea, score=2)") == fingerprint(
        RULE.upper()
    )


def test_fingerprint_differs_for_different_edits() -> None:
    assert fingerprint(RULE) != fingerprint("Ask a question before improvising.")


def test_entry_derives_its_fingerprint_even_when_a_stale_one_is_loaded() -> None:
    entry = RejectedAdaptation(
        kind=AdaptationKind.LEARNED_RULE,
        target="analyst",
        text=RULE,
        fingerprint="deadbeefdeadbeef",
        reason=RejectionReason.REJECTED,
    )

    assert entry.fingerprint == fingerprint(RULE)


# ── matching ──


def test_candidate_matches_the_same_edit_written_differently() -> None:
    entry = RejectedAdaptationStore().reject(_candidate())

    assert is_same_edit(_candidate(f"  - {RULE.upper()} (origin=x, score=2)\n"), entry)


def test_candidate_does_not_match_another_target_or_kind() -> None:
    entry = RejectedAdaptationStore().reject(_candidate())

    assert not is_same_edit(_candidate(target="tester"), entry)
    assert not is_same_edit(_candidate(kind=AdaptationKind.SKILL_EDIT), entry)


def test_store_finds_the_denied_candidate_and_lets_a_new_one_through() -> None:
    store = RejectedAdaptationStore()
    store.reject(_candidate(), soul_version="v3", task_class="analyst/m/new")

    denied = store.find(_candidate(f"- {RULE} (origin=output_format_error, score=2)"))

    assert denied is not None
    assert denied.reason == RejectionReason.REJECTED
    assert denied.soul_version == "v3"
    assert store.is_denied(_candidate())
    assert not store.is_denied(_candidate("Ask a question before improvising."))


def test_rolled_back_change_is_denied_too() -> None:
    store = RejectedAdaptationStore()
    store.roll_back(
        _candidate(kind=AdaptationKind.SKILL_EDIT, target="python"), skill_version="v2"
    )

    denied = store.find(_candidate(kind=AdaptationKind.SKILL_EDIT, target="python"))

    assert denied is not None
    assert denied.reason == RejectionReason.ROLLED_BACK
    assert denied.skill_version == "v2"


# ── the store ──


def test_recording_the_same_edit_twice_keeps_one_entry_with_the_newer_reason() -> None:
    store = RejectedAdaptationStore()
    store.reject(_candidate(), recorded_at="2026-09-24T10:00:00.000Z")
    store.roll_back(_candidate(f"- {RULE}"), recorded_at="2026-09-24T12:00:00.000Z")

    assert len(store) == 1
    entry = store.entries()[0]
    assert entry.reason == RejectionReason.ROLLED_BACK
    assert entry.recorded_at == "2026-09-24T10:00:00.000Z"


def test_entries_can_be_narrowed_to_what_one_reflection_needs() -> None:
    store = RejectedAdaptationStore()
    store.reject(_candidate())
    store.reject(_candidate("Ask a question before improvising."))
    store.reject(_candidate(kind=AdaptationKind.SKILL_EDIT, target="python"))
    store.reject(_candidate(target="tester"))

    for_analyst = store.entries(kind=AdaptationKind.LEARNED_RULE, target="analyst")

    assert len(store.entries()) == 4
    assert {entry.text for entry in for_analyst} == {
        RULE,
        "Ask a question before improvising.",
    }


def test_store_round_trips_through_its_jsonl_file(tmp_path) -> None:
    path = tmp_path / "rejected_adaptations.jsonl"
    store = RejectedAdaptationStore(path)
    store.reject(_candidate(), soul_version="v3", source="replay-7")
    store.roll_back(_candidate(kind=AdaptationKind.SKILL_EDIT, target="python"))

    reloaded = RejectedAdaptationStore(path)

    assert [entry.model_dump() for entry in reloaded] == [
        entry.model_dump() for entry in store
    ]
    assert reloaded.is_denied(_candidate())
