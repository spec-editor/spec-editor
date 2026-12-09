""""""

import pytest

from src.build_hotfix import REFUSED_PATH, REFUSED_ROLE, authorize_build_hotfix
from src.tracing import implements_module

implements_module("COM-2544")


POLICY = {"roles": ["owner", "devops", "duty-coordinator"], "paths": ["src/journal"]}


def _run(role, paths, policy=POLICY):
    calls = []

    def recompute(files):
        calls.append(files)
        return dict.fromkeys(files, "h")

    return authorize_build_hotfix(
        role, paths, policy=policy, recompute_hashes=recompute
    ), calls


@pytest.mark.parametrize("role", ["owner", "devops", "duty-coordinator"])
def test_allowed_role_and_path_recomputes_hashes(role):
    res, calls = _run(role, ["src/journal/index.py"])
    assert res.allowed and res.hashes == {"src/journal/index.py": "h"}
    assert calls == [["src/journal/index.py"]]


def test_other_role_refused_without_recompute():
    res, calls = _run("coder", ["src/journal/index.py"])
    assert (res.allowed, res.reason, calls) == (False, REFUSED_ROLE, [])


@pytest.mark.parametrize(
    "path", ["src/storage/x.py", "src/journal/../x.py", "/src/journal/a.py"]
)
def test_path_outside_policy_refused_without_recompute(path):
    res, calls = _run("owner", ["src/journal/a.py", path])
    assert (res.allowed, res.reason, calls) == (False, REFUSED_PATH, [])


def test_missing_policy_refuses():
    res, calls = _run("owner", ["src/journal/a.py"], policy=None)
    assert not res.allowed and calls == []
