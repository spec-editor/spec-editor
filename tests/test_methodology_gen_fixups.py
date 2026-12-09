"""Host-side fix-ups of a generated methodology proposal (contract 6.5c).

Found on a live DeepSeek run (2026-09-19, domain "food delivery"): the model
proposed an attribute named ``status`` (a core ``Element`` field — the loader
silently dropped it) and no ``roles:`` at all (so the analysis supervisor
would have had nothing to pick). The host now renames colliding attributes,
asks once more for roles, and falls back to one analysis role on the last
attempt — every fix-up is written into the summary as a host note.
"""

from __future__ import annotations

import pytest

from src.config.methodology import load_kernel
from src.config.methodology_gen import (
    MethodologyGenerator,
    _parse_and_validate,
)
from tests.test_methodology_gen import FakeProvider

_NO_ROLES_WITH_COLLISION = """\
name: food_delivery
description: Food delivery service
domain: food delivery
tags: [food, delivery]
aspects:
  - name: order_management
    title: Orders
    description: Customer orders
    element_types:
      - name: order
        title: Order
        parent: null
        attributes:
          - name: status
            type: string
            title: Order status
          - name: total
            type: number
            title: Total
    relationship_types: []
roles: []
"""

_WITH_ROLES = """\
name: food_delivery
description: Food delivery service
domain: food delivery
tags: [food, delivery]
aspects:
  - name: order_management
    title: Orders
    description: Customer orders
    element_types:
      - name: order
        title: Order
        parent: null
        attributes: []
    relationship_types: []
roles:
  - name: dispatcher
    title: Dispatcher
    description: Plans courier routes
    skills: [system_analyst, telepathy]
    aspects: [order_management, no_such_aspect]
    analysis: true
"""


def test_core_field_collision_is_renamed_and_noted() -> None:
    notes: list[str] = []
    methodology, error = _parse_and_validate(
        _NO_ROLES_WITH_COLLISION, load_kernel(), notes, final_attempt=True
    )
    assert error is None and methodology is not None
    order = next(
        et
        for a in methodology.aspects
        if a.name == "order_management"
        for et in a.element_types
    )
    names = [attr.name for attr in order.attributes]
    assert "status" not in names
    assert "order_status" in names and "total" in names
    assert any("renamed to 'order_status'" in n for n in notes)


def test_missing_roles_is_retried_then_falls_back() -> None:
    notes: list[str] = []
    methodology, error = _parse_and_validate(
        _NO_ROLES_WITH_COLLISION, load_kernel(), notes
    )
    assert methodology is None and error is not None and "roles" in error

    methodology, error = _parse_and_validate(
        _NO_ROLES_WITH_COLLISION, load_kernel(), notes, final_attempt=True
    )
    assert error is None and methodology is not None
    assert [r.name for r in methodology.roles] == ["analyst"]
    assert methodology.roles[0].analysis is True
    assert methodology.roles[0].aspects == ["order_management"]
    assert any("fallback role" in n for n in notes)


def test_unknown_skills_and_aspects_are_dropped_not_fatal() -> None:
    notes: list[str] = []
    methodology, error = _parse_and_validate(_WITH_ROLES, load_kernel(), notes)
    assert error is None and methodology is not None
    role = methodology.roles[0]
    assert role.skills == ["system_analyst"]
    assert role.aspects == ["order_management"]
    assert any("telepathy" in n for n in notes)
    assert any("no_such_aspect" in n for n in notes)


@pytest.mark.asyncio
async def test_generate_retries_for_roles_and_reports_notes() -> None:
    provider = FakeProvider([_NO_ROLES_WITH_COLLISION, _WITH_ROLES])
    result = await MethodologyGenerator(provider).generate("food delivery")
    assert len(provider.calls) == 2
    retry_prompt = provider.calls[1]["messages"][-1].content
    assert "roles" in retry_prompt
    assert "dispatcher" in result.summary
    assert "host notes" in result.summary and "telepathy" in result.summary


@pytest.mark.asyncio
async def test_generate_falls_back_when_model_never_proposes_roles() -> None:
    provider = FakeProvider([_NO_ROLES_WITH_COLLISION])
    result = await MethodologyGenerator(provider).generate("food delivery")
    assert [r.name for r in result.methodology.roles] == ["analyst"]
    assert "order_status" in result.yaml_text
    assert "fallback role" in result.summary
