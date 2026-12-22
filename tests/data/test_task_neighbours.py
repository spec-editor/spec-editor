"""kNN over stored task records by goal and element titles (COM-091)."""

from __future__ import annotations

from src.task_data.task_neighbours import DEFAULT_K, NeighbourIndex, neighbour_text
from src.task_data.task_record import Arm, Outcome, TaskRecord, TaskRecordStore
from src.tracing import implements_module

implements_module("COM-091")


VOCABULARY = ["store", "record", "classifier", "frontend", "tooltip", "css"]


class CountingEncoder:
    """A deterministic bag-of-words encoder — no model download in tests."""

    def __init__(self) -> None:
        self.batches: list[list[str]] = []

    def __call__(self, texts):
        self.batches.append(list(texts))
        vectors = []
        for text in texts:
            words = text.lower().split()
            vectors.append([float(words.count(term)) for term in VOCABULARY])
        return vectors


def _record(task_id, goal, titles, **overrides) -> TaskRecord:
    fields = {
        "task_id": task_id,
        "plan_id": "P-1",
        "role": "coder",
        "attempt": 1,
        "goal": goal,
        "element_titles": titles,
        "arm": Arm(provider="claude-code", model="sonnet"),
        "outcome": Outcome.SUCCESS,
        "cost_usd": 1.5,
    }
    fields.update(overrides)
    return TaskRecord(**fields)


def _history(store: TaskRecordStore) -> None:
    store.upsert(_record("T-1", "store the record", ["record store"]))
    store.upsert(_record("T-2", "build the classifier", ["classifier"], cost_usd=3.0))
    store.upsert(
        _record(
            "T-3",
            "tooltip css",
            ["frontend tooltip"],
            outcome=Outcome.FAILED,
            cost_usd=0.2,
        )
    )


def test_empty_history_gives_an_empty_list_and_does_not_block_the_start():
    store = TaskRecordStore()
    index = NeighbourIndex(store, encoder=CountingEncoder())

    fresh = _record("T-9", "store the record", ["record store"])
    assert index.search(fresh.goal, fresh.element_titles) == []
    assert index.attach(fresh).neighbours == []


def test_nearest_past_tasks_come_back_with_outcome_cost_and_arm():
    store = TaskRecordStore()
    _history(store)
    index = NeighbourIndex(store, encoder=CountingEncoder())

    neighbours = index.search("store the record", ["record store"], k=2)

    assert [n.task_id for n in neighbours] == ["T-1", "T-2"]
    assert neighbours[0].outcome is Outcome.SUCCESS
    assert neighbours[0].cost_usd == 1.5
    assert neighbours[0].arm.model == "sonnet"
    assert neighbours[0].similarity > neighbours[1].similarity


def test_k_defaults_to_five_and_is_configurable():
    store = TaskRecordStore()
    for n in range(7):
        store.upsert(_record(f"T-{n}", "store the record", ["record"]))
    index = NeighbourIndex(store, encoder=CountingEncoder())

    assert DEFAULT_K == 5
    assert len(index.search("store the record", ["record"])) == 5
    assert len(index.search("store the record", ["record"], k=2)) == 2
    assert NeighbourIndex(store, k=3, encoder=CountingEncoder()).search(
        "store", []
    ) == (index.search("store", [], k=3))


def test_neighbours_are_written_to_the_record_before_the_start():
    store = TaskRecordStore()
    _history(store)
    index = NeighbourIndex(store, k=2, encoder=CountingEncoder())

    fresh = index.attach(
        _record("T-9", "build the classifier", ["classifier"], outcome=None)
    )

    assert [n.task_id for n in fresh.neighbours] == ["T-2", "T-1"]
    assert fresh.outcome is None


def test_a_retry_is_not_its_own_neighbour():
    store = TaskRecordStore()
    _history(store)
    index = NeighbourIndex(store, encoder=CountingEncoder())

    retry = _record("T-1", "store the record", ["record store"], attempt=2)
    assert "T-1" not in [n.task_id for n in index.attach(retry).neighbours]


def test_the_index_refreshes_when_a_new_record_is_added():
    store = TaskRecordStore()
    encoder = CountingEncoder()
    index = NeighbourIndex(store, encoder=encoder)
    assert len(index) == 0

    store.upsert(_record("T-1", "store the record", ["record store"]))
    index.add(store.get("T-1", 1))
    assert len(index) == 1
    assert [n.task_id for n in index.search("store the record", [])] == ["T-1"]

    store.upsert(_record("T-2", "build the classifier", ["classifier"]))
    index.refresh()
    assert len(index) == 2

    # Already-indexed records are not embedded a second time.
    embedded = [text for batch in encoder.batches for text in batch]
    assert embedded.count(neighbour_text("store the record", ["record store"])) == 1


def test_an_unavailable_encoder_leaves_the_task_startable():
    def broken(_texts):
        raise RuntimeError("fastembed unavailable")

    store = TaskRecordStore()
    _history(store)
    index = NeighbourIndex(store, encoder=broken)

    assert index.search("store the record", []) == []
    assert index.attach(_record("T-9", "store the record", [])).neighbours == []
