"""Tests for src/diff/compute.py — diff_versions (Phase 6.1d)."""

from __future__ import annotations

from src.diff.compute import diff_versions
from src.storage.parser import ParseSchema


def _md(
    element_id: str,
    title: str,
    status: str = "draft",
    body: str = "",
    extra: str = "",
) -> str:
    return (
        f"---\n"
        f"aspect: modules\n"
        f"element_type: module\n"
        f"id: {element_id}\n"
        f"title: {title}\n"
        f"status: {status}\n"
        f"{extra}"
        f"---\n"
        f"{body}"
    )


class TestCreatedAndDeleted:
    def test_created_action_inferred_when_before_is_none(self) -> None:
        after = _md("MOD-001", "Foo", body="Hello world")
        delta = diff_versions(None, after)
        assert delta.action == "created"
        assert delta.id == "MOD-001"
        assert delta.title == "Foo"
        assert delta.before_hash is None

    def test_deleted_action_inferred_when_after_is_none(self) -> None:
        before = _md("MOD-001", "Foo", body="Hello world")
        delta = diff_versions(before, None)
        assert delta.action == "deleted"
        assert delta.id == "MOD-001"

    def test_explicit_action_overrides_inference(self) -> None:
        before = _md("MOD-001", "Foo")
        after = _md("MOD-001", "Foo")
        delta = diff_versions(before, after, action="merged")
        assert delta.action == "merged"

    def test_both_none_is_unknown(self) -> None:
        delta = diff_versions(None, None, element_id="MOD-001")
        assert delta.action == "unknown"
        assert delta.id == "MOD-001"


class TestCoreFieldChanges:
    def test_status_change_is_recorded(self) -> None:
        before = _md("MOD-001", "Foo", status="draft")
        after = _md("MOD-001", "Foo", status="reviewed")
        delta = diff_versions(before, after)
        assert delta.fields_changed["status"].before == "draft"
        assert delta.fields_changed["status"].after == "reviewed"
        assert "title" not in delta.fields_changed

    def test_no_changes_yields_empty_fields_changed(self) -> None:
        before = _md("MOD-001", "Foo", status="draft")
        after = _md("MOD-001", "Foo", status="draft")
        delta = diff_versions(before, after)
        assert delta.fields_changed == {}


class TestAttributeAndRelationshipDelta:
    """The core DoD case (table 6.1d): one changed attribute + one added
    relationship => exactly those two records, and an empty content_diff."""

    def test_one_attribute_change_and_one_relationship_added(self) -> None:
        schema = ParseSchema(
            relationship_types=frozenset({"depends_on"}),
            attributes_by_type={("modules", "module"): frozenset({"responsibility"})},
        )
        before = _md(
            "MOD-001",
            "Foo",
            extra="responsibility: old value\n",
            body="Same body text",
        )
        after = _md(
            "MOD-001",
            "Foo",
            extra=(
                "responsibility: new value\n"
                "relationships:\n"
                "  depends_on:\n"
                "    - role: depends_on\n"
                "      target: MOD-002\n"
            ),
            body="Same body text",
        )

        delta = diff_versions(before, after, schema, include_content=True)

        assert delta.fields_changed == {}
        assert set(delta.attributes_changed) == {"responsibility"}
        assert delta.attributes_changed["responsibility"].before == "old value"
        assert delta.attributes_changed["responsibility"].after == "new value"

        assert len(delta.relationships_added) == 1
        assert delta.relationships_added[0].type == "depends_on"
        assert delta.relationships_added[0].target == "MOD-002"
        assert delta.relationships_removed == []

        assert delta.content_diff == []

    def test_relationship_removed(self) -> None:
        schema = ParseSchema(
            relationship_types=frozenset({"depends_on"}), attributes_by_type={}
        )
        before = _md(
            "MOD-001",
            "Foo",
            extra=(
                "relationships:\n"
                "  depends_on:\n"
                "    - role: depends_on\n"
                "      target: MOD-002\n"
            ),
        )
        after = _md("MOD-001", "Foo")
        delta = diff_versions(before, after, schema)
        assert delta.relationships_added == []
        assert len(delta.relationships_removed) == 1
        assert delta.relationships_removed[0].target == "MOD-002"

    def test_attribute_removed_shows_after_none(self) -> None:
        schema = ParseSchema(
            relationship_types=frozenset(),
            attributes_by_type={("modules", "module"): frozenset({"responsibility"})},
        )
        before = _md("MOD-001", "Foo", extra="responsibility: gone soon\n")
        after = _md("MOD-001", "Foo")
        delta = diff_versions(before, after, schema)
        assert delta.attributes_changed["responsibility"].before == "gone soon"
        assert delta.attributes_changed["responsibility"].after is None


class TestContentDiff:
    def test_body_change_produces_add_and_del_ops(self) -> None:
        before = _md("MOD-001", "Foo", body="line one\nline two\nline three")
        after = _md("MOD-001", "Foo", body="line one\nCHANGED\nline three")
        delta = diff_versions(before, after, include_content=True)

        ops = [(op.op, op.text) for op in delta.content_diff]
        assert ("del", "line two") in ops
        assert ("add", "CHANGED") in ops
        assert ("eq", "line one") in ops
        assert ("eq", "line three") in ops

    def test_identical_body_yields_empty_content_diff(self) -> None:
        before = _md("MOD-001", "Foo", body="same\nbody\ntext")
        after = _md("MOD-001", "Foo", body="same\nbody\ntext")
        delta = diff_versions(before, after, include_content=True)
        assert delta.content_diff == []

    def test_long_unchanged_run_is_collapsed_with_context(self) -> None:
        lines = [f"line {i}" for i in range(30)]
        before_lines = list(lines)
        after_lines = list(lines)
        after_lines[15] = "CHANGED"
        before = _md("MOD-001", "Foo", body="\n".join(before_lines))
        after = _md("MOD-001", "Foo", body="\n".join(after_lines))

        delta = diff_versions(before, after, include_content=True)
        ops = delta.content_diff
        skip_ops = [op for op in ops if op.op == "skip"]
        assert len(skip_ops) >= 1
        # 3 lines of context kept on each side of the change.
        eq_texts = [op.text for op in ops if op.op == "eq"]
        assert "line 12" in eq_texts  # 3 lines before the change at index 15
        assert "line 18" in eq_texts  # 3 lines after

    def test_include_content_false_omits_content_diff(self) -> None:
        before = _md("MOD-001", "Foo", body="one\ntwo")
        after = _md("MOD-001", "Foo", body="one\nCHANGED")
        delta = diff_versions(before, after, include_content=False)
        assert delta.content_diff == []

    def test_created_element_body_is_all_additions(self) -> None:
        after = _md("MOD-001", "Foo", body="new line one\nnew line two")
        delta = diff_versions(None, after, include_content=True)
        assert all(op.op == "add" for op in delta.content_diff)
        assert [op.text for op in delta.content_diff] == [
            "new line one",
            "new line two",
        ]

    def test_deleted_element_body_is_all_deletions(self) -> None:
        before = _md("MOD-001", "Foo", body="old line one\nold line two")
        delta = diff_versions(before, None, include_content=True)
        assert all(op.op == "del" for op in delta.content_diff)


class TestHashesPassthrough:
    def test_before_after_hash_are_passed_through_unmodified(self) -> None:
        before = _md("MOD-001", "Foo")
        after = _md("MOD-001", "Foo", status="reviewed")
        delta = diff_versions(
            before, after, before_hash="hash-before", after_hash="hash-after"
        )
        assert delta.before_hash == "hash-before"
        assert delta.after_hash == "hash-after"
