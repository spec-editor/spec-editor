"""ENT-008 / MOD-016 — loading the ``llm.models`` registry: valid, broken, absent.

The loader is the router's only source of model and provider names, so what
is tested here is as much what it refuses as what it accepts: a record that
does not validate, a record pointing at a provider the file never declared,
and a missing file all fail loudly instead of leaving the router with a name
of its own. The valid registry below is written entirely in invented names —
it loads because the file declares them, not because the code knows them.



"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.providers.model_registry import (
    REGISTRY_FILE,
    ModelRegistryError,
    ModelRegistryNotFoundError,
    ModelRegistrySchemaError,
    clear_registry_cache,
    load_registry,
)
from src.tracing import implements_module

implements_module("ENT-008", "MOD-016")


REPO_ROOT = Path(__file__).resolve().parents[2]

#: A registry of names that exist nowhere in the code base — the point being
#: that the loader accepts them anyway.
VALID = """
version: 1
providers:
  provider-alpha: {}
  provider-beta:
models:
  - id: cheap-one
    provider: provider-alpha
    model: alpha-tiny-1
    price: {input_per_m: 0.25, output_per_m: 1.00, cache_read_per_m: 0.03, cache_write_per_m: 0.4}
    efforts:
      low: 1.0
      medium: 1.5
    allowed_roles: [coding, tester]
    vision: true
    max_cost_usd: 0.40
  - id: strong-one
    provider: provider-beta
    model: beta-large-9
    price: {input_per_m: 3.0, output_per_m: 15.0, cache_read_per_m: 0.03, cache_write_per_m: 0.4}
    efforts:
      high: 2.0
    vision: true
    max_cost_usd: 2.00
"""


@pytest.fixture(autouse=True)
def _fresh_cache():
    """No test inherits another test's parsed registry."""
    clear_registry_cache()
    yield
    clear_registry_cache()


def _write(tmp_path: Path, text: str, *, name: str = "llm.models.yaml") -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


# ── a valid registry ────────────────────────────────────────────────────


def test_valid_registry_is_loaded_in_file_order(tmp_path: Path) -> None:
    registry = load_registry(_write(tmp_path, VALID))

    assert registry.version == 1
    assert registry.providers == ("provider-alpha", "provider-beta")
    assert [m.id for m in registry.models] == ["cheap-one", "strong-one"]


def test_valid_registry_carries_prices_efforts_roles_and_ceiling(
    tmp_path: Path,
) -> None:
    registry = load_registry(_write(tmp_path, VALID))
    cheap = registry.require("cheap-one")

    assert cheap.provider == "provider-alpha"
    assert cheap.model == "alpha-tiny-1"
    assert (cheap.price.input_per_m, cheap.price.output_per_m) == (0.25, 1.00)
    assert cheap.effort_levels == ("low", "medium")
    assert cheap.effort_multiplier("medium") == 1.5
    assert cheap.allowed_roles == ("coding", "tester")
    assert cheap.max_cost_usd == 0.40


def test_record_without_allowed_roles_is_routable_for_no_role(
    tmp_path: Path,
) -> None:
    registry = load_registry(_write(tmp_path, VALID))

    assert not registry.require("strong-one").allows("analyst")
    assert [m.id for m in registry.for_role("tester")] == ["cheap-one"]
    assert registry.for_role("analyst") == ()


def test_undeclared_effort_is_refused_not_approximated(tmp_path: Path) -> None:
    registry = load_registry(_write(tmp_path, VALID))

    with pytest.raises(ModelRegistryError, match="no effort level 'high'"):
        registry.require("cheap-one").effort_multiplier("high")


def test_unknown_model_id_names_the_ids_that_exist(tmp_path: Path) -> None:
    registry = load_registry(_write(tmp_path, VALID))

    assert registry.get("never-declared") is None
    with pytest.raises(ModelRegistryError, match="cheap-one, strong-one"):
        registry.require("never-declared")


def test_providers_may_be_written_as_a_list(tmp_path: Path) -> None:
    text = VALID.replace(
        "providers:\n  provider-alpha: {}\n  provider-beta:\n",
        "providers: [provider-alpha, provider-beta]\n",
    )

    assert load_registry(_write(tmp_path, text)).providers == (
        "provider-alpha",
        "provider-beta",
    )


def test_shipped_registry_of_this_repo_validates() -> None:
    registry = load_registry(REPO_ROOT / "data" / "llm.models.example.yaml")

    assert registry.models
    assert all(registry.declares_provider(m.provider) for m in registry.models)


# ── a broken schema ─────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("broken", "expected"),
    [
        pytest.param(
            VALID.replace(
                "    price: {input_per_m: 0.25, output_per_m: 1.00, cache_read_per_m: 0.03, cache_write_per_m: 0.4}\n",
                "",
            ),
            "models[0] (id='cheap-one'): price: Field required",
            id="missing-price",
        ),
        pytest.param(
            VALID.replace("output_per_m: 1.00", "output_per_m: -1.00"),
            "output_per_m",
            id="negative-price",
        ),
        pytest.param(
            VALID.replace("input_per_m: 0.25", "input_per_m: 0"),
            "input_per_m",
            id="zero-price",
        ),
        pytest.param(
            VALID.replace("    efforts:\n      high: 2.0\n", "    efforts: {}\n"),
            "must list at least one effort level",
            id="empty-efforts",
        ),
        pytest.param(
            VALID.replace(
                "allowed_roles: [coding, tester]", "allowed_roles: [coding, coding]"
            ),
            "duplicate role 'coding'",
            id="duplicate-role",
        ),
        pytest.param(
            VALID.replace("allowed_roles: [coding, tester]", "allowed_roles: ['  ']"),
            "role must not be empty",
            id="blank-role",
        ),
        pytest.param(
            VALID.replace("    max_cost_usd: 0.40\n", ""),
            "models[0] (id='cheap-one'): max_cost_usd: Field required",
            id="missing-max-cost",
        ),
        pytest.param(
            VALID.replace("    max_cost_usd: 0.40", "    max_cost_usd: 0"),
            "max_cost_usd",
            id="zero-max-cost",
        ),
        pytest.param(
            VALID.replace("      medium: 1.5", "      medium: 0"),
            "cost multiplier of effort 'medium' must be greater than 0",
            id="zero-effort-multiplier",
        ),
        pytest.param(
            # The misspelled key itself is skipped and reported (see
            # test_registry_unknown_fields.py); the load still fails because
            # the required field it was meant to be is now missing.
            VALID.replace("    max_cost_usd: 0.40", "    max_ceiling_usd: 0.40"),
            "models[0] (id='cheap-one'): max_cost_usd: Field required",
            id="misspelled-required-field",
        ),
        pytest.param(
            VALID.replace("  - id: strong-one", "  - id: cheap-one"),
            "duplicate model id 'cheap-one'",
            id="duplicate-id",
        ),
        pytest.param(
            VALID.replace("version: 1", "version: 7"),
            "unsupported registry version 7",
            id="unsupported-version",
        ),
        pytest.param(
            VALID.replace("version: 1\n", ""),
            "missing required key `version`",
            id="missing-version",
        ),
        pytest.param(
            "version: 1\nproviders: [provider-alpha]\n",
            "missing required key `models`",
            id="missing-models",
        ),
        pytest.param(
            "version: 1\nproviders: [provider-alpha]\nmodels: []\n",
            "`models` is empty",
            id="empty-models",
        ),
        pytest.param(
            "version: 1\nproviders: {}\nmodels: []\n",
            "declares no provider",
            id="no-providers",
        ),
        pytest.param(
            "- version: 1\n",
            "the registry must be a mapping, got a list",
            id="not-a-mapping",
        ),
        pytest.param("", "the file is empty", id="empty-file"),
        pytest.param(
            # `verison` is skipped and reported; `version` is then missing.
            VALID.replace("version: 1", "verison: 1"),
            "missing required key `version`",
            id="misspelled-top-level-key",
        ),
        pytest.param("version: 1\nproviders: [a\n", "not valid YAML", id="bad-yaml"),
    ],
)
def test_broken_schema_names_the_file_and_the_problem(
    tmp_path: Path, broken: str, expected: str
) -> None:
    path = _write(tmp_path, broken)

    with pytest.raises(ModelRegistrySchemaError) as raised:
        load_registry(path)

    message = str(raised.value)
    assert str(path) in message
    assert expected in message


# ── an unknown provider ─────────────────────────────────────────────────


def test_unknown_provider_is_refused_and_lists_the_declared_ones(
    tmp_path: Path,
) -> None:
    broken = VALID.replace("    provider: provider-beta", "    provider: provider-zeta")
    path = _write(tmp_path, broken)

    with pytest.raises(ModelRegistrySchemaError) as raised:
        load_registry(path)

    message = str(raised.value)
    assert "models[1] (id='strong-one')" in message
    assert "unknown provider 'provider-zeta'" in message
    assert "declared providers: provider-alpha, provider-beta" in message


# ── a missing file ──────────────────────────────────────────────────────


def test_missing_file_is_a_load_error_not_an_empty_registry(tmp_path: Path) -> None:
    missing = tmp_path / "llm.models.yaml"

    with pytest.raises(ModelRegistryNotFoundError) as raised:
        load_registry(missing)

    assert str(missing) in str(raised.value)


def test_project_without_a_registry_file_is_a_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ModelRegistryNotFoundError) as raised:
        load_registry(tmp_path)

    assert str(tmp_path / REGISTRY_FILE) in str(raised.value)


def test_a_directory_in_place_of_the_file_is_a_missing_file(tmp_path: Path) -> None:
    (tmp_path / REGISTRY_FILE).mkdir(parents=True)

    with pytest.raises(ModelRegistryNotFoundError):
        load_registry(tmp_path / REGISTRY_FILE)


def test_project_directory_resolves_to_the_registry_file(tmp_path: Path) -> None:
    (tmp_path / REGISTRY_FILE.parent).mkdir(parents=True)
    _write(tmp_path / REGISTRY_FILE.parent, VALID)

    assert load_registry(tmp_path).path == tmp_path / REGISTRY_FILE


# ── caching ─────────────────────────────────────────────────────────────


def test_unchanged_file_is_parsed_once(tmp_path: Path) -> None:
    path = _write(tmp_path, VALID)

    assert load_registry(path) is load_registry(path)


def test_edited_file_is_read_again(tmp_path: Path) -> None:
    path = _write(tmp_path, VALID)
    first = load_registry(path)

    _write(tmp_path, VALID.replace("  - id: strong-one", "  - id: renamed-one"))
    second = load_registry(path)

    assert second is not first
    assert [m.id for m in second.models] == ["cheap-one", "renamed-one"]


def test_cache_can_be_bypassed_and_cleared(tmp_path: Path) -> None:
    path = _write(tmp_path, VALID)
    first = load_registry(path)

    assert load_registry(path, use_cache=False) is not first
    clear_registry_cache()
    assert load_registry(path) is not first


# The rule that no model or provider name lives in the code is guarded for
# the whole module by tests/model_router/test_model_router_no_hardcoded_names.py.
