"""The required skill vector of a task (COM-107): derivation and determinism."""

from __future__ import annotations

import pytest

from src.delegation.required_vector import (
    DEFAULT_REQUIRED_VECTOR_CONFIG,
    EvidenceKind,
    KeywordRule,
    MatchRule,
    RequiredSkillVector,
    RequiredVectorConfig,
    SkillLexicon,
    TaskProfile,
    compute_required_vector,
)
from src.tracing import verifies

LEXICON = SkillLexicon(
    keywords=(
        KeywordRule(
            skill="testing",
            keywords=("\u0442\u0435\u0441\u0442", "pytest", "unit test"),
        ),
        KeywordRule(
            skill="python", keywords=("python", "\u043c\u043e\u0434\u0443\u043b\u044c")
        ),
        KeywordRule(skill="frontend", keywords=("ui", "react")),
        KeywordRule(
            skill="security_review",
            keywords=(
                "\u043a\u0430\u0440\u0430\u043d\u0442\u0438\u043d",
                "security scan",
            ),
        ),
    ),
    modules=(
        MatchRule(key="MOD-015", skills=("python", "role_composition")),
        MatchRule(key="MOD-013", skills=("skill_catalog",)),
    ),
    domains=(
        MatchRule(key="delivery", skills=("delivery_engine",)),
        MatchRule(key="frontend", skills=("frontend",)),
    ),
)


def _vector(
    task: TaskProfile,
    config: RequiredVectorConfig = DEFAULT_REQUIRED_VECTOR_CONFIG,
) -> RequiredSkillVector:
    return compute_required_vector(task, lexicon=LEXICON, config=config)


# ── a typical task ─────────────────────────────────────────────────────


def test_vector_is_derived_from_all_three_sources() -> None:
    task = TaskProfile(
        id="T-1",
        acceptance_criteria=(
            "\u041d\u043e\u0432\u044b\u0439 \u043c\u043e\u0434\u0443\u043b\u044c \u043f\u043e\u043a\u0440\u044b\u0442 unit test",
        ),
        modules=("MOD-015",),
        domain="delivery",
    )

    vector = _vector(task)

    assert set(vector.skills) == {
        "testing",  # criterion: "unit test"
        "python",  # criterion: "module", and MOD-015
        "role_composition",  # MOD-015
        "delivery_engine",  # domain
    }
    assert vector.unmatched_modules == ()
    assert vector.unmatched_domain == ""


def test_weights_are_normalised_to_one() -> None:
    task = TaskProfile(
        acceptance_criteria=("\u0442\u0435\u0441\u0442\u044b \u043d\u0430 python",),
        modules=("MOD-013",),
        domain="frontend",
    )

    vector = _vector(task)

    assert vector.total_weight == pytest.approx(1.0)
    assert all(entry.weight > 0.0 for entry in vector.entries)


def test_entries_are_ordered_by_weight_then_by_skill_id() -> None:
    task = TaskProfile(
        acceptance_criteria=(
            "\u0442\u0435\u0441\u0442 \u043f\u0435\u0440\u0432\u044b\u0439",
            "\u0432\u0442\u043e\u0440\u043e\u0439 \u0442\u0435\u0441\u0442",
            "ui \u044d\u043a\u0440\u0430\u043d",
        ),
        modules=("MOD-013",),
    )

    vector = _vector(task)
    weights = [entry.weight for entry in vector.entries]

    # testing fired on two criteria, frontend on one, skill_catalog is a module
    assert vector.skills[0] == "testing"
    assert weights == sorted(weights, reverse=True)
    assert vector.weight("testing") > vector.weight("frontend")
    assert vector.weight("frontend") > vector.weight("skill_catalog")


def test_acceptance_criteria_outweigh_modules_and_domain() -> None:
    task = TaskProfile(
        acceptance_criteria=(
            "\u043a\u0430\u0440\u0430\u043d\u0442\u0438\u043d \u043d\u0430\u0432\u044b\u043a\u0430",
        ),
        modules=("MOD-013",),
        domain="delivery",
    )

    vector = _vector(task)

    assert vector.weight("security_review") > vector.weight("skill_catalog")
    assert vector.weight("skill_catalog") > vector.weight("delivery_engine")


# ── the schema ─────────────────────────────────────────────────────────


def test_every_entry_carries_the_evidence_it_was_built_from() -> None:
    task = TaskProfile(
        acceptance_criteria=(
            "\u041d\u043e\u0432\u044b\u0439 \u043c\u043e\u0434\u0443\u043b\u044c",
        ),
        modules=("MOD-015",),
    )

    vector = _vector(task)
    python = next(entry for entry in vector.entries if entry.skill == "python")
    kinds = [item.kind for item in python.evidence]

    assert kinds == [EvidenceKind.ACCEPTANCE_CRITERION, EvidenceKind.MODULE]
    assert [item.source for item in python.evidence] == [
        "\u041d\u043e\u0432\u044b\u0439 \u043c\u043e\u0434\u0443\u043b\u044c",
        "MOD-015",
    ]
    assert python.raw_weight == pytest.approx(
        DEFAULT_REQUIRED_VECTOR_CONFIG.acceptance_weight
        + DEFAULT_REQUIRED_VECTOR_CONFIG.module_weight
    )


def test_skill_ids_are_canonical_and_lookup_follows() -> None:
    lexicon = SkillLexicon(
        keywords=(KeywordRule(skill="E2E Testing", keywords=("playwright",)),)
    )

    vector = compute_required_vector(
        TaskProfile(
            acceptance_criteria=(
                "\u0421\u043a\u0440\u0438\u043d\u0448\u043e\u0442 \u0447\u0435\u0440\u0435\u0437 Playwright",
            )
        ),
        lexicon=lexicon,
    )

    assert vector.skills == ("e2e_testing",)
    assert "E2E Testing" in vector
    assert vector.weight("e2e-testing") == pytest.approx(1.0)


def test_vector_converts_to_the_unweighted_vector_of_com_108() -> None:
    task = TaskProfile(
        acceptance_criteria=("\u0442\u0435\u0441\u0442",), modules=("MOD-013",)
    )

    skill_vector = _vector(task).as_skill_vector()

    assert set(skill_vector.skills) == {"testing", "skill_catalog"}
    assert skill_vector.size == 2


def test_weights_follow_the_configured_ratio() -> None:
    task = TaskProfile(
        acceptance_criteria=("\u0442\u0435\u0441\u0442",), domain="delivery"
    )
    config = RequiredVectorConfig(acceptance_weight=1.0, domain_weight=1.0)

    vector = _vector(task, config)

    assert vector.weight("testing") == pytest.approx(0.5)
    assert vector.weight("delivery_engine") == pytest.approx(0.5)


# ── determinism ────────────────────────────────────────────────────────


def test_the_same_task_always_gives_the_same_vector() -> None:
    task = TaskProfile(
        acceptance_criteria=(
            "\u0442\u0435\u0441\u0442 \u043d\u0430 python",
            "ui \u044d\u043a\u0440\u0430\u043d",
            "\u043a\u0430\u0440\u0430\u043d\u0442\u0438\u043d",
        ),
        modules=("MOD-015", "MOD-013"),
        domain="delivery",
    )

    assert _vector(task) == _vector(task)


def test_the_order_of_the_evidence_does_not_change_the_weights() -> None:
    straight = TaskProfile(
        acceptance_criteria=(
            "\u0442\u0435\u0441\u0442",
            "ui \u044d\u043a\u0440\u0430\u043d",
            "\u043a\u0430\u0440\u0430\u043d\u0442\u0438\u043d",
        ),
        modules=("MOD-015", "MOD-013"),
        domain="delivery",
    )
    reversed_ = TaskProfile(
        acceptance_criteria=(
            "\u043a\u0430\u0440\u0430\u043d\u0442\u0438\u043d",
            "ui \u044d\u043a\u0440\u0430\u043d",
            "\u0442\u0435\u0441\u0442",
        ),
        modules=("MOD-013", "MOD-015"),
        domain="delivery",
    )

    first, second = _vector(straight), _vector(reversed_)

    assert [(e.skill, e.weight) for e in first.entries] == [
        (e.skill, e.weight) for e in second.entries
    ]


def test_a_rule_fires_once_per_criterion_however_often_it_matches() -> None:
    once = TaskProfile(acceptance_criteria=("\u0442\u0435\u0441\u0442",))
    thrice = TaskProfile(
        acceptance_criteria=(
            "\u0442\u0435\u0441\u0442, \u0435\u0449\u0451 \u0442\u0435\u0441\u0442 \u0438 pytest",
        )
    )

    assert _vector(once).weight("testing") == _vector(thrice).weight("testing")
    assert len(_vector(thrice).entries[0].evidence) == 1


def test_repeated_criteria_and_modules_are_collapsed() -> None:
    task = TaskProfile(
        acceptance_criteria=(
            "\u0442\u0435\u0441\u0442",
            " \u0442\u0435\u0441\u0442 ",
            "\u0442\u0435\u0441\u0442",
        ),
        modules=("MOD-013", "MOD-013"),
    )

    vector = _vector(task)
    testing = next(entry for entry in vector.entries if entry.skill == "testing")

    assert len(testing.evidence) == 1
    assert vector.weight("skill_catalog") == pytest.approx(
        DEFAULT_REQUIRED_VECTOR_CONFIG.module_weight
        / (
            DEFAULT_REQUIRED_VECTOR_CONFIG.module_weight
            + DEFAULT_REQUIRED_VECTOR_CONFIG.acceptance_weight
        )
    )


def test_a_multi_word_keyword_needs_a_contiguous_run() -> None:
    lexicon = SkillLexicon(
        keywords=(KeywordRule(skill="testing", keywords=("unit test",)),)
    )

    hit = compute_required_vector(
        TaskProfile(
            acceptance_criteria=(
                "\u043d\u0430\u043f\u0438\u0441\u0430\u043d unit test",
            )
        ),
        lexicon=lexicon,
    )
    miss = compute_required_vector(
        TaskProfile(acceptance_criteria=("unit of the test plan",)), lexicon=lexicon
    )

    assert hit.skills == ("testing",)
    assert miss.is_empty


# ── gaps of the lexicon ────────────────────────────────────────────────


def test_unmatched_modules_and_domain_are_reported_not_guessed() -> None:
    task = TaskProfile(
        acceptance_criteria=("\u0442\u0435\u0441\u0442",),
        modules=("MOD-015", "MOD-999"),
        domain="hardware",
    )

    vector = _vector(task)

    assert vector.unmatched_modules == ("MOD-999",)
    assert vector.unmatched_domain == "hardware"
    assert "mod_999" not in vector
    assert "hardware" not in vector


def test_a_task_without_readable_evidence_gives_an_empty_vector() -> None:
    vector = _vector(
        TaskProfile(
            acceptance_criteria=(
                "\u043d\u0438\u0447\u0435\u0433\u043e \u0437\u043d\u0430\u043a\u043e\u043c\u043e\u0433\u043e",
            )
        )
    )

    assert vector.is_empty
    assert vector.skills == ()
    assert vector.total_weight == 0.0
    assert vector.weight("testing") == 0.0
    assert vector.as_skill_vector().size == 0


def test_rules_refuse_to_exist_without_what_they_match() -> None:
    with pytest.raises(ValueError):
        KeywordRule(skill="   ", keywords=("\u0442\u0435\u0441\u0442",))
    with pytest.raises(ValueError):
        MatchRule(key="  ", skills=("testing",))
    with pytest.raises(ValueError):
        KeywordRule(skill="testing", keywords=("\u0442\u0435\u0441\u0442",), weight=0.0)


@verifies("COM-107")
def test_skill_choice_journal(tmp_path) -> None:
    """"""
    import json

    from src.delegation import AgentsTree, RoleCandidate, select_role
    from src.delegation.skill_choice_journal import (
        SKILL_CHOICE_KIND,
        journal_skill_choice,
    )
    from src.journal.store import export_jsonl

    vector = _vector(TaskProfile(acceptance_criteria=("pytest",), modules=("MOD-015",)))
    tree = AgentsTree.of(RoleCandidate.declared("coder", vector.skills))
    selection = select_role(vector, tree, task="T-1")

    journal_skill_choice(tmp_path, selection, vector)

    events = [
        json.loads(line)
        for path in export_jsonl(tmp_path)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    events = [item for item in events if item["kind"] == SKILL_CHOICE_KIND]
    assert len(events) == 1
    payload = events[0]["payload"]
    assert payload["task"] == "T-1"
    assert [entry["skill"] for entry in payload["required_vector"]] == list(
        vector.skills
    )
    assert payload["chosen_skills"] == list(vector.skills)
    assert payload["added_skills"] == []
    assert payload["score"]["coverage"] == 1.0
