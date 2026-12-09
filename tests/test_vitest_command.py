"""REQ-421: related-only vitest selection for coder tasks."""

from src.agents.evidence import VITEST_FULL_SUITE_COMMAND, vitest_command


def test_related_for_changed_files_plus_criteria_tests():
    cmd = vitest_command(
        ["packages/frontend/src/a.ts", "plugins/atlas/src/b.tsx"],
        ["src/__tests__/x.test.ts"],
    )
    assert cmd == (
        "npx vitest related src/a.ts ../../plugins/atlas/src/b.tsx "
        "src/__tests__/x.test.ts --run"
    )


def test_full_suite_only_for_shared_files():
    assert (
        vitest_command(["packages/frontend/vitest.setup.ts"])
        == VITEST_FULL_SUITE_COMMAND
    )


def test_none_without_frontend_change():
    assert vitest_command(["src/x.py"]) is None


def test_spec_id_markup_scope_only_frontend_and_atlas_src():
    from src.agents.evidence.frontend_gate import touches_spec_id_markup_scope

    assert touches_spec_id_markup_scope(["packages/frontend/src/a.tsx"])
    assert touches_spec_id_markup_scope(["plugins/atlas/src/b.tsx"])
    assert not touches_spec_id_markup_scope(
        ["src/x.py", "packages/frontend/next.config.js"]
    )
