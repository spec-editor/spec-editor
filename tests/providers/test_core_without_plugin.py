"""The core imports with every plugin under plugins/ off sys.path and routes to one provider."""

import subprocess
import sys
import textwrap
from pathlib import Path

from src.tracing import implements_module

implements_module("COM-639", "COM-609")


ROOT = Path(__file__).resolve().parents[2]

_SCRIPT = textwrap.dedent(
    """
    import sys

    plugin_root = {plugin_root!r}
    sys.path[:] = [p for p in sys.path if plugin_root not in p.replace("\\\\", "/")]
    sys.path.insert(0, {root!r})

    import src.main
    from src import tracing
    tracing.bind_from_args_or_env({project!r})
    import src.providers.factory as factory

    plugins_dir = {plugins_dir!r}
    assert not any(
        (getattr(m, "__file__", None) or "").replace("\\\\", "/").startswith(plugins_dir)
        for m in list(sys.modules.values())
    ), "plugin loaded"
    assert factory.decide_provider_if_routed({project!r}, "coder") is None
    assert factory._registry_file().as_posix() == "config/llm.models.yaml"
    print("OK")
    """
)


def test_core_imports_without_plugin_and_uses_single_provider(tmp_path):
    script = _SCRIPT.format(
        plugin_root="plugins/",
        root=str(ROOT),
        project=str(tmp_path),
        plugins_dir=(ROOT / "plugins").as_posix(),
    )
    # no operator .pth file entry, no PYTHONPATH pointing at the plugin
    env = {"PATH": "/usr/bin:/bin", "PYTHONNOUSERSITE": "1", "HOME": str(tmp_path)}
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().endswith("OK")
