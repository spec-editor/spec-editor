"""The release configuration check, shared by the release step and every start.

One list of refusals answers "can this build load this project's config
files, and is every role routed to a model ``llm.models`` allows for it". The
release step runs it in a child process on the candidate tree (the delivery
plugin's config probe); the control server and the
execution loop run it at their own start through :func:`refuse_unloadable_config`,
so a file the release step refuses is refused at start, and the refusal text
journalled is the one the release step reports.




"""

from __future__ import annotations

from pathlib import Path

from src.tracing import implements, implements_module

implements_module("COM-877", "COM-1034", "COM-2496")


#: Op-event kind journalled when a start is refused by the check.
CONFIG_REFUSED_KIND = "config/start-refused"


class ConfigRefusedError(RuntimeError):
    """The project's configuration files were refused by the release check."""


@implements("COM-877")
def config_refusals(project: Path) -> list[str]:
    """One ``"<file>: <error>"`` line per config file of ``project`` that fails to load."""
    import yaml

    project = Path(project)
    failed: list[str] = []
    registry_failed = False

    def attempt(name, load):
        if not (project / name).is_file():
            return
        try:
            load(project / name)
        except Exception as exc:
            failed.append(f"{name}: {exc}")

    def load_agents(path):
        from src.agents.registry import AgentRegistry

        yaml.safe_load(path.read_text(encoding="utf-8"))
        AgentRegistry.load(path.parent)

    from src.config.methodology import load_methodology

    attempt("agents.yaml", load_agents)
    attempt("methodology.yaml", load_methodology)
    if (project / "config" / "llm.models.yaml").is_file():
        from src.config.plugin_settings import (
            is_required,
            skip_unavailable_plugin_setting,
        )
        from src.extensions.symbols import PluginUnavailableError
        from src.providers import model_registry_service

        try:
            model_registry_service.registry_service(str(project)).snapshot()
        except PluginUnavailableError as exc:
            try:
                raw = yaml.safe_load(
                    (project / "config" / "llm.models.yaml").read_text(encoding="utf-8")
                )
                skip_unavailable_plugin_setting(
                    "config/llm.models.yaml",
                    "registry_service",
                    str(exc),
                    required=is_required(raw),
                )
            except Exception as err:
                failed.append(str(err))
        except Exception as exc:
            registry_failed = True
            failed.append(f"config/llm.models.yaml: {exc}")
    others = [project / "local.yaml", *sorted((project / "config").glob("*.yaml"))]
    for other in others:
        if other.name == "llm.models.yaml" or not other.is_file():
            continue
        attempt(
            str(other.relative_to(project)),
            lambda p: yaml.safe_load(p.read_text(encoding="utf-8")),
        )
    if (project / "local.yaml").is_file() and not registry_failed:
        try:
            from src.providers.role_llm import load_role_llm_config, routing_refusal

            config = load_role_llm_config(project, require_default_provider=False)
            refusal = routing_refusal(config)
            if refusal:
                raise ValueError(refusal)
        except Exception as exc:
            failed.append(f"local.yaml: {exc}")
    config_dir = project / "config"
    for extra in sorted(config_dir.rglob("*.y*ml")) if config_dir.is_dir() else []:
        if extra.name == "llm.models.yaml":
            continue
        try:
            yaml.safe_load(extra.read_text(encoding="utf-8"))
        except Exception as exc:
            failed.append(f"{extra.relative_to(project).as_posix()}: {exc}")
    return [" ".join(failure.splitlines()) for failure in failed]


@implements("COM-877", "COM-2496", note="operation ``check_config_at_start``.")
def refuse_unloadable_config(project: Path, *, process: str) -> None:
    """Run the check at the start of ``process``; journal and raise on a refusal.

    The journalled ``config/start-refused`` event carries the same text the release
    step reports (the refusal lines joined by newlines).

    Raises:
        ConfigRefusedError: the refusal text, when any file is refused.



    """
    refusals = config_refusals(project)
    if not refusals:
        return
    text = "\n".join(refusals)
    from src.tracing import emit_op_event

    emit_op_event(
        CONFIG_REFUSED_KIND,
        "error",
        f"{process} start refused by the release configuration check",
        {"process": process, "refusal": text},
        project_path=str(project),
        element_id="COM-877",
        delivery=True,
        operation="check_config_at_start",
        outcome="error",
    )
    raise ConfigRefusedError(text)
