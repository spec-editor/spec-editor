"""The web UI's first page load in small answers.

* ``inbox`` with ``answered_since`` is the owner's prepared feed: the
  server counts the open questions and sends them plus the ones answered
  inside the window, as short rows; ``get_question`` reads one in full.
* ``list_all_elements`` with ``fields="tree"`` sends only what a tree row
  shows; without it the answer is unchanged.
* The HTTP transport gzips a JSON-RPC answer for a client that asks.
"""

from __future__ import annotations

import gzip
import json
import shutil
from datetime import UTC, datetime, timedelta, timezone
from http.client import HTTPConnection
from pathlib import Path

import pytest

from src.agents.questions import QuestionList
from src.agents.tools import list_all_elements
from src.agents.tools_questions import get_question_tool, list_questions_tool
from src.config._data_path import data_path
from src.mcp.journal_tools import inbox
from src.mcp.server import MCPHandler, _accepts_gzip
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus, RelationshipEntry
from src.tracing import verifies
from tests.needs_plugin import NEEDS_PLUGIN
from tests.own_model import skip_without_own_model
from tests.test_mcp_server import _start_http_server, _wait_until_ready

_LONG = "Long question body. " * 40  # ~800 chars, like the live questions

NOW = datetime.now(UTC)  # COM-1829: the 4-hour team rule reads the real clock


def _iso(delta: timedelta) -> str:
    return (NOW - delta).isoformat()


def _write_questions(project: Path, rows: list[dict]) -> None:
    with open(project / "questions.jsonl", "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    (project / "questions.counter").write_text(str(len(rows)))


def _row(n: int, status: str, *, asked: timedelta, answered: timedelta | None) -> dict:
    return {
        "id": f"Q-{n:04d}",
        "agent": "analyst",
        "audience": "owner",
        "question": f"Question {n} first line\n{_LONG}",
        "options": ["yes", "no"],
        "status": status,
        "answer": "" if status == "open" else _LONG,
        "timestamp": _iso(asked),
        "category": "product",
        "source": f"SRC-{n:03d}",
        "context": {"doc": _LONG, "verdict_ref": f"V-{n}"},
        "answered_at": "" if answered is None else _iso(answered),
    }


@pytest.fixture
def feed_project(tmp_path: Path) -> Path:
    """2000 stored questions: 12 open, 3 answered inside the last 24 h, the
    rest answered/consumed/obsolete long before."""
    rows = []
    n = 0
    for _ in range(12):
        n += 1
        rows.append(_row(n, "open", asked=timedelta(days=3), answered=None))
    for status in ("answered", "consumed", "obsolete"):
        n += 1
        rows.append(
            _row(n, status, asked=timedelta(days=5), answered=timedelta(hours=2))
        )
    while n < 2000:
        n += 1
        status = ("answered", "consumed", "obsolete")[n % 3]
        rows.append(
            _row(n, status, asked=timedelta(days=40), answered=timedelta(days=30))
        )
    _write_questions(tmp_path, rows)
    return tmp_path


@verifies("COM-516", note="open_count and short rows (COM-516#AC-7).")
def test_inbox_feed_open_count_and_short_rows_in_window(feed_project: Path):
    """"""
    since = _iso(timedelta(hours=24))
    result = inbox(feed_project, answered_since=since)

    assert result["open_count"] == 12
    assert result["count"] == 15
    assert len(result["questions"]) == 15
    statuses = [q["status"] for q in result["questions"]]
    assert statuses.count("open") == 12
    for row in result["questions"]:
        assert "context" not in row
        assert "answer" not in row
        assert "\n" not in row["question"] and len(row["question"]) <= 300
        assert row["truncated"] is True
    assert len(json.dumps(result, ensure_ascii=False).encode("utf-8")) < 50_000


@verifies(
    "COM-516", note="a closed row without answered_at is windowed by its ask time."
)
def test_feed_falls_back_to_the_ask_time_for_rows_without_answered_at(tmp_path: Path):
    """

    Owner-addressed rows: a team row closed at an unknown time never reaches
    the owner's Inbox (SRC-779, COM-1829), which is not what this test is about.
    """
    old = _row(1, "answered", asked=timedelta(hours=1), answered=None)
    del old["answered_at"]
    older = _row(2, "answered", asked=timedelta(days=9), answered=None)
    for row in (old, older):
        row["audience"] = "owner"
    _write_questions(tmp_path, [old, older])

    result = inbox(tmp_path, answered_since=_iso(timedelta(hours=24)))

    assert [q["id"] for q in result["questions"]] == ["Q-0001"]
    assert result["open_count"] == 0


@verifies("COM-516", note="2000 stored questions, open_count server-side.")
def test_inbox_without_window_lists_open_short_rows(feed_project: Path):
    """"""
    result = inbox(feed_project)
    assert set(result) == {
        "for_role",
        "open_count",
        "open_count_owner",
        "open_count_team",
        "count",
        "questions",
        "waiting",
        "notices",
        "incoming",
        "incoming_count",
    }
    assert result["open_count"] == result["count"] == 12
    for row in result["questions"]:
        assert "context" not in row and "answer" not in row
        assert "\n" not in row["question"]


@verifies("COM-2001", note="#AC-1 — explicit correction, journal and owner feed.")
def test_stored_technical_audience_migration(tmp_path: Path):
    """"""
    from src.cli.commands_migrate import _migrate_stored_audience
    from src.journal.reader import JournalReader

    rows = [
        _row(n, "open", asked=timedelta(days=3), answered=None) for n in range(1, 10)
    ]
    rows[0]["category"] = "technical"
    rows[1]["question"] = "[team:delivery] Choose how to proceed"
    rows[2]["context"]["routing_tags"] = [None, 42, "team:analysis"]
    rows[3]["context"]["routing_tags"] = ["team"]
    rows[5].update(
        category="technical",
        status="answered",
        answer="yes",
        answered_at=_iso(timedelta(hours=1)),
    )
    rows[6].update(category="technical", audience="team")
    rows[7]["context"]["routing_tags"] = ["teamwork", "teammate:design"]
    rows[8]["question"] = "Should we display a [team:delivery] label?"
    _write_questions(tmp_path, rows)
    questions_path = tmp_path / "questions.jsonl"
    before = questions_path.read_bytes()
    counter = (tmp_path / "questions.counter").read_bytes()
    corrected_ids = [f"Q-{n:04d}" for n in (1, 2, 3, 4)]

    # Reading the feed does not implicitly migrate stored data (REQ-010).
    assert inbox(tmp_path)["open_count"] == 7
    assert questions_path.read_bytes() == before
    output = []
    _migrate_stored_audience(
        tmp_path,
        dry_run=True,
        emit=lambda kind, message: output.append((kind, message)),
    )
    assert output == [("WOULD", "question audience — 4 question(s) to correct")]
    assert questions_path.read_bytes() == before
    reader = JournalReader(tmp_path)
    assert list(reader.iter_events(kinds=["question/migrated"])) == []

    assert QuestionList(tmp_path).migrate_stored_audience() == corrected_ids
    stored = [json.loads(line) for line in questions_path.read_text().splitlines()]
    assert stored == [
        {**row, "audience": "team"} if row["id"] in corrected_ids else row
        for row in rows
    ]
    assert (tmp_path / "questions.counter").read_bytes() == counter
    [event] = reader.iter_events(kinds=["question/migrated"])
    assert event.payload["migration"] == "stored_audience"
    assert event.payload["questions"] == corrected_ids

    for role in ("", "human", "operator"):
        for since in ("", _iso(timedelta(hours=24))):
            feed = inbox(tmp_path, for_role=role, answered_since=since)
            expected_ids = ["Q-0005", "Q-0008", "Q-0009"]
            if since:
                expected_ids.insert(1, "Q-0006")
            assert [q["id"] for q in feed["questions"]] == expected_ids
            assert feed["open_count"] == feed["open_count_owner"] == 3
            assert feed["open_count_team"] == 5

    after = questions_path.read_bytes()
    modified_at = questions_path.stat().st_mtime_ns
    events = list(reader.iter_events())
    assert QuestionList(tmp_path).migrate_stored_audience() == []
    assert questions_path.read_bytes() == after
    assert questions_path.stat().st_mtime_ns == modified_at
    assert (tmp_path / "questions.counter").read_bytes() == counter
    assert list(reader.iter_events()) == events


@pytest.mark.parametrize(
    "stored_audience",
    ["owner", "", "operator", None],
    ids=["owner", "empty", "operator", "missing"],
)
def test_stored_audience_migration_uses_persisted_audience(
    tmp_path: Path, stored_audience
):
    """COM-2001: correct the stored value even when the model defaults to team."""
    row = _row(1, "open", asked=timedelta(days=3), answered=None)
    row["category"] = "technical"
    if stored_audience is None:
        del row["audience"]
    else:
        row["audience"] = stored_audience
    _write_questions(tmp_path, [row])

    assert QuestionList(tmp_path).migrate_stored_audience() == ["Q-0001"]
    assert json.loads((tmp_path / "questions.jsonl").read_text()) == {
        **row,
        "audience": "team",
    }
    assert inbox(tmp_path)["open_count"] == 0


def test_refused_analysis_title_travels_on_the_short_row(tmp_path: Path):
    row = _row(1, "open", asked=timedelta(hours=1), answered=None)
    row["context"] = {
        "refused_question": {
            "title": "Analysis of SRC-001 refused",
            "raw": {"x": _LONG},
        }
    }
    _write_questions(tmp_path, [row])

    [short] = inbox(tmp_path, answered_since=_iso(timedelta(hours=1)))["questions"]
    assert short["title"] == "Analysis of SRC-001 refused"


@pytest.mark.asyncio
async def test_get_question_reads_one_question_in_full(feed_project: Path):
    result = await get_question_tool(str(feed_project), "Q-0013")

    assert result["status"] == "ok"
    q = result["question"]
    assert q["id"] == "Q-0013"
    assert q["question"] == f"Question 13 first line\n{_LONG}"
    assert q["answer"] == _LONG
    assert q["context"] == {"doc": _LONG, "verdict_ref": "V-13"}

    missing = await get_question_tool(str(feed_project), "Q-9999")
    assert missing["status"] == "error"


@pytest.mark.asyncio
async def test_list_questions_for_agents_is_unchanged(feed_project: Path):
    result = await list_questions_tool(str(feed_project))
    assert set(result) == {"count", "questions"}
    assert result["count"] == 12
    assert "context" not in result["questions"][0]


def test_answering_stamps_answered_at_and_lands_in_the_feed(
    tmp_path: Path, bound_project
):
    ql = QuestionList(tmp_path)
    asked = ql.ask(
        agent="analyst", question="Ship it?", options=["yes", "no"], audience="owner"
    )
    before = datetime.now(UTC) - timedelta(seconds=1)
    ql.answer(asked.id, "yes")
    ql.mark_consumed(asked.id)

    stored = ql.get(asked.id)
    assert stored is not None and stored.status == "consumed"
    assert datetime.fromisoformat(stored.answered_at) >= before

    feed = inbox(tmp_path, answered_since=before.isoformat())
    assert [q["id"] for q in feed["questions"]] == [asked.id]
    assert feed["open_count"] == 0


def test_feed_and_get_question_through_the_mcp_tool_surface(feed_project: Path):
    shutil.copy(
        data_path("methodologies/waterfall.yaml"), feed_project / "methodology.yaml"
    )
    handler = MCPHandler(project_path=feed_project, writable=False)

    def call(name: str, args: dict) -> dict:
        res = handler.handle_request("tools/call", {"name": name, "arguments": args})
        assert "isError" not in res, res
        return json.loads(res["content"][0]["text"])

    feed = call("inbox", {"answered_since": _iso(timedelta(hours=24))})
    assert feed["open_count"] == 12 and feed["count"] == 15
    full = call("get_question", {"question_id": "Q-0001"})
    assert full["question"]["context"]["verdict_ref"] == "V-1"


@pytest.mark.parametrize(
    ("role", "open_ids", "recent_ids", "counts"),
    [
        ("", [1, 3], [4, 5], (2, 1)),
        ("operator", [1, 3], [4, 5], (2, 1)),
        ("human", [1, 3], [4, 5], (2, 1)),
        ("coding", [1, 2], [4], (1, 1)),
        ("review", [3], [5], (1, 0)),
        ("unknown-role", [], [], (0, 0)),
    ],
)
@pytest.mark.parametrize(
    "with_window", [False, True], ids=["open-only", "answered-since"]
)
@verifies("COM-516", note="role counts exclude recent answers; cutoff is inclusive.")
def test_inbox_role_and_answer_cutoff_through_mcp(
    tmp_path: Path, role, open_ids, recent_ids, counts, with_window
):
    """

    Questions were asked days ago, so inclusion must use their answer time.
    An offset timestamp at the cutoff represents the same instant as UTC.
    """
    rows = [
        _row(n, status, asked=timedelta(days=3), answered=closed)
        for n, status, closed in [
            (1, "open", None),
            (2, "open", None),
            (3, "open", None),
            (4, "answered", timedelta(hours=24)),
            (5, "consumed", timedelta(hours=1)),
            (6, "obsolete", timedelta(hours=24, microseconds=1)),
        ]
    ]
    for row in rows:
        row["agent"] = "review" if row["id"] in ("Q-0003", "Q-0005") else "coding"
        row["audience"] = "team" if row["id"] == "Q-0002" else "owner"
    # COM-1862: a recent team question stays with its role, outside the owner's feed.
    rows[1]["timestamp"] = _iso(timedelta(hours=1))
    rows[3]["answered_at"] = (
        (NOW - timedelta(hours=24)).astimezone(timezone(timedelta(hours=3))).isoformat()
    )
    _write_questions(tmp_path, rows)
    shutil.copy(
        data_path("methodologies/waterfall.yaml"), tmp_path / "methodology.yaml"
    )
    handler = MCPHandler(project_path=tmp_path, writable=False)
    before = (tmp_path / "questions.jsonl").read_bytes()
    args = {"for_role": role}
    if with_window:
        args["answered_since"] = _iso(timedelta(hours=24))

    response = handler.handle_request(
        "tools/call", {"name": "inbox", "arguments": args}
    )

    assert "isError" not in response, response
    result = json.loads(response["content"][0]["text"])
    expected = open_ids + (recent_ids if with_window else [])
    assert [q["id"] for q in result["questions"]] == [f"Q-{n:04d}" for n in expected]
    assert result["for_role"] == role
    assert result["count"] == len(expected)
    assert (result["open_count_owner"], result["open_count_team"]) == counts
    assert result["open_count"] == (
        counts[0] if role in ("", "operator", "human") else sum(counts)
    )
    assert all("context" not in q and "answer" not in q for q in result["questions"])
    assert (tmp_path / "questions.jsonl").read_bytes() == before


@verifies("COM-516", note="compact list rows and lossless per-question retrieval.")
def test_inbox_long_unicode_preview_and_full_question_through_mcp(tmp_path: Path):
    """"""
    row = _row(1, "answered", asked=timedelta(days=3), answered=timedelta(hours=1))
    row["question"] = (
        "\u0412\u043e\u043f\u0440\u043e\u0441? " * 80
        + "\nFull details that belong in get_question."
    )
    _write_questions(tmp_path, [row])
    shutil.copy(
        data_path("methodologies/waterfall.yaml"), tmp_path / "methodology.yaml"
    )
    handler = MCPHandler(project_path=tmp_path, writable=False)

    def call(name, args):
        response = handler.handle_request(
            "tools/call", {"name": name, "arguments": args}
        )
        assert "isError" not in response, response
        return json.loads(response["content"][0]["text"])

    result = call("inbox", {"answered_since": _iso(timedelta(hours=24))})
    [preview] = result["questions"]
    assert result["open_count"] == 0
    assert preview["question"].startswith(
        "\u0412\u043e\u043f\u0440\u043e\u0441? \u0412\u043e\u043f\u0440\u043e\u0441?"
    )
    assert len(preview["question"]) <= 300
    assert "\n" not in preview["question"]
    assert preview["truncated"] is True
    assert "context" not in preview and "answer" not in preview
    full = call("get_question", {"question_id": row["id"]})
    assert full["status"] == "ok"
    assert full["question"]["question"] == row["question"]
    assert full["question"]["context"] == row["context"]
    assert full["question"]["answer"] == row["answer"]


# ── list_all_elements(fields="tree") ─────────────────────────────────


def _storage(tmp_path: Path) -> FilesystemStorage:
    shutil.copy(
        data_path("methodologies/waterfall.yaml"), tmp_path / "methodology.yaml"
    )
    (tmp_path / "source").mkdir(exist_ok=True)
    storage = FilesystemStorage(tmp_path)
    storage.write_element(
        Element(
            id="REQ-001",
            aspect="requirements",
            element_type="requirement",
            title="Linked",
            status=ElementStatus.REVIEWED,
            tags=["perf"],
            derived_from=["REQ-002"],
            relationships={
                "implements": [RelationshipEntry(role="implements", target="REQ-002")],
            },
        )
    )
    storage.write_element(
        Element(
            id="REQ-002",
            aspect="requirements",
            element_type="requirement",
            title="Target",
            status=ElementStatus.DRAFT,
        )
    )
    return storage


_TREE_KEYS = {
    "id",
    "title",
    "status",
    "element_type",
    "aspect",
    "parent",
    "children",
    "is_unlinked",
    "has_suspect_relationships",
}


@pytest.mark.asyncio
async def test_tree_fields_leave_out_links_tags_and_coverage(tmp_path: Path):
    storage = _storage(tmp_path)

    tree = await list_all_elements(storage, fields="tree")

    assert tree["total"] == 2
    assert {"unlinked_count", "suspect_count"} <= set(tree)
    for el in tree["elements"]:
        assert set(el) <= _TREE_KEYS
        assert {"id", "title", "status", "aspect"} <= set(el)
        # a key holding its default is left out
        assert all(v not in (False, None, [], "") for v in el.values())
        for dropped in (
            "relationships",
            "tags",
            "covered_by",
            "derived_from",
            "attributes",
        ):
            assert dropped not in el


@pytest.mark.asyncio
async def test_without_fields_the_answer_is_unchanged(tmp_path: Path):
    storage = _storage(tmp_path)

    default = await list_all_elements(storage)
    explicit = await list_all_elements(storage, fields="")

    assert default == explicit
    req1 = next(e for e in default["elements"] if e["id"] == "REQ-001")
    assert req1["relationships"]["implements"][0]["target"] == "REQ-002"
    assert req1["tags"] == ["perf"]
    assert {"derived_from", "covered_by"} <= set(req1)
    assert all("attributes" not in e for e in default["elements"])


_REPO = Path(__file__).resolve().parent.parent


@pytest.mark.asyncio
@skip_without_own_model
@verifies("REQ-050", note="the tree list of this project's model leaves out")
async def test_list_all_elements_tree_fields_size_on_this_project():
    """
    the edges and stays under the 500,000-byte lazy-children trigger."""
    storage = FilesystemStorage(_REPO)

    tree = await list_all_elements(storage, fields="tree")
    size = len(json.dumps(tree, ensure_ascii=False).encode("utf-8"))
    print(f"list_all_elements(fields='tree'): {tree['total']} elements, {size} bytes")

    assert tree["total"] > 0
    for el in tree["elements"]:
        for dropped in (
            "relationships",
            "tags",
            "covered_by",
            "derived_from",
            "attributes",
        ):
            assert dropped not in el
    assert size < 500_000


# ── gzip on the HTTP transport ───────────────────────────────────────


def test_accept_encoding_parsing():
    assert _accepts_gzip("gzip, deflate, br")
    assert _accepts_gzip("br;q=1.0, gzip;q=0.8")
    assert not _accepts_gzip("gzip;q=0")
    assert not _accepts_gzip("deflate, br")
    assert not _accepts_gzip(None)


def _post(port: int, body: dict, headers: dict) -> tuple[dict, bytes]:
    conn = HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request(
            "POST",
            "/mcp",
            json.dumps(body),
            {"Content-Type": "application/json", **headers},
        )
        resp = conn.getresponse()
        return dict(resp.getheaders()), resp.read()
    finally:
        conn.close()


def test_http_answer_is_gzipped_only_when_the_client_asks(
    tmp_path: Path, loopback_listener
):
    storage = _storage(tmp_path)
    for i in range(3, 40):
        storage.write_element(
            Element(
                id=f"REQ-{i:03d}",
                aspect="requirements",
                element_type="requirement",
                title=f"Requirement {i} with a reasonably long title",
                status=ElementStatus.DRAFT,
            )
        )
    handler = MCPHandler(project_path=tmp_path, writable=False)
    server, thread, port = _start_http_server(handler)
    call = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "list_all_elements", "arguments": {}},
    }
    try:
        _wait_until_ready(port)
        plain_headers, plain = _post(port, call, {})
        gz_headers, packed = _post(port, call, {"Accept-Encoding": "gzip, deflate"})
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    assert "Content-Encoding" not in plain_headers
    assert int(plain_headers["Content-Length"]) == len(plain)
    assert gz_headers["Content-Encoding"] == "gzip"
    assert int(gz_headers["Content-Length"]) == len(packed)
    assert len(packed) < len(plain)
    assert json.loads(gzip.decompress(packed)) == json.loads(plain)


@verifies("COM-849", note="a draft source held by depends_on is one")
def test_inbox_lists_waiting_source_once_without_a_task(tmp_path: Path, bound_project):
    """
    'waiting for SRC-X' item, derived from the model, no task claimed."""
    from src.extensions.symbols import PluginUnavailableError, plugin_symbol

    try:
        plugin_symbol("analysis.source_dependencies", "waiting_sources")
    except PluginUnavailableError:
        pytest.skip(NEEDS_PLUGIN)
    storage = FilesystemStorage(tmp_path)
    for sid in ("SRC-A", "SRC-B"):
        storage.write_element(
            Element(
                id=sid,
                aspect="sources",
                element_type="source",
                title=sid,
                status=ElementStatus.DRAFT,
            ),
            dedupe_by_title=False,
        )
    src = storage.read_element("SRC-B")
    src.relationships["depends_on"] = [
        RelationshipEntry(role="depends_on", target="SRC-A")
    ]
    storage.write_element(src, dedupe_by_title=False)

    result = inbox(tmp_path)

    assert result["waiting"] == [
        {"source_id": "SRC-B", "waits_for": ["SRC-A"], "text": "waiting for SRC-A"}
    ]
    assert not (tmp_path / "tasks").exists()


def _audience_rows(owner: int, team: int) -> list[dict]:
    rows = []
    for n in range(1, owner + team + 1):
        row = _row(n, "open", asked=timedelta(hours=1), answered=None)
        row["audience"] = "owner" if n <= owner else "team"
        rows.append(row)
    return rows


@verifies("COM-1012", note="3 open owner and 4 open team questions.")
def test_question_feed_counts_per_audience(tmp_path: Path):
    """"""
    _write_questions(tmp_path, _audience_rows(3, 4))
    counts, items = QuestionList(tmp_path).feed(_iso(timedelta(hours=24)))
    assert counts == {"owner": 3, "team": 4}
    assert len(items) == 7


@verifies("COM-1012", "COM-1862", note="team counts stay separate from owner items.")
def test_inbox_open_count_per_audience(tmp_path: Path):
    """"""
    _write_questions(tmp_path, _audience_rows(3, 4))
    result = inbox(tmp_path)
    assert (result["open_count_owner"], result["open_count_team"]) == (3, 4)
    assert {q["audience"] for q in result["questions"]} == {"owner"}
    assert result["open_count"] == len(result["questions"]) == 3
    QuestionList(tmp_path).ask(
        "analyst", "Another team question", ["yes"], audience="team"
    )
    again = inbox(tmp_path)
    assert (again["open_count_owner"], again["open_count_team"]) == (3, 5)


@verifies("COM-1011", note="the audience is stored where the question is created.")
def test_question_audience_set_at_creation(tmp_path: Path):
    """"""
    ql = QuestionList(tmp_path)
    owner = ql.ask_product_question(
        "analyst", "Which pricing plan should the product offer?", ["a", "b"]
    )
    team = ql.ask("analyst", "Cross-validation disagrees", ["ok"], audience="team")
    assert owner is not None and owner.audience == "owner"
    assert team.audience == "team"
    stored = {q.id: q.audience for q in QuestionList(tmp_path).query()}
    assert stored == {owner.id: "owner", team.id: "team"}


@verifies(
    "COM-1011", "COM-1862", note="owner items have an audience; team stays separate."
)
def test_feed_item_always_has_audience(tmp_path: Path):
    """"""
    ql = QuestionList(tmp_path)
    ql.ask_product_question(
        "analyst", "Which pricing plan should the product offer?", ["a", "b"]
    )
    ql.ask(
        "analyst",
        "Acceptance failed for the draft",
        ["ok"],
        category="technical",
        audience="team",
    )
    result = inbox(tmp_path)
    audiences = sorted(q["audience"] for q in result["questions"])
    assert audiences == ["owner"]
    assert sorted(q.audience for q in ql.feed("")[1]) == ["owner", "team"]


@pytest.mark.asyncio
@verifies("COM-1011", note="the full record from get_question exposes the")
async def test_get_question_returns_audience(tmp_path: Path):
    """
    audience set at creation: a product question is ``owner``, the delivery
    acceptance-failed question (asked by the plugin with ``team``) is ``team``."""
    ql = QuestionList(tmp_path)
    owner = ql.ask_product_question(
        "analyst", "Which pricing plan should the product offer?", ["a", "b"]
    )
    team = ql.ask(
        "delivery",
        "acceptance keeps failing: plan PLAN-1, attempt 2: failed",
        ["retry", "refine", "close"],
        audience="team",
    )
    assert owner is not None
    owner_full = await get_question_tool(str(tmp_path), owner.id)
    team_full = await get_question_tool(str(tmp_path), team.id)
    assert owner_full["question"]["audience"] == "owner"
    assert team_full["question"]["audience"] == "team"


@verifies("COM-1012", "COM-1862", note="owner items and role-scoped counts agree.")
def test_inbox_items_carry_audience(tmp_path: Path):
    """"""
    _write_questions(tmp_path, _audience_rows(2, 3))
    result = inbox(tmp_path)
    items = result["questions"]
    assert all(q["audience"] == "owner" for q in items)
    assert result["open_count"] == result["open_count_owner"] == len(items) == 2
    assert result["open_count_team"] == 3
    result = inbox(tmp_path, for_role="analyst")
    items = result["questions"]
    for a in ("owner", "team"):
        assert result[f"open_count_{a}"] == sum(
            1 for q in items if q["status"] == "open" and q["audience"] == a
        )


def test_question_audience_rejects_unknown_value(tmp_path: Path):
    with pytest.raises(ValueError):
        QuestionList(tmp_path).ask("a", "Q?", ["yes", "no"], audience="everyone")


@verifies("COM-1150", note="same source, text and audience while open -> one question.")
def test_identical_ask_while_open_returns_existing_id(tmp_path: Path) -> None:
    """"""
    ql = QuestionList(tmp_path)
    first = ql.ask("analyst", "Ship it?", ["yes", "no"], audience="team")
    second = ql.ask("analyst", "Ship it?", ["yes", "no"], audience="team")
    assert second.id == first.id
    assert len(ql.list_open()) == 1


@verifies(
    "COM-1150", note="same text and element set while open -> one question, journalled."
)
def test_duplicate_by_element_set_suppressed(tmp_path: Path) -> None:
    """"""
    from src.journal.reader import JournalReader

    (tmp_path / "project.yaml").write_text("key: t\n", encoding="utf-8")
    ql = QuestionList(tmp_path)
    ctx = {"element_ids": ["SRC-198", "REQ-1"]}
    first = ql.ask(
        "analyst-manager",
        "Approve?",
        ["yes", "no"],
        context=ctx,
        source="a",
        audience="team",
    )
    second = ql.ask(
        "project-manager",
        "Approve?",
        ["yes", "no"],
        context={"element_ids": ["REQ-1", "SRC-198"]},
        source="b",
        audience="owner",
    )
    assert second.id == first.id
    assert len(ql.list_open()) == 1
    events = list(
        JournalReader(tmp_path).iter_events(kinds=["question/duplicate-suppressed"])
    )
    assert [e.payload["open_question_id"] for e in events] == [first.id]


@verifies("COM-1862", note="a team question older than 4 hours keeps audience team.")
def test_team_question_stays_team_after_four_hours(tmp_path: Path):
    """"""
    rows = _audience_rows(0, 2)
    rows[1]["timestamp"] = (datetime.now(UTC) - timedelta(hours=5)).isoformat()
    _write_questions(tmp_path, rows)
    result = inbox(tmp_path, for_role="analyst")
    assert (result["open_count_owner"], result["open_count_team"]) == (0, 2)


@verifies(
    "COM-1829", note="a repeat for the same source and kind replaces the open one."
)
def test_one_open_question_per_source_and_kind(tmp_path: Path):
    """"""
    ql = QuestionList(tmp_path)
    first = ql.ask(
        "analyst",
        "Old text",
        ["a", "b"],
        source="SRC-1",
        context={"kind": "k"},
        audience="team",
    )
    again = ql.ask(
        "analyst",
        "New text",
        ["a", "b"],
        source="SRC-1",
        context={"kind": "k"},
        audience="team",
    )
    assert again.id == first.id and again.question == "New text"
    assert len(ql.list_open()) == 1


@verifies("COM-1862", note="technical escalations are asked with audience team, name")
def test_escalation_routing(tmp_path: Path):
    """
    what is blocked and the decision needed, and a source revision adds no second question."""
    ql = QuestionList(tmp_path)
    env = ql.ask(
        "duty",
        "Environment failure blocks plan PLAN-1: decide whether to retry the build.",
        ["retry", "drop"],
        source="SRC-1",
        context={"kind": "environment_failure"},
        audience="team",
    )
    hold = ql.ask(
        "duty",
        "Release hold blocks release 1.4.1: decide whether to lift the hold.",
        ["lift", "keep"],
        source="SRC-2",
        context={"kind": "release_hold"},
        audience="team",
    )
    assert (env.audience, hold.audience) == ("team", "team")
    assert "blocks plan PLAN-1" in env.question and "decide" in env.question

    ql.ask(
        "duty",
        "Environment failure blocks plan PLAN-1: decide whether to retry the build (rev 2).",
        ["retry", "drop"],
        source="SRC-1",
        context={"kind": "environment_failure"},
        audience="team",
    )
    assert len([q for q in ql.list_open() if q.source == "SRC-1"]) == 1


@verifies("COM-1862", note="a technical question asked with audience owner (the tester")
def test_tester_technical_question_goes_to_team(tmp_path: Path):
    """
    included) is stored with audience team."""
    ql = QuestionList(tmp_path)
    q = ql.ask(
        "tester",
        "Environment failure blocks plan PLAN-1: decide whether to retry the build.",
        ["retry", "drop"],
        source="SRC-9",
        context={"kind": "environment_failure"},
        audience="owner",
    )
    assert q.category == "technical" and q.audience == "team"
    assert [r.audience for r in QuestionList(tmp_path).list_open()] == ["team"]
    assert inbox(tmp_path)["open_count_owner"] == 0


@verifies("COM-1862", note="an unanswered team question past the escalation window")
def test_team_unanswered_incident(tmp_path: Path):
    """
    yields one operator incident and no owner-audience question."""
    from src.agents.questions import TEAM_ESCALATION_WINDOW
    from src.journal.reader import JournalReader

    (tmp_path / "project.yaml").write_text("key: t\n", encoding="utf-8")
    ql = QuestionList(tmp_path)
    env = ql.ask(
        "duty",
        "Environment failure blocks plan PLAN-1: decide whether to retry the build.",
        ["retry", "drop"],
        source="SRC-1",
        context={"kind": "environment_failure"},
        audience="team",
    )
    assert env.audience == "team"
    asked = datetime.fromisoformat(env.timestamp)

    assert ql.escalate_unanswered_team(asked + timedelta(hours=1)) == []
    later = asked + TEAM_ESCALATION_WINDOW + timedelta(minutes=1)
    assert ql.escalate_unanswered_team(later) == [env.id]
    assert ql.escalate_unanswered_team(later + timedelta(hours=1)) == []

    incidents = list(JournalReader(tmp_path).iter_events(kinds=["delivery/incident"]))
    assert [e.payload["question_id"] for e in incidents] == [env.id]
    open_rows = ql.list_open()
    assert [q.id for q in open_rows] == [env.id]
    assert all(q.audience == "team" for q in open_rows)
    result = inbox(tmp_path)
    assert result["open_count_owner"] == 0
    assert all(q["audience"] != "owner" for q in result["questions"])


@pytest.mark.asyncio
@verifies("COM-2128", note="one model read, no per-element path call.")
async def test_list_all_elements_single_read(tmp_path: Path, monkeypatch):
    """"""
    storage = _storage(tmp_path)
    calls = {"list_all": 0, "path": 0}
    real_list_all = storage.list_all
    real_path = storage.get_element_path

    def counting_list_all(*args, **kwargs):
        calls["list_all"] += 1
        return real_list_all(*args, **kwargs)

    def counting_path(element_id):
        calls["path"] += 1
        return real_path(element_id)

    monkeypatch.setattr(storage, "list_all", counting_list_all)
    monkeypatch.setattr(storage, "get_element_path", counting_path)

    result = await list_all_elements(storage)

    assert calls == {"list_all": 1, "path": 0}
    by_id = {e["id"]: e for e in result["elements"]}
    assert result["total"] == 2
    assert by_id["REQ-001"]["is_unlinked"] is False


def test_list_all_elements_file_dates_nested():
    """@implements pytest -q tests/test_owner_feed_and_light_lists.py -k list_all_elements_file_dates_nested -- stub: fill it, do not rename it."""
    raise AssertionError("test is to be written: list_all_elements_file_dates_nested")


@pytest.mark.asyncio
@verifies("WID-136", note="an element nested under a parent folder of its")
async def test_list_all_elements_file_dates_nested(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """
    aspect still gets its .md dates when the server runs from the project root."""
    storage = _storage(tmp_path)
    storage.write_element(
        Element(
            id="REQ-003",
            aspect="requirements",
            element_type="requirement",
            title="Nested",
            status=ElementStatus.DRAFT,
            parent="REQ-002",
        )
    )
    monkeypatch.chdir(tmp_path)

    listed = await list_all_elements(storage)

    nested = next(e for e in listed["elements"] if e["id"] == "REQ-003")
    assert nested["parent"] == "REQ-002"
    assert Path(storage.get_element_paths()["REQ-003"]).parent != (
        tmp_path / "aspects" / "requirements"
    )
    for e in listed["elements"]:
        assert e["file_created"], e["id"]
        assert e["file_modified"], e["id"]
