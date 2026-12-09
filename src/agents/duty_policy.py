"""Policy-driven remedies of the duty-coordinator, the primary on-duty.

Dependencies are injected so every remedy is testable without live effects.







"""

from collections.abc import Callable, Iterable
from functools import partial
from typing import Any

from src.agents.duty_runtime import (
    REFUSED_CHECKS_HOLD,
    Emit,
    apply_duty_action,
)
from src.tracing import implements, implements_module

implements_module(
    "COM-1750", "COM-1751", "COM-1752", "COM-1753", "COM-1754", "COM-1755"
)


MAX_FAILURES = 2


class DutyState:
    """Per-process memory: one action per fault, failures, escalations."""

    def __init__(self) -> None:
        self.acted: set[str] = set()
        self.failures: dict[str, int] = {}
        self.escalated: set[str] = set()
        self.proposals: set[str] = set()


def enabled_classes(policy: dict[str, Any] | None) -> set[str]:
    """Classes the owner switched on in the duty policy element."""
    return {c for c, on in ((policy or {}).get("classes") or {}).items() if on is True}


@implements("COM-1750")
def apply_policy_remedy(
    cls: str,
    fault: str,
    *,
    policy: dict[str, Any] | None,
    state: DutyState,
    before: Callable[[], Any],
    do: Callable[[], Any],
    after: Callable[[], Any],
    emit: Emit,
    ask_operator: Callable[[str], None],
    put_inbox: Callable[[str], None],
) -> str:
    """

    Disabled class: dry-run, duty/action-proposed only. Enabled class: one
    duty/action per fault. The second failure for one fault escalates once to
    the operator session (second check) and once to Inbox.
    """
    key = f"{cls}|{fault}"
    if key in state.acted:
        return "already-acted"
    if key in state.escalated:
        return "escalated"
    try:
        result = apply_duty_action(
            cls,
            fault,
            kind=cls,
            owner_enabled=cls in enabled_classes(policy),
            before=before,
            do=do,
            after=after,
            emit=emit,
            ask=lambda _text: None,
            open_proposals=state.proposals,
        )
    except Exception as exc:
        n = state.failures[key] = state.failures.get(key, 0) + 1
        if n >= MAX_FAILURES:
            state.escalated.add(key)
            text = f"duty remedy {cls} failed {n} times for {fault}: {exc}"
            ask_operator(text)
            put_inbox(text)
            return "escalated"
        return "failed"
    if result == "applied":
        state.acted.add(key)
    return result


@implements("COM-1751", note="restart when pushes of any worker role were held")
def restart_loop_remedy(
    loop: dict[str, Any], restart: Callable[[], Any], **kw: Any
) -> str:
    """
    for no_live_worker for 5 minutes or the loop heartbeat is older than 5
    minutes."""
    snap: dict[str, Any] = dict(loop)
    return apply_policy_remedy(
        "restart-loop",
        "loop",
        before=lambda: dict(snap),
        do=restart,
        after=lambda: {**snap, "held_no_live_worker_s": 0, "heartbeat_age_s": 0},
        **kw,
    )


def _stopped(loop: dict[str, Any]) -> dict[str, Any]:
    return {**loop, "stopped": True}


@implements("COM-1752", note="one action per orphaned .release-check loop;")
def stop_stale_stand_loops(
    loops: Iterable[dict[str, Any]], stop: Callable[[dict[str, Any]], Any], **kw: Any
) -> list[str]:
    """
    younger loops and loops with a live parent are left alone."""
    from src.agents.duty_runtime import remedy_is_bounded

    out = []
    for loop in loops:
        if not remedy_is_bounded("stop-stale-stand-loops", loop):
            continue
        out.append(
            apply_policy_remedy(
                "stop-stale-stand-loops",
                str(loop["pid"]),
                before=partial(dict, loop),
                do=partial(stop, loop),
                after=partial(_stopped, loop),
                **kw,
            )
        )
    return out


@implements("COM-1753", note="release_checks: newest last, True = refused.")
def hold_promotions(
    release_checks: Iterable[bool],
    *,
    hold_value: Any,
    set_interval: Callable[[Any], Any],
    get_interval: Callable[[], Any],
    **kw: Any,
) -> str | None:
    """
    After 2 consecutive refusals the promotion interval goes to the hold value,
    with one action and one Inbox note."""
    run = 0
    for refused in reversed(list(release_checks)):
        if not refused:
            break
        run += 1
    if run < REFUSED_CHECKS_HOLD:
        return None
    put_inbox = kw["put_inbox"]
    snap = {"consecutive_refused": run, "interval": get_interval()}

    def do() -> None:
        set_interval(hold_value)
        put_inbox(f"Promotions held after {run} refused release checks")

    return apply_policy_remedy(
        "hold-promotions",
        "release-checks",
        before=lambda: dict(snap),
        do=do,
        after=get_interval,
        **kw,
    )


@implements("COM-1754", note="answered questions of closed or deprecated")
def consume_closed_source_answers(
    answered: Iterable[dict[str, Any]],
    consume: Callable[[str], Any],
    **kw: Any,
) -> str | None:
    """
    sources are consumed once; consumed ids are not pushed again."""
    ids = [q["id"] for q in answered if q.get("source_closed")]
    if not ids:
        return None
    return apply_policy_remedy(
        "consume-closed-source-answers",
        ",".join(sorted(ids)),
        before=lambda: {"answered_closed": sorted(ids)},
        do=lambda: [consume(i) for i in ids],
        after=lambda: {"consumed": sorted(ids)},
        **kw,
    )


@implements("COM-1755", note="a gate incident moves that gate to advisory, with")
def gate_advisory_remedy(
    gate: str,
    *,
    get_mode: Callable[[], str],
    set_mode: Callable[[str, str], Any],
    **kw: Any,
) -> str:
    """
    one action and one Inbox note."""
    mode = get_mode()

    def do() -> None:
        set_mode(gate, "advisory")
        kw["put_inbox"](f"Gate {gate} moved to advisory after an incident")

    return apply_policy_remedy(
        "gate-advisory",
        gate,
        before=lambda: {"gate": gate, "mode": mode},
        do=do,
        after=lambda: {"gate": gate, "mode": get_mode()},
        **kw,
    )
