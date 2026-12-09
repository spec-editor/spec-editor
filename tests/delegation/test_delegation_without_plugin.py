"""Delegation works without any plugin: empty interfaces, no hints, no errors."""

import os
import subprocess
import sys
import textwrap
from pathlib import Path

from src.tracing import implements_module

implements_module("COM-638", "COM-609")


_REPO_ROOT = Path(__file__).resolve().parents[2]

_SCRIPT = textwrap.dedent(
    """
    import os, sys, tempfile
    sys.path[:] = [p for p in sys.path if "plugins/" not in p.replace("\\\\", "/")]

    import src.main, src.delegation
    from src.delegation.cycle import rework_brief
    from src.delegation.skill_catalog_service import load_catalog, load_skill_prompts
    from src.delegation.types import AcceptanceResult
    from src.extensions import get_extension, registered_points

    project = tempfile.mkdtemp()
    from pathlib import Path
    from src.tracing import bind_from_args_or_env
    (Path(project) / "project.yaml").write_text("key: tst\\n")
    bind_from_args_or_env(project)
    assert "coding_agent" in {entry.name for entry in load_catalog(project).entries}
    assert load_skill_prompts(project, names=["coding_agent"])["coding_agent"].strip()
    assert rework_brief(AcceptanceResult(subtask_id="T1", unmet_criteria=("a",))) == (
        "rework: 1) a"
    )
    assert get_extension("attribution").attribute(project, {}) is None
    assert get_extension("skills_memory").recall(project, "coder") is None
    assert get_extension("stats_priors").priors(project, "k") is None
    assert get_extension("delegation").route_model(project, "coder") is None
    assert registered_points() == []
    plugins_dir = os.path.join(os.getcwd(), "plugins")
    assert not any(
        (getattr(m, "__file__", None) or "").startswith(plugins_dir)
        for m in list(sys.modules.values())
    ), "plugin loaded"
    print("ok")
    """
)


def test_delegation_without_plugin():
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("SPEC_EDITOR_PLUGINS_PATH", "PYTHONPATH")
    }
    env["PYTHONPATH"] = str(_REPO_ROOT)
    env["SPEC_EDITOR_PLUGINS_PATH"] = str(_REPO_ROOT / "no-plugins")
    proc = subprocess.run(
        [sys.executable, "-c", _SCRIPT],
        cwd=_REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip().endswith("ok")
