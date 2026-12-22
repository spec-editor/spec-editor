"""COM-333: the memory of error signatures — normalisation, match, upsert.

What this file pins, clause by clause of COM-333:

* the signature is computed from the normalised error text, the role and the
  phase, and from nothing else — two failures that differ only in task ids,
  paths, timestamps and numbers have one signature, and a different role or
  phase is a different signature;
* the record carries all three components, the action taken, the outcome of
  that action, the first and the last time the signature was seen and how many
  times it has been seen;
* a second appearance updates that record instead of creating a second one.


"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from src.journal.error_signatures import (
    ERROR_SIGNATURE_STATE_FILE,
    UNKNOWN_COMPONENT,
    ErrorSignatureMemory,
    SignatureOutcome,
    compute_signature,
    normalize_error_text,
    signature_components,
    signature_memory_file,
)
from src.tracing import implements_module

implements_module("COM-333")


ROLE = "coding"
PHASE = "delivery"

#: The same breakage seen twice: the run that hit it, the file it was reported
#: from, the moment and the counters are all that differ.
FIRST = (
    "2026-09-26T22:41:07.221Z task T-118 plan PLAN-COM-281-0001: "
    "account limit reached, retry after 3600 seconds "
    "(/Users/dmitry/Documents/Droid/spec-editor2/src/providers/claude.py:214)"
)
SECOND = (
    "2026-09-27T05:02:59.004Z task T-233 plan PLAN-COM-299-0007: "
    "account limit reached, retry after 1800 seconds "
    "(/srv/agents/spec-editor/src/providers/claude.py:377)"
)

#: A different breakage of the same role and phase.
OTHER = "registry element COM-333 is invalid: unknown aspect 'modules2'"


def memory(project: Path) -> ErrorSignatureMemory:
    return ErrorSignatureMemory(project)


def at(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 9, 27, hour, minute, tzinfo=UTC)


# ── Normalisation ──


class TestErrorSignatureNormalizeCutsTheVaryingParts:
    def test_error_signature_normalize_drops_ids_paths_time_and_numbers(self) -> None:
        normalized = normalize_error_text(FIRST)

        assert "t-118" not in normalized
        assert "plan-com-281-0001" not in normalized
        assert "2026-09-26" not in normalized
        assert "3600" not in normalized
        assert "/users/dmitry" not in normalized
        assert "account limit reached" in normalized

    def test_error_signature_normalize_is_stable_and_collapses_whitespace(self) -> None:
        wrapped = "account limit reached,\n   retry after 60 seconds"
        one_line = "account limit reached, retry after 5 seconds"

        assert normalize_error_text(wrapped) == normalize_error_text(one_line)
        assert normalize_error_text(FIRST) == normalize_error_text(FIRST)

    def test_error_signature_normalize_keeps_an_empty_text_empty(self) -> None:
        assert normalize_error_text("   \n  ") == ""


# ── The signature matches on the triple ──


class TestErrorSignatureMatchesOnTheTriple:
    def test_error_signature_match_two_occurrences_of_one_failure(self) -> None:
        assert compute_signature(FIRST, ROLE, PHASE) == compute_signature(
            SECOND, ROLE, PHASE
        )

    def test_error_signature_match_a_different_failure_is_a_different_one(self) -> None:
        assert compute_signature(FIRST, ROLE, PHASE) != compute_signature(
            OTHER, ROLE, PHASE
        )

    def test_error_signature_match_role_and_phase_are_part_of_it(self) -> None:
        base = compute_signature(FIRST, ROLE, PHASE)

        assert compute_signature(FIRST, "tester", PHASE) != base
        assert compute_signature(FIRST, ROLE, "deploy") != base

    def test_error_signature_match_absent_components_are_unknown(self) -> None:
        components = signature_components(FIRST, "", "  ")

        assert components.role == UNKNOWN_COMPONENT
        assert components.phase == UNKNOWN_COMPONENT
        assert components.signature == compute_signature(
            FIRST, UNKNOWN_COMPONENT, UNKNOWN_COMPONENT
        )


# ── The record, and the upsert ──


class TestErrorSignatureMemoryRecordUpsert:
    def test_error_signature_memory_record_carries_every_field_com333_asks_for(
        self, tmp_path: Path
    ) -> None:
        components = signature_components(FIRST, ROLE, PHASE)

        record = memory(tmp_path).record_occurrence(
            components,
            action="retry_after_env_fix",
            outcome=SignatureOutcome.RESOLVED,
            now=at(22, 41),
        )

        assert record.signature == components.signature
        assert record.error_text == components.error_text
        assert record.role == ROLE
        assert record.phase == PHASE
        assert record.action == "retry_after_env_fix"
        assert record.outcome is SignatureOutcome.RESOLVED
        assert record.first_seen == "2026-09-27T22:41:00.000Z"
        assert record.last_seen == record.first_seen
        assert record.occurrences == 1

    def test_error_signature_memory_record_upsert_updates_the_same_row(
        self, tmp_path: Path
    ) -> None:
        components = signature_components(FIRST, ROLE, PHASE)
        memory(tmp_path).record_occurrence(
            components, action="retry_stronger_rung", now=at(1)
        )

        # The same failure again — a different task, a different path, a
        # different clock: one signature, and therefore one record.
        again = memory(tmp_path).record_occurrence(
            signature_components(SECOND, ROLE, PHASE), now=at(3)
        )

        assert len(memory(tmp_path)) == 1
        assert again.signature == components.signature
        assert again.occurrences == 2
        assert again.first_seen == "2026-09-27T01:00:00.000Z"
        assert again.last_seen == "2026-09-27T03:00:00.000Z"
        # An appearance recorded without an action leaves the stored one alone.
        assert again.action == "retry_stronger_rung"

    def test_error_signature_memory_record_a_second_failure_is_a_second_row(
        self, tmp_path: Path
    ) -> None:
        store = memory(tmp_path)
        store.record_occurrence(signature_components(FIRST, ROLE, PHASE), now=at(1))
        store.record_occurrence(signature_components(OTHER, ROLE, PHASE), now=at(2))

        assert len(memory(tmp_path)) == 2

    def test_error_signature_memory_record_outcome_makes_the_action_known(
        self, tmp_path: Path
    ) -> None:
        components = signature_components(FIRST, ROLE, PHASE)
        store = memory(tmp_path)
        store.record_occurrence(
            components,
            action="retry_after_env_fix",
            outcome=SignatureOutcome.NOT_RESOLVED,
            action_pending=True,
            now=at(1),
        )

        assert store.get(components.signature).known_action is None  # type: ignore[union-attr]

        updated = store.record_outcome(components.signature, SignatureOutcome.RESOLVED)

        assert updated is not None
        assert updated.known_action == "retry_after_env_fix"
        # An outcome is learned about an appearance already counted.
        assert updated.occurrences == 1
        assert updated.last_seen == "2026-09-27T01:00:00.000Z"

    def test_error_signature_memory_record_an_action_that_failed_is_not_known(
        self, tmp_path: Path
    ) -> None:
        components = signature_components(FIRST, ROLE, PHASE)
        store = memory(tmp_path)
        store.record_occurrence(
            components,
            action="retry_after_env_fix",
            outcome=SignatureOutcome.RESOLVED,
            now=at(1),
        )

        failed_again = store.record_outcome(
            components.signature, SignatureOutcome.NOT_RESOLVED
        )

        assert failed_again is not None
        assert failed_again.known_action is None

    def test_error_signature_memory_record_survives_a_reread_of_the_file(
        self, tmp_path: Path
    ) -> None:
        components = signature_components(FIRST, ROLE, PHASE)
        memory(tmp_path).record_occurrence(
            components,
            action="retry_after_env_fix",
            outcome=SignatureOutcome.RESOLVED,
            now=at(1),
        )

        assert (tmp_path / ERROR_SIGNATURE_STATE_FILE).is_file()
        assert memory(tmp_path).find(SECOND, ROLE, PHASE) is not None

    def test_error_signature_memory_record_an_unreadable_file_is_an_empty_memory(
        self, tmp_path: Path
    ) -> None:
        path = tmp_path / ERROR_SIGNATURE_STATE_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not json", encoding="utf-8")

        assert len(memory(tmp_path)) == 0
        assert memory(tmp_path).find(FIRST, ROLE, PHASE) is None

    def test_error_signature_memory_record_file_comes_from_the_config(
        self, tmp_path: Path
    ) -> None:
        """The location is `delivery.environment_incident`'s, not a constant."""
        assert signature_memory_file(tmp_path) == ERROR_SIGNATURE_STATE_FILE

        (tmp_path / "local.yaml").write_text(
            "delivery:\n"
            "  environment_incident:\n"
            "    signature_memory_file: state/signatures.json\n",
            encoding="utf-8",
        )

        assert signature_memory_file(tmp_path) == Path("state/signatures.json")
        memory(tmp_path).record_occurrence(
            signature_components(FIRST, ROLE, PHASE), now=at(1)
        )
        assert (tmp_path / "state" / "signatures.json").is_file()
        assert not (tmp_path / ERROR_SIGNATURE_STATE_FILE).exists()
