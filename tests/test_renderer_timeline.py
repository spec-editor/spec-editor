"""Mermaid timeline diagrams must survive titles with ``:``/``;``/``#``
(found on the real project: SRC-001's title ends with a colon and broke the
Diagram view with "Parse error … got 'INVALID'").

Also (task B1, 2026-09-19): a timeline used to emit ONE PERIOD PER ELEMENT
inside each aspect section, so a 41-element "sources" aspect rendered as a
41-column strip with unreadable labels (Mermaid timeline lays periods out
horizontally and events vertically under each period). Periods are now the
element TYPES (``element_type``), ordered by count desc, and the events
listed under each period are the elements ("ID – title").
"""

from __future__ import annotations

from src.view.renderer import MermaidRenderer


def _els(
    n: int = 2, aspect: str = "sources", element_type: str = "source"
) -> list[dict]:
    return [
        {
            "id": f"SRC-{i:03d}",
            "aspect": aspect,
            "element_type": element_type,
            "title": f"item {i}: with; bad #chars",
        }
        for i in range(1, n + 1)
    ]


def _period_lines(out: str) -> list[str]:
    """Lines that start a new period (carry a period label before " : ")."""
    return [
        l
        for l in out.splitlines()
        if l.startswith("    ") and " : " in l and not l.strip().startswith(":")
    ]


def _continuation_lines(out: str) -> list[str]:
    """Lines that continue the previous period (bare ``: event``)."""
    return [l for l in out.splitlines() if l.strip().startswith(": ")]


def test_timeline_periods_are_element_types_not_one_per_element() -> None:
    # 3 elements, all the same type -> ONE period column, 3 events under it,
    # not 3 separate periods (the bug this task fixes).
    out = MermaidRenderer()._build_timeline(_els(3, element_type="bug"))
    lines = out.splitlines()
    assert lines[0] == "timeline"
    assert "  section sources" in lines

    periods = _period_lines(out)
    assert len(periods) == 1
    period_label = periods[0].strip().split(" : ", 1)[0]
    assert period_label == "bug"

    continuations = _continuation_lines(out)
    assert len(continuations) == 2  # 2 more events for the same "bug" period

    # Every event line (period-opening or continuation) carries "ID – title".
    for line in periods + continuations:
        _, _, event = line.strip().partition(":")
        event = event.strip()
        assert event.startswith("SRC-")
        assert "–" in event
        assert ":" not in event and ";" not in event and "#" not in event


def test_timeline_orders_periods_by_count_descending() -> None:
    elements = _els(1, element_type="rare") + _els(5, element_type="common")
    # Fix up ids so they don't collide across the two groups.
    for i, e in enumerate(elements):
        e["id"] = f"SRC-{i:03d}"

    out = MermaidRenderer()._build_timeline(elements)
    periods = _period_lines(out)
    labels = [l.strip().split(" : ", 1)[0] for l in periods]
    assert labels == ["common", "rare"]


def test_timeline_falls_back_to_other_for_missing_element_type() -> None:
    out = MermaidRenderer()._build_timeline(
        [{"id": "SRC-001", "aspect": "sources", "title": "x"}]
    )
    periods = _period_lines(out)
    assert periods[0].strip().split(" : ", 1)[0] == "other"


def test_timeline_caps_events_per_period_with_overflow_marker() -> None:
    # 15 elements of the same type: cap at 12 shown + a "+3 more" event.
    out = MermaidRenderer()._build_timeline(_els(15, element_type="bug"))
    periods = _period_lines(out)
    continuations = _continuation_lines(out)
    assert len(periods) == 1
    assert len(continuations) == 12  # 11 real events + the "+N more" line
    assert continuations[-1].strip() == ": +3 more"


def test_timeline_caps_a_section_with_an_overflow_marker() -> None:
    # 45 elements across two types; the section-wide cap (30) still applies
    # as a TOTAL across all periods, same semantics as before this task.
    out = MermaidRenderer()._build_timeline(
        _els(20, element_type="alpha")
        + [
            {
                "id": f"SRC-B{i:03d}",
                "aspect": "sources",
                "element_type": "beta",
                "title": f"b {i}",
            }
            for i in range(1, 26)
        ]
    )
    periods = _period_lines(out)
    continuations = _continuation_lines(out)
    total_event_lines = len(periods) + len(continuations)
    # 30 total events/overflow-markers max for the section.
    assert (
        total_event_lines <= MermaidRenderer._TIMELINE_MAX_PER_SECTION + 2
    )  # +1 "+N more" per period at most
    assert any(
        l.strip().startswith(": +") or " : +" in l for l in periods + continuations
    )


def test_timeline_notes_entirely_dropped_types_once_section_cap_is_hit() -> None:
    # 4 types, processed largest-count first: alpha(15) and beta(15) alone
    # exhaust 26 of the 30-event section cap (12 shown + 1 "+more" marker
    # each), gamma(4) exactly fills the remaining 4 slots, and delta(3) is
    # left with zero budget — it must not vanish silently; it gets folded
    # into a trailing summary line instead of being dropped with no trace.
    def _group(etype: str, n: int) -> list[dict]:
        return [
            {
                "id": f"SRC-{etype}{i:03d}",
                "aspect": "sources",
                "element_type": etype,
                "title": f"{etype} {i}",
            }
            for i in range(n)
        ]

    elements = (
        _group("alpha", 15)
        + _group("beta", 15)
        + _group("gamma", 4)
        + _group("delta", 3)
    )
    out = MermaidRenderer()._build_timeline(elements)
    periods = _period_lines(out)
    labels = [l.strip().split(" : ", 1)[0] for l in periods]
    assert labels == ["alpha", "beta", "gamma"]
    assert "delta" not in labels  # exhausted by alpha/beta/gamma before delta's turn
    assert out.splitlines()[-1].strip() == ": +3 more (1 more type)"


def test_timeline_labels_are_sanitized() -> None:
    out = MermaidRenderer()._build_timeline(_els(2))
    for line in out.splitlines():
        if " : " not in line and not line.strip().startswith(":"):
            continue
        _, _, label = line.strip().partition(":")
        label = label.strip()
        assert ":" not in label and ";" not in label and "#" not in label
        assert "\n" not in label


def test_timeline_truncates_long_titles() -> None:
    long = {
        "id": "SRC-1",
        "aspect": "sources",
        "element_type": "source",
        "title": "x" * 200,
    }
    out = MermaidRenderer()._build_timeline([long])
    line = out.splitlines()[-1]
    _, _, event = line.strip().partition(":")
    _id, _, title = event.strip().partition("–")
    title = title.strip()
    assert len(title) <= 40 and title.endswith("…")


def test_timeline_empty_title_falls_back_to_id() -> None:
    out = MermaidRenderer()._build_timeline(
        [{"id": "SRC-1", "aspect": "sources", "element_type": "source", "title": ""}]
    )
    line = out.splitlines()[-1]
    assert "SRC-1 – SRC-1" in line
