"""ENT-008 — the registry access service: the only way to read a model's parameters.

Two properties are tested here. First, that the service answers only what
the file says: a ``(provider, model)`` pair the registry does not declare is
not available for routing, and no price, effort or ceiling is ever invented
for it. Second, that a human editing the file changes the answers of a
running service — the registry is re-read, and the configuration version
moves so a caller can see that it did.

Every name below is invented, as in the loader's own tests: the service
resolves them because the file declares them.


"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from src.providers.model_registry import (
    ModelRegistryError,
    ModelRegistryNotFoundError,
    ModelRegistrySchemaError,
    clear_registry_cache,
)
from src.providers.model_registry_service import (
    ModelNotRoutableError,
    ModelRegistryService,
)
from src.tracing import implements_module

implements_module("ENT-008")


REGISTRY = """
version: 1
providers:
  provider-alpha: {}
  provider-beta: {}
models:
  - id: cheap-one
    provider: provider-alpha
    model: alpha-tiny-1
    price: {input_per_m: 1.0, output_per_m: 10.0, cache_read_per_m: 0.03, cache_write_per_m: 0.4}
    efforts:
      low: 1.0
      medium: 2.0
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


def _service(tmp_path: Path, text: str = REGISTRY) -> ModelRegistryService:
    """A service on a project whose registry holds ``text``."""
    path = tmp_path / "config" / "llm.models.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return ModelRegistryService(tmp_path)


# ── reading what the file declares ──────────────────────────────────────


def test_lookup_finds_the_record_of_a_provider_and_model(tmp_path: Path) -> None:
    record = _service(tmp_path).lookup("provider-alpha", "alpha-tiny-1")

    assert record is not None
    assert record.id == "cheap-one"


def test_list_for_role_keeps_file_order_and_respects_allowed_roles(
    tmp_path: Path,
) -> None:
    service = _service(tmp_path)

    # strong-one names no role, so it is routable for none (COM-133).
    assert [m.id for m in service.list_for_role("tester")] == ["cheap-one"]
    assert service.list_for_role("analyst") == ()


def test_price_for_scales_the_declared_price_by_the_effort_multiplier(
    tmp_path: Path,
) -> None:
    service = _service(tmp_path)

    low = service.price_for("cheap-one", "low")
    medium = service.price_for("cheap-one", "medium")

    assert (low.input_per_m, low.output_per_m) == (1.0, 10.0)
    assert (medium.input_per_m, medium.output_per_m) == (2.0, 20.0)


def test_price_for_accepts_the_record_itself(tmp_path: Path) -> None:
    service = _service(tmp_path)
    record = service.require("provider-beta", "beta-large-9")

    price = service.price_for(record, "high")

    assert (price.input_per_m, price.output_per_m) == (6.0, 30.0)


def test_max_cost_is_the_ceiling_the_registry_states(tmp_path: Path) -> None:
    service = _service(tmp_path)

    assert service.max_cost("cheap-one") == 0.40
    assert service.max_cost(service.require("provider-beta", "beta-large-9")) == 2.00


# ── what the file does not declare ──────────────────────────────────────


def test_an_undeclared_model_is_not_available_for_routing(tmp_path: Path) -> None:
    service = _service(tmp_path)

    assert service.lookup("provider-alpha", "never-declared") is None
    with pytest.raises(ModelNotRoutableError) as raised:
        service.require("provider-alpha", "never-declared")
    assert "not available for routing" in str(raised.value)


def test_a_declared_model_of_another_provider_is_not_a_substitute(
    tmp_path: Path,
) -> None:
    """The model id exists — under another provider — and that is still a miss."""
    service = _service(tmp_path)

    assert service.lookup("provider-beta", "alpha-tiny-1") is None


def test_parameters_of_an_unknown_record_are_refused_not_defaulted(
    tmp_path: Path,
) -> None:
    service = _service(tmp_path)

    with pytest.raises(ModelNotRoutableError):
        service.max_cost("never-declared")
    with pytest.raises(ModelNotRoutableError):
        service.price_for("never-declared", "low")


def test_an_effort_the_record_does_not_declare_is_never_approximated(
    tmp_path: Path,
) -> None:
    service = _service(tmp_path)

    with pytest.raises(ModelRegistryError) as raised:
        service.price_for("cheap-one", "high")
    assert "high" in str(raised.value)


def test_a_role_with_no_allowed_model_gets_an_empty_list(tmp_path: Path) -> None:
    only_restricted = REGISTRY.replace(
        """    efforts:
      high: 2.0""",
        """    efforts:
      high: 2.0
    allowed_roles: [coding]""",
    )
    service = _service(tmp_path, only_restricted)

    assert service.list_for_role("analyst") == ()


def test_a_missing_registry_file_fails_loudly(tmp_path: Path) -> None:
    with pytest.raises(ModelRegistryNotFoundError):
        ModelRegistryService(tmp_path).lookup("provider-alpha", "alpha-tiny-1")


# ── hot reload: a human edits the file, the answers move ────────────────


def test_an_edit_takes_effect_without_touching_the_code(tmp_path: Path) -> None:
    service = _service(tmp_path)
    assert service.max_cost("cheap-one") == 0.40

    (tmp_path / "config" / "llm.models.yaml").write_text(
        REGISTRY.replace("max_cost_usd: 0.40", "max_cost_usd: 1.2500").replace(
            "low: 1.0", "low: 1.5"
        ),
        encoding="utf-8",
    )

    assert service.max_cost("cheap-one") == 1.25
    assert service.price_for("cheap-one", "low").input_per_m == 1.5
    assert service.price_for("cheap-one", "low").output_per_m == 15.0


def test_a_model_added_to_the_file_becomes_routable(tmp_path: Path) -> None:
    service = _service(tmp_path)
    assert service.lookup("provider-beta", "beta-small-2") is None

    (tmp_path / "config" / "llm.models.yaml").write_text(
        REGISTRY
        + """  - id: added-one
    provider: provider-beta
    model: beta-small-2
    price: {input_per_m: 0.5, output_per_m: 2.0, cache_read_per_m: 0.03, cache_write_per_m: 0.4}
    efforts:
      low: 1.0
    vision: true
    max_cost_usd: 0.10
""",
        encoding="utf-8",
    )

    added = service.lookup("provider-beta", "beta-small-2")
    assert added is not None and added.id == "added-one"


def test_the_configuration_version_moves_only_when_the_content_does(
    tmp_path: Path,
) -> None:
    service = _service(tmp_path)
    first = service.version

    assert first.format == 1
    assert first.revision == 1
    assert service.version == first  # an unchanged file keeps its version

    path = tmp_path / "config" / "llm.models.yaml"
    path.write_text("# a comment changes nothing\n" + REGISTRY, encoding="utf-8")
    assert service.version == first  # ... and so does a cosmetic edit

    path.write_text(
        REGISTRY.replace("max_cost_usd: 2.00", "max_cost_usd: 3.00"), encoding="utf-8"
    )
    changed = service.version
    assert changed.fingerprint != first.fingerprint
    assert changed.revision == 2


def test_reload_re_reads_a_file_whose_mtime_did_not_move(tmp_path: Path) -> None:
    service = _service(tmp_path)
    path = tmp_path / "config" / "llm.models.yaml"
    stat = path.stat()

    path.write_text(
        REGISTRY.replace("max_cost_usd: 0.40", "max_cost_usd: 0.90"), encoding="utf-8"
    )
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))

    service.reload()
    assert service.max_cost("cheap-one") == 0.90


def test_a_file_that_stopped_parsing_is_not_replaced_by_the_last_good_one(
    tmp_path: Path,
) -> None:
    service = _service(tmp_path)
    assert service.max_cost("cheap-one") == 0.40

    (tmp_path / "config" / "llm.models.yaml").write_text(
        REGISTRY.replace("max_cost_usd: 0.40", "max_cost_usd: 0"), encoding="utf-8"
    )

    with pytest.raises(ModelRegistrySchemaError):
        service.max_cost("cheap-one")
