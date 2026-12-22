"""COM-080 at ``init``: the Product Manager's starting team of roles.

Integration tests over the real ``spec-editor init`` command: the domain
analysis runs on the project it just wrote, and every required skill no role of
the Agents tree covers comes back as a composed ``RoleSpec`` in
``agents.composed.yaml``, justified in the ``team/composed`` journal and asked
about nobody.

The fixture project is the shipped ``waterfall`` methodology, whose declared
roles already staff its own skills — so what the team gains is exactly what the
project's description of its domain adds on top: a domain that names a REST API
and a legacy system to recover asks for ``api_extractor`` and
``structure_analyzer``, and no declared role holds either.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from src.delegation.composed_journal import (
    COMPOSED_JOURNAL_KIND,
    ComposedAction,
    ComposedTrigger,
    ManagerRole,
    read_journal,
)
from src.delegation.role_spec import RoleOrigin
from src.delegation.role_store import composed_roles_path, load_composed_roles
from src.main import cli
from src.tracing import verifies

#: A domain the waterfall roles do not staff: an API to extract and a legacy
#: system to recover the model from.
DOMAIN = "legacy migration of a REST API"

#: What the analysis asks for over ``DOMAIN`` and nobody declared holds.
EXPECTED_ROLES = {"composed_api_extractor", "composed_structure_analyzer"}


@pytest.fixture
def runner(tmp_path, monkeypatch) -> CliRunner:
    from tests.registry_stub import register_engine

    register_engine(monkeypatch, tmp_path, "proj", tmp_path / "proj")
    return CliRunner()


def _init(runner: CliRunner, project: Path, *args: str) -> str:
    """Run ``init`` over ``project`` with no stdin at all.

    Empty input is the test of «the operation does not require the owner's confirmation»:
    a confirmation prompt anywhere along the way would abort the command
    instead of composing the team.
    """
    result = runner.invoke(
        cli, ["init", "-p", str(project), "--non-interactive", *args], input=""
    )
    assert result.exit_code == 0, result.output
    return result.output


class TestInitComposesTheStartingTeam:
    def test_expected_roles_exist_in_agents_composed_yaml(
        self, runner: CliRunner, tmp_path: Path
    ):
        proj = tmp_path / "proj"
        _init(runner, proj, "--domain", DOMAIN)

        stored = yaml.safe_load(composed_roles_path(proj).read_text())
        assert set(stored["roles"]) == EXPECTED_ROLES

        roles = load_composed_roles(proj)
        assert set(roles) == EXPECTED_ROLES
        assert roles["composed_api_extractor"].skill_names == ("api_extractor",)
        assert roles["composed_structure_analyzer"].skill_names == (
            "structure_analyzer",
        )

    def test_records_are_composed_roles_the_owner_still_governs(
        self, runner: CliRunner, tmp_path: Path
    ):
        proj = tmp_path / "proj"
        _init(runner, proj, "--domain", DOMAIN)

        for role in load_composed_roles(proj).values():
            assert role.origin is RoleOrigin.COMPOSED
            assert role.provenance.composed_by == ManagerRole.PRODUCT_MANAGER
            assert role.provenance.composed_at
            # The SOUL field stays the human's, and the owner's switch is on.
            assert role.identity == ""
            assert role.owner_enabled is True
            assert role.archived is False
            # Rights are exactly the tools of the one skill it was composed for.
            assert role.permissions == role.skills[0].tools

    def test_skills_the_methodology_already_staffs_are_not_composed(
        self, runner: CliRunner, tmp_path: Path
    ):
        proj = tmp_path / "proj"
        _init(runner, proj, "--domain", DOMAIN)

        roles = load_composed_roles(proj)
        # waterfall declares analyst/devops/reengineer holding these skills.
        for skill in ("system_analyst", "devops", "reengineer"):
            assert f"composed_{skill}" not in roles

    def test_every_composed_role_is_justified_in_the_journal(
        self, runner: CliRunner, tmp_path: Path
    ):
        proj = tmp_path / "proj"
        _init(runner, proj, "--domain", DOMAIN)

        entries = read_journal(proj)
        assert {entry.role_name for entry in entries} == EXPECTED_ROLES

        roles = load_composed_roles(proj)
        for entry in entries:
            assert entry.kind == COMPOSED_JOURNAL_KIND
            assert entry.action is ComposedAction.CREATED
            assert entry.author is not None
            assert entry.author.role is ManagerRole.PRODUCT_MANAGER
            # The justification names the skill and why the domain asked for it.
            assert entry.skills[0] in entry.justification
            assert "matched" in entry.justification
            # The role points back at the record that justifies it.
            assert roles[entry.role_name].journal.seq == entry.seq

    def test_every_record_says_init_asked_for_it_and_what_it_composed(
        self, runner: CliRunner, tmp_path: Path
    ):
        proj = tmp_path / "proj"
        _init(runner, proj, "--domain", DOMAIN)

        entries = read_journal(proj)
        assert entries

        for entry in entries:
            # The starting team is the ``init`` path, not the coverage gap one.
            assert entry.trigger is ComposedTrigger.INIT
            # One role per required skill, so the record names the one it covers.
            assert entry.required_skills == entry.skills
            # Composed from nothing: the diff is the whole role.
            assert entry.diff.added == entry.skills
            assert entry.diff.removed == ()
            assert entry.ts.endswith("Z")


class TestAMethodologyThatStaffsItself:
    def test_nothing_is_composed_without_a_coverage_gap(
        self, runner: CliRunner, tmp_path: Path
    ):
        from src.config.methodology import MethodologyManager

        if MethodologyManager().find("waterfall") is None:
            pytest.skip("waterfall methodology pack is not installed")
        proj = tmp_path / "proj"
        _init(runner, proj, "--methodology", "waterfall")

        # Every skill waterfall requires is held by a role it declares.
        assert not composed_roles_path(proj).exists()
        assert read_journal(proj) == ()


class TestSecondInit:
    def test_forming_the_team_again_composes_nothing_new(
        self, runner: CliRunner, tmp_path: Path
    ):
        proj = tmp_path / "proj"
        _init(runner, proj, "--domain", DOMAIN)
        first = read_journal(proj)

        _init(runner, proj, "--domain", DOMAIN)

        # The roles of the first run cover the same skills, so they are found
        # rather than composed a second time.
        assert set(load_composed_roles(proj)) == EXPECTED_ROLES
        assert read_journal(proj) == first


class TestTheModulesAspectIsAnInput:
    @verifies("COM-080", note="a re-run of init reads the Modules aspect.")
    def test_a_module_naming_the_domain_adds_a_role(
        self, runner: CliRunner, tmp_path: Path
    ):
        proj = tmp_path / "proj"
        _init(runner, proj, "--methodology", "lean")
        assert not composed_roles_path(proj).exists()

        modules = proj / "aspects" / "modules"
        modules.mkdir(parents=True, exist_ok=True)
        (modules / "MOD-900.md").write_text(
            "---\n"
            "aspect: modules\n"
            "element_type: module\n"
            "id: MOD-900\n"
            "title: Payment gateway\n"
            "tags:\n"
            "- api\n"
            "---\n\n"
            "Talks to the payment provider.\n",
            encoding="utf-8",
        )

        _init(runner, proj)

        assert "composed_api_extractor" in load_composed_roles(proj)
        justification = read_journal(proj)[0].justification
        assert "MOD-900" in justification
