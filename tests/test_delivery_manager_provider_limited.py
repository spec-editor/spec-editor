"""COM-089 AC-2 under the root test suite — an allowed alternative is used at
once, without waiting for ``reset_at``, and a candidate that is limited
itself is skipped.

Fixtures are shared with :mod:`tests.test_delivery_manager_provider_limit`;
the delivery manager is reached through :func:`plugin_symbol`.


"""

from __future__ import annotations

from src.tracing import implements_module
from tests.test_delivery_manager_provider_limit import (  # noqa: F401
    _clean_journal_cache,
    events,
    failed_payload,
    manager,
    pause_for,
    plan_id,
    project,
    queue,
    storage,
    symbol,
    write_registry,
)

implements_module("COM-089")


async def _consume(queue) -> None:
    """A worker claims the re-issued task and fails it, freeing the slot."""
    task_result = symbol("task_queue", "TaskResult")
    claims = queue.subscribe("coding")
    for _ in await queue.pending("coding"):
        task = await anext(claims)
        await queue.ack(
            task, task_result(task_id=task.task_id, role="coding", status="failed")
        )
    await claims.aclose()


async def test_reroute_alternative_is_used_without_waiting_for_the_reset(
    project, queue, manager, plan_id
):
    write_registry(project)

    outcome = await manager.handle(failed_payload(plan_id, attempt=2))

    assert outcome.action == "provider_rerouted"
    # No pause: the role keeps working on the alternative right away.
    assert pause_for(project, "coding") is None
    assert not events(project, "provider/rate_limited")
    pending = await queue.pending("coding")
    assert len(pending) == 1
    assert (pending[0].payload["provider"], pending[0].payload["model"]) == (
        "claude-code",
        "opus",
    )
    assert pending[0].payload["attempt"] == 2
    rerouted = events(project, "provider/rerouted")
    assert len(rerouted) == 1
    assert rerouted[0]["from_provider"] == "claude-code"
    assert rerouted[0]["to_provider"] == "claude-code"
    assert rerouted[0]["task_id"] == "T1"


async def test_reroute_alternative_skips_a_candidate_that_is_limited_itself(
    project, queue, manager, plan_id
):
    write_registry(project)
    await manager.handle(failed_payload(plan_id))
    await _consume(queue)

    # opus hits a limit too and sonnet is still parked: only the other
    # provider is left.
    outcome = await manager.handle(failed_payload(plan_id, model="opus"))

    assert outcome.action == "provider_rerouted"
    pending = await queue.pending("coding")
    assert (pending[-1].payload["provider"], pending[-1].payload["model"]) == (
        "opencode",
        "deepseek-chat",
    )
    assert pending[-1].payload["attempt"] == 1
    assert len(events(project, "provider/rerouted")) == 2
