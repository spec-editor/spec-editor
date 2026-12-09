"""Canonical registry names through lookup, billing and journal writes."""

from pathlib import Path

import pytest

from src.journal.llm_calls import emit_llm_call
from src.journal.reader import JournalReader
from src.journal.writer import JournalWriter
from src.llm.gateway import LlmGateway
from src.providers.base import LLMResponse, LLMUsage
from src.providers.model_registry import ModelRegistrySchemaError, load_registry
from src.providers.model_registry_service import (
    ModelRegistryService,
    canonical_model_id,
)
from src.providers.pricing import PriceTable
from src.tracing import implements_module, verifies

implements_module("ENT-008", "REQ-010")


REGISTRY = """\
version: 1
providers: [provider-alpha, provider-beta]
models:
  - id: fast-one
    provider: provider-alpha
    model: alpha-fast-1
    display_name: Fast Model
    aliases: [sonnet, tier-fast, shared]
    price: {input_per_m: 2.0, output_per_m: 10.0, cache_read_per_m: 0.5, cache_write_per_m: 3.0}
    efforts: {low: 1.0, high: 2.0}
    vision: true
    max_cost_usd: 1.0
  - id: shared
    provider: provider-beta
    model: beta-fast-1
    aliases: [sonnet]
    price: {input_per_m: 4.0, output_per_m: 20.0, cache_read_per_m: 1.0, cache_write_per_m: 6.0}
    efforts: {high: 1.0}
    vision: true
    max_cost_usd: 2.0
"""


@pytest.fixture
def project(tmp_path: Path) -> Path:
    path = tmp_path / "config" / "llm.models.yaml"
    path.parent.mkdir()
    path.write_text(REGISTRY, encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize(
    "raw",
    [
        "fast-one",
        "alpha-fast-1",
        "sonnet",
        "tier-fast",
        "provider-alpha/sonnet",
        "provider-alpha/alpha-fast-1",
        "provider-alpha/fast-one",
        "provider-alpha/sonnet/high",
    ],
)
def test_every_spelling_has_one_id_and_display_name(project: Path, raw: str) -> None:
    service = ModelRegistryService(project)
    record = service.require("provider-alpha", raw)
    assert record.id == "fast-one"
    assert record.display_name == "Fast Model"
    assert service.snapshot().canonical(raw) == record
    assert canonical_model_id(raw, project, provider="provider-alpha") == record.id


def test_provider_scopes_shared_tier_names_and_canonical_ids_take_precedence(
    project: Path,
) -> None:
    service = ModelRegistryService(project)
    assert service.require("provider-alpha", "sonnet").id == "fast-one"
    other = service.require("provider-beta", "sonnet")
    assert (other.id, other.display_name) == ("shared", "shared")
    assert canonical_model_id("shared", project) == "shared"
    assert canonical_model_id("sonnet", project, provider="provider-beta") == "shared"
    assert service.lookup("provider-beta", "alpha-fast-1") is None
    assert service.lookup("provider-beta", "provider-alpha/sonnet") is None


@pytest.mark.parametrize(
    "raw",
    [
        "fast-one",
        "alpha-fast-1",
        "sonnet",
        "tier-fast",
        "provider-alpha/sonnet",
        "provider-alpha/sonnet/high",
        "sonnet/high",
        "  provider-alpha/sonnet/high  ",
    ],
)
def test_prices_for_aliases_bill_cache_tokens_at_their_own_rates(
    project: Path, raw: str
) -> None:
    table = PriceTable.load(project)
    usage = LLMUsage(
        prompt_tokens=1000,
        completion_tokens=100,
        cache_read_tokens=200,
        cache_write_tokens=300,
    )
    assert table.estimate_cost(raw, usage) == pytest.approx(
        (500 * 2.0 + 100 * 10.0 + 200 * 0.5 + 300 * 3.0) / 1_000_000
    )
    assert table.entry_for("provider-beta/sonnet") == table.entry_for("shared")
    assert table.entry_for("shared").input_per_m == 4.0


@pytest.mark.parametrize(
    "raw",
    [
        "provider-beta/alpha-fast-1",
        "unknown-provider/sonnet",
        "sonnet/undeclared-effort",
        "provider-alpha/sonnet/undeclared-effort",
    ],
)
@verifies("ENT-008", note="@implements REQ-010")
def test_prices_reject_names_the_registry_does_not_resolve(
    project: Path, raw: str
) -> None:
    """"""
    assert canonical_model_id(raw, project) is None
    assert (
        PriceTable.load(project).estimate_cost(raw, LLMUsage(prompt_tokens=100)) is None
    )


@pytest.mark.parametrize("kind", ["run/start", "llm/call-finished", "run/end"])
def test_journal_stores_canonical_names_without_mutating_input(
    project: Path, kind: str
) -> None:
    payload = {
        "provider": "provider-beta",
        "model": "sonnet",
        "role": "analyst-manager",
        "agent": "analyst-manager",
        "arm": {"provider": "provider-alpha", "model": "sonnet"},
    }
    event = JournalWriter(project).append(
        kind, payload, run_id="r-1", agent="analyst-manager"
    )
    assert event.agent == "analysis-coordinator"
    assert event.payload["model"] == "shared"
    assert event.payload["role"] == event.payload["agent"] == "analysis-coordinator"
    assert event.payload["arm"]["model"] == "fast-one"
    assert payload["model"] == payload["arm"]["model"] == "sonnet"
    assert payload["role"] == "analyst-manager"
    stored = list(JournalReader(project).iter_events(kinds=[kind], run_id="r-1"))
    assert len(stored) == 1
    assert stored[0].payload == event.payload
    assert stored[0].agent == event.agent


def test_run_start_gets_the_canonical_role_from_the_agent(project: Path) -> None:
    event = JournalWriter(project).append(
        "run/start", {"model": "tier-fast"}, agent="project-manager"
    )
    assert event.payload["role"] == event.agent == "delivery-coordinator"
    assert event.payload["model"] == "fast-one"


def test_gateway_and_direct_calls_store_canonical_names(project: Path) -> None:
    class Provider:
        provider_key = "provider-beta"
        model = "sonnet"
        effort = "high"

    gateway = LlmGateway(project_path=project)
    with gateway.run("analyst-manager", provider=Provider()) as run:
        run.record(
            usage={"prompt_tokens": 1000, "completion_tokens": 100},
            cost=0.01,
            count_attempt=True,
            emit_event=False,
        )
    (event,) = list(
        JournalReader(project).iter_events(
            kinds=["llm/call-finished"], run_id=run.run_id
        )
    )
    assert event.payload["model"] == "shared"
    assert event.payload["role"] == event.agent == "analysis-coordinator"

    provider = Provider()
    response = LLMResponse(content="ok", usage=LLMUsage(prompt_tokens=10))
    response.cost_usd = 0.0123
    assert (
        emit_llm_call(
            project,
            agent="project-manager",
            provider=provider,
            response=response,
            duration_ms=10,
        )
        == 0.0123
    )
    event = list(JournalReader(project).iter_events(kinds=["llm/call-finished"]))[-1]
    assert event.payload["model"] == "shared"
    assert event.payload["role"] == event.agent == "delivery-coordinator"


@pytest.mark.parametrize(
    "provider_key, raw, expected",
    [
        ("provider-alpha", "fast-one", "fast-one"),
        ("provider-alpha", "alpha-fast-1", "fast-one"),
        ("provider-alpha", "sonnet", "fast-one"),
        ("provider-alpha", "tier-fast", "fast-one"),
        ("provider-beta", "shared", "shared"),
        ("provider-beta", "beta-fast-1", "shared"),
        ("provider-beta", "sonnet", "shared"),
    ],
)
@verifies("ENT-008", note="one canonical model id and role per run.")
def test_run_start_and_call_finished_of_one_run_agree(
    project: Path, provider_key: str, raw: str, expected: str
) -> None:
    """"""

    class Provider:
        model = raw
        effort = "high"

    Provider.provider_key = provider_key

    gateway = LlmGateway(project_path=project)
    with gateway.run("analyst-manager", provider=Provider()) as run:
        run.record(
            usage={"prompt_tokens": 1000, "completion_tokens": 100},
            cost=0.01,
            count_attempt=True,
            emit_event=False,
        )
    JournalWriter(project).append(
        "run/start",
        {"provider": provider_key, "model": raw, "role": "analyst-manager"},
        run_id=run.run_id,
        agent="analyst-manager",
    )
    events = {
        kind: list(JournalReader(project).iter_events(kinds=[kind], run_id=run.run_id))
        for kind in ("run/start", "llm/call-finished")
    }
    assert all(len(found) == 1 for found in events.values())
    start, finished = events["run/start"][0], events["llm/call-finished"][0]
    assert start.payload["model"] == finished.payload["model"] == expected
    assert start.payload["role"] == finished.payload["role"] == "analysis-coordinator"
    assert start.agent == finished.agent == "analysis-coordinator"


def test_unresolved_models_are_unset_instead_of_recording_raw_names(
    project: Path,
) -> None:
    assert canonical_model_id("undeclared-tier", project) is None
    assert canonical_model_id("sonnet", project / "missing") is None
    assert (
        canonical_model_id("provider-alpha/sonnet/undeclared-effort", project) is None
    )
    event = JournalWriter(project).append("run/start", {"model": "undeclared-tier"})
    assert event.payload["model"] is None
    (project / "config" / "llm.models.yaml").write_text("models: [", encoding="utf-8")
    assert canonical_model_id("sonnet", project) is None


@pytest.mark.parametrize(
    "original, replacement",
    [
        ("display_name: Fast Model", "display_name: ' '"),
        ("aliases: [sonnet, tier-fast, shared]", "aliases: [' ']"),
    ],
)
def test_blank_names_are_rejected(
    project: Path, original: str, replacement: str
) -> None:
    path = project / "config" / "llm.models.yaml"
    path.write_text(REGISTRY.replace(original, replacement), encoding="utf-8")
    with pytest.raises(ModelRegistrySchemaError):
        load_registry(project, use_cache=False)
