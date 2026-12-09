"""compose_coder_brief carries acceptance commands verbatim (COM-670)."""

from src.providers.coder_task import compose_coder_brief


def test_brief_carries_commands_verbatim():
    cmds = [
        "pytest -q tests/test_a.py -k 'foo and not bar'",
        "pytest -q tests/test_b.py::test_x",
    ]
    brief = compose_coder_brief("do it", cmds)
    for cmd in cmds:
        assert f"`{cmd}`" in brief
    assert "-k" in brief
    assert "before reporting done" in brief
    assert "0 tests" in brief


def test_brief_without_commands_is_goal_only():
    brief = compose_coder_brief(" goal ", [])
    assert brief.startswith("goal") and "Acceptance commands" not in brief


def test_no_tests_selected_redispatches_once(monkeypatch):
    from src.providers import coder_task as ct

    events = []
    monkeypatch.setattr(
        "src.journal.context.emit", lambda kind, payload, **kw: events.append(kind) or 1
    )
    first = ct.redispatch_no_tests_selected(
        "g",
        "pytest -k foo",
        5,
        "0 deselected",
        redispatched=False,
        task_id="T1",
        coder="c1",
    )
    assert first["action"] == "redispatch" and first["coder"] == "c1"
    assert "`pytest -k foo`" in first["brief"] and "0 deselected" in first["brief"]
    assert events == ["task/redispatched"]
    again = ct.redispatch_no_tests_selected(
        "g", "pytest -k foo", 5, "", redispatched=True
    )
    assert again["action"] == "refuse" and events == ["task/redispatched"]


def test_refuse_unnamed_added_files(monkeypatch):
    from src.journal import context
    from src.providers import coder_task as ct

    seen = []
    monkeypatch.setattr(context, "emit", lambda *a, **k: seen.append(a))
    ok = ct.refuse_unnamed_added_files(["a.py", "b.py"], ["a.py"], 1)
    assert ok["action"] == "accept" and not seen
    bad = ct.refuse_unnamed_added_files(
        ["a.py", "b.py", "c.py"], ["a.py"], 1, task_id="T"
    )
    assert bad["action"] == "refuse" and bad["next_task_allowed"] is False
    assert bad["unnamed_files"] == ["b.py", "c.py"] and seen
