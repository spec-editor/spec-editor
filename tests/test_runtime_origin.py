"""COM-2512: a project's runtime origin is decided once and branches its promotion."""

import shutil

from src.config.project_registry import (
    INSTALLED_CODE,
    OWN_BUILD,
    decide_runtime_origin,
    project_show,
)
from src.dispatcher import (
    RESTARTED,
    STAND_DEPLOYED,
    Dispatcher,
    ProcessOps,
    PromotionState,
    apply_promotion,
)
from src.tracing import verifies


def _promote(registry, project, *, deploy=None):
    actions, events = [], []

    def start(kind):
        actions.append(("start", kind))
        return 42

    d = Dispatcher(
        ProcessOps(lambda kind: 1, start, lambda kind: actions.append(("stop", kind))),
        lambda kind, payload: events.append((kind, payload)),
        project="proj",
    )
    promoted = apply_promotion(
        d,
        PromotionState(),
        released=True,
        loop_idle=True,
        project_path=project,
        registry_dir=registry,
        release_to_stands=deploy,
        restart_server=lambda: actions.append(("restart", "server")),
    )
    return promoted, actions, events


@verifies(
    "COM-2512.decide_runtime_origin",
    note="AC-4: a project without src only deploys its stands.",
)
def test_promotion_without_src_deploys_stands_and_restarts_nothing(tmp_path):
    """A project holding only calc.py: no server/loop restart; the stand deployment is journalled."""
    registry, project = tmp_path / "home", tmp_path / "calc"
    (project / "tests").mkdir(parents=True)
    (project / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    (project / "tests/test_calc.py").write_text("")
    deployed = []

    promoted, actions, events = _promote(
        registry, project, deploy=lambda: deployed.append(1)
    )

    assert promoted
    assert actions == []  # no control server restart, no loop stop/start
    assert not [e for e in events if e[0] == RESTARTED]
    assert deployed == [1]
    assert [e[0] for e in events] == [STAND_DEPLOYED]
    assert events[0][1]["key"] == "proj"
    assert project_show(registry, "proj")["runtime_origin"] == INSTALLED_CODE


@verifies(
    "COM-2512.decide_runtime_origin",
    note="AC-5: a project with src restarts from the promoted build; origin recorded once.",
)
def test_promotion_with_src_restarts_from_build_and_records_origin_once(
    tmp_path, monkeypatch
):
    """The spec-editor tree: server and loop restart from the promoted build; origin decided once."""
    import src.config.project_registry as registry_mod

    registry, project = tmp_path / "home", tmp_path / "spec-editor"
    (project / "src/journal").mkdir(parents=True)
    saves = []
    real_save = registry_mod._save
    monkeypatch.setattr(
        registry_mod,
        "_save",
        lambda home, projects, *, key: (
            saves.append(1),
            real_save(home, projects, key=key),
        ),
    )

    promoted, actions, events = _promote(registry, project)

    assert promoted
    assert actions == [("restart", "server"), ("stop", "loop"), ("start", "loop")]
    restarted = [p for k, p in events if k == RESTARTED]
    assert restarted == [
        {"key": "proj", "kind": "loop", "reason": "promotion", "coalesced": 1}
    ]
    assert not [e for e in events if e[0] == STAND_DEPLOYED]
    assert project_show(registry, "proj")["runtime_origin"] == OWN_BUILD
    assert len(saves) == 1  # the origin was written to the project once

    # Recorded, not guessed again: a later promotion reads it even after the tree changed.
    shutil.rmtree(project / "src")
    promoted, actions, _ = _promote(registry, project)
    assert promoted
    assert actions == [("restart", "server"), ("stop", "loop"), ("start", "loop")]
    assert decide_runtime_origin(registry, "proj", project) == OWN_BUILD
    assert len(saves) == 1
