"""Report an unloadable ``agents.yaml`` once: journal event plus one owner question."""

from __future__ import annotations

from pathlib import Path

from src.tracing import implements, implements_module

implements_module("COM-1738")


INVALID_CONFIG_KIND = "config/invalid"


@implements("COM-1738")
def report_invalid_config(
    project_path: str | Path, path: str | Path, error: BaseException | str
) -> bool:
    """Write one ``config/invalid`` event (file, error) and one owner question.

    The question names the file and the fix command ``spec-editor migrate -p <path>``.
    A repeat with the same file and error adds nothing. Returns True when it reported.
    Never raises: the caller re-raises the original error itself.


    """
    from src.agents.questions import QuestionList
    from src.journal.reader import read_events
    from src.tracing import emit_op_event

    file, message = str(path), str(error)
    try:
        for ev in read_events(project_path, kinds=[INVALID_CONFIG_KIND], as_dicts=True):
            p = ev.get("payload") or {}
            if p.get("file") == file and p.get("error") == message:
                return False
        fix = f"spec-editor migrate -p {project_path}"
        QuestionList(Path(project_path)).ask(
            agent="engine",
            question=f"{file} cannot be loaded: {message}. Run `{fix}` to convert or retire it.",
            options=[fix],
            source=f"{INVALID_CONFIG_KIND}:{file}",
            audience="owner",
            category="technical",
        )
        emit_op_event(
            INVALID_CONFIG_KIND,
            "info",
            "report_invalid_config",
            {"file": file, "error": message},
            project_path=str(project_path),
            element_id="COM-1738",
            operation="report_invalid_config",
            delivery=True,
            outcome="ok",
        )
    except Exception:  # noqa: BLE001 - reporting must not mask the load error
        return False
    return True
