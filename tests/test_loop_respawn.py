"""COM-1687 / COM-1688: respawn waits for the old loop; failure is recovered."""

from src.mcp.supervisor import recover_loop_after_failed_respawn, respawn_execution_loop


def _clock():
    t = [0.0]
    return (lambda: t[0]), (lambda s: t.__setitem__(0, t[0] + s))


def test_waits_for_old_pid_then_starts():
    clock, sleep = _clock()
    alive = {42}
    calls = []

    def sleeper(s):
        sleep(s)
        if clock() > 5:
            alive.clear()

    assert respawn_execution_loop(
        lambda: calls.append(1),
        lambda: [42],
        pid_alive=lambda p: p in alive,
        sleep=sleeper,
        clock=clock,
    )
    assert calls == [1]


def test_dead_pid_entry_ignored():
    clock, sleep = _clock()
    calls = []
    assert respawn_execution_loop(
        lambda: calls.append(1),
        lambda: [7],
        pid_alive=lambda p: False,
        sleep=sleep,
        clock=clock,
    )
    assert calls == [1]


def test_gives_up_after_two_minutes():
    clock, sleep = _clock()

    def refuse():
        raise RuntimeError("execution_loop_already_running")

    assert not respawn_execution_loop(refuse, lambda: [], sleep=sleep, clock=clock)
    assert clock() >= 120


def test_recover_autostart_or_one_question(tmp_path):
    assert recover_loop_after_failed_respawn(tmp_path, lambda: None, "cmd")

    def boom():
        raise RuntimeError("x")

    for _ in range(2):
        assert not recover_loop_after_failed_respawn(
            tmp_path, boom, "spec-editor agents start"
        )
    from src.agents.questions import QuestionList

    qs = [
        q
        for q in QuestionList(tmp_path).list_open()
        if "spec-editor agents start" in str(q)
    ]
    assert len(qs) == 1
