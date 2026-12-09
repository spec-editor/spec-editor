"""Live evidence carries the revision of the build that emitted it (SRC-BUG-1687).

A server or loop restarted by a release gets no SPEC_EDITOR_REVISION and a pinned build has no
.git, so every event was stamped "unknown"; the evidence check also read ``revision`` while
operation events carry ``build_revision``. No live signal could ever match a promotion.
"""

from src import tracing
from src.config.live_signals import read_operation_history
from src.journal.models import JournalEvent
from src.storage.models import Element
from src.tracing import verifies

REVISION = "3a75890d1787f837a73460f203cbad89d5c4c33e4c811abfa80d462f562f3af7"


@verifies(
    "COM-2523",
    note="Without SPEC_EDITOR_REVISION a pinned build stamps its revision directory.",
)
def test_pinned_build_stamps_its_directory_revision(tmp_path, monkeypatch):
    """"""
    module = (
        tmp_path / "builds" / "project" / "revisions" / REVISION / "src" / "tracing.py"
    )
    module.parent.mkdir(parents=True)
    module.write_text("")
    monkeypatch.delenv("SPEC_EDITOR_REVISION", raising=False)
    monkeypatch.setattr(tracing, "__file__", str(module))
    assert tracing.stamp_build_revision() == REVISION


@verifies("COM-2523", note="SPEC_EDITOR_REVISION set by a launcher is used as before.")
def test_environment_revision_still_wins(tmp_path, monkeypatch):
    """"""
    module = (
        tmp_path / "builds" / "project" / "revisions" / REVISION / "src" / "tracing.py"
    )
    monkeypatch.setenv("SPEC_EDITOR_REVISION", "from-env")
    monkeypatch.setattr(tracing, "__file__", str(module))
    assert tracing.stamp_build_revision() == "from-env"


@verifies(
    "COM-2397",
    note="An operation event stamped with build_revision is live evidence of its promotion.",
)
def test_operation_event_with_build_revision_matches_its_promotion(
    tmp_path, monkeypatch
):
    """"""
    monkeypatch.setattr(tracing, "_operation_registry", {"COM-1407.run": lambda: None})
    rows = [
        {
            "seq": 7,
            "ts": "2026-11-18T03:02:48+00:00",
            "element_id": "COM-1407",
            "event": "op/finished",
            "operation": "run",
            "host": "HOST-local",
            "origin": "live",
            "outcome": None,
            "payload": {"build_revision": REVISION},
        }
    ]

    def query_runtime(project_path, **kwargs):
        return {"events": rows, "next_cursor": None}

    monkeypatch.setattr("src.mcp.runtime_tools.query_runtime", query_runtime)
    history = [
        e
        for e in read_operation_history(tmp_path, "COM-1407")
        if e.payload.get("_observation_store")
    ]
    assert [e.payload["build_revision"] for e in history] == [REVISION]
    promotion = JournalEvent(
        seq=1,
        ts="2026-11-18T01:33:32+00:00",
        kind="delivery/blue-promoted",
        elements=["COM-1407"],
        env="live",
        payload={"revision": REVISION, "element_ids": ["COM-1407"]},
    )
    element = Element(
        id="COM-1407", aspect="modules", element_type="component", title="Runtime"
    )
    monkeypatch.setattr(tracing, "current_code_fingerprint", lambda address: "fp")
    live_mark = {
        "element_id": "COM-1407",
        "operation": "run",
        "outcome": "ok",
        "code_fingerprint": "fp",
        "level": "live",
    }
    assert (
        tracing.derive_live_evidence(element, promotion, history, marks=[live_mark])[
            "verdict"
        ]
        == "confirmed"
    )


def test_migrate_live_evidence_deletes_only_key_lines(tmp_path):
    from src.config.live_signals import migrate_live_evidence

    aspect = tmp_path / "aspects" / "a"
    aspect.mkdir(parents=True)
    f = aspect / "X-1.md"
    raw = b"---\r\nid: X-1\r\nlive_signal:\r\n  kpi: a\r\n\r\ntitle: T\r\n---\r\nbody  \r\nend"
    f.write_bytes(raw)
    assert migrate_live_evidence(tmp_path) == ["aspects/a/X-1.md"]
    assert f.read_bytes() == b"---\r\nid: X-1\r\n\r\ntitle: T\r\n---\r\nbody  \r\nend"
