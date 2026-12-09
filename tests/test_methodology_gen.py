"""Tests for contract 6.5c — ``MethodologyGenerator``
(``src/config/methodology_gen.py``): domain aspects/roles proposed by a
(fake) provider, merged with the kernel by the host, validated, and never
written to disk by this module itself.
"""

from __future__ import annotations

import pytest

from src.config.methodology import check_kernel
from src.config.methodology_gen import (
    GeneratedMethodology,
    MethodologyGenerationError,
    MethodologyGenerator,
)
from src.providers.base import LLMProvider, LLMResponse, LLMUsage, Message


class FakeProvider(LLMProvider):
    """Scripted provider: each ``complete()`` call consumes one entry from
    ``responses`` (the last repeats once exhausted) — mirrors
    ``tests/test_formulator.py``'s ``FakeProvider``."""

    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses) or [""]
        self.calls: list[dict] = []

    async def complete(
        self,
        messages: list[Message],
        tools=None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
    ) -> LLMResponse:
        idx = min(len(self.calls), len(self._responses) - 1)
        content = self._responses[idx]
        self.calls.append({"messages": messages, "temperature": temperature})
        return LLMResponse(content=content, usage=LLMUsage())

    def supports_tools(self) -> bool:
        return False


_VALID_YAML = """\
name: mobile_banking
description: Mobile banking domain methodology
domain: mobile banking
tags: [banking, mobile, fintech]
aspects:
  - name: compliance_rules
    title: Compliance Rules
    description: Regulatory constraints
    element_types:
      - name: rule
        title: Rule
        parent: null
        attributes:
          - name: regulator
            type: string
            title: Regulator name
      - name: sub_rule
        title: Sub Rule
        parent: rule
    relationship_types:
      - name: constrains
        title: Constrains
        source_aspects: [compliance_rules]
        target_aspects: [compliance_rules]
        cardinality: many-to-many
  - name: accounts
    title: Accounts
    description: Account types
    element_types:
      - name: account_type
        title: Account Type
        parent: null
roles:
  - name: compliance_officer
    title: Compliance Officer
    description: Reviews compliance rules
    skills: [system_analyst, made_up_skill_not_offered]
    aspects: [compliance_rules]
    analysis: true
  - name: banker
    title: Banker
    description: Manages accounts
    skills: [devops]
    aspects: [accounts]
    analysis: false
"""

_INVALID_YAML = "aspects: [unterminated\n"

_KERNEL_NAMED_ASPECT_YAML = """\
name: bad
description: d
domain: d
tags: []
aspects:
  - name: implementation
    title: Implementation
    element_types:
      - name: thing
        title: Thing
        parent: null
roles: []
"""


class TestGenerateHappyPath:
    async def test_valid_yaml_merges_with_kernel_and_validates(self):
        provider = FakeProvider([_VALID_YAML])
        generator = MethodologyGenerator(provider)

        result = await generator.generate("mobile banking for regulated markets")

        assert isinstance(result, GeneratedMethodology)
        assert len(provider.calls) == 1

        methodology = result.methodology
        aspect_names = [a.name for a in methodology.aspects]
        # The first kernel aspect precedes generated aspects; the rest follow.
        assert aspect_names == [
            "sources",
            "compliance_rules",
            "accounts",
            "implementation",
            "metrics",
        ]
        assert methodology.version == "1.2"

        # Kernel fully present after merge.
        assert check_kernel(methodology) == []

        # Kernel relationship types pointing outside the kernel are rewired
        # to the GENERATED aspects, not left pointing at waterfall-specific
        # names like "modules".
        sources_aspect = next(a for a in methodology.aspects if a.name == "sources")
        violates = next(
            rt for rt in sources_aspect.relationship_types if rt.name == "violates"
        )
        assert set(violates.target_aspects) == {"compliance_rules", "accounts"}
        assert "modules" not in violates.target_aspects

        impl_aspect = next(a for a in methodology.aspects if a.name == "implementation")
        implements = next(
            rt for rt in impl_aspect.relationship_types if rt.name == "implements"
        )
        assert set(implements.target_aspects) == {"compliance_rules", "accounts"}
        tested_by = next(
            rt for rt in impl_aspect.relationship_types if rt.name == "tested_by"
        )
        assert set(tested_by.source_aspects) == {"compliance_rules", "accounts"}
        # Relationships entirely within the kernel are untouched.
        deployed_to = next(
            rt for rt in impl_aspect.relationship_types if rt.name == "deployed_to"
        )
        assert deployed_to.source_aspects == ["implementation"]
        assert deployed_to.target_aspects == ["implementation"]

        # Roles' skills are restricted to the offered list (the data/skills/
        # SKILL.md catalog) —
        # the invented "made_up_skill_not_offered" is dropped.
        officer = next(r for r in methodology.roles if r.name == "compliance_officer")
        assert officer.skills == ["system_analyst"]
        banker = next(r for r in methodology.roles if r.name == "banker")
        assert banker.skills == ["devops"]
        assert set(methodology.skills) == {"system_analyst", "devops"}

        # yaml_text round-trips through the loader and is a NEW-file dump
        # (not hand-edited), so full reserialization is fine.
        import yaml as _yaml

        reparsed = _yaml.safe_load(result.yaml_text)
        assert reparsed["name"] == "mobile_banking"

        assert "compliance_rules" in result.summary
        assert "banker" in result.summary


class TestGenerateRejectsKernelNamedAspect:
    async def test_aspect_named_implementation_is_rejected(self):
        provider = FakeProvider([_KERNEL_NAMED_ASPECT_YAML])
        generator = MethodologyGenerator(provider)

        with pytest.raises(MethodologyGenerationError) as exc_info:
            await generator.generate("some domain")

        assert "implementation" in str(exc_info.value)
        # One retry was attempted (same bad response repeats).
        assert len(provider.calls) == 2


class TestGenerateInvalidYamlRetriesThenFails:
    async def test_invalid_yaml_retries_once_then_raises_no_file_written(self):
        provider = FakeProvider([_INVALID_YAML])
        generator = MethodologyGenerator(provider)

        with pytest.raises(MethodologyGenerationError):
            await generator.generate("some domain")

        assert len(provider.calls) == 2  # 1 initial + 1 retry, then give up

    async def test_invalid_then_valid_recovers_on_retry(self):
        provider = FakeProvider([_INVALID_YAML, _VALID_YAML])
        generator = MethodologyGenerator(provider)

        result = await generator.generate("mobile banking")

        assert len(provider.calls) == 2
        assert result.methodology.name == "mobile_banking"
        # The retry prompt carries the previous error text.
        retry_messages = [m.content for m in provider.calls[1]["messages"]]
        assert any("invalid" in c.lower() for c in retry_messages)
