"""CLI subcommand."""

import asyncio
import json
from pathlib import Path
from typing import Any, cast

import click
from rich.table import Table

from src.agents.questions import QuestionList
from src.cli.commands import cli, console
from src.ingestion.manager import deprecate_from_file
from src.storage.filesystem import shared_storage
from src.tracing import implements


@cli.group(name="element")
def element_group() -> None:
    """Element lifecycle commands (deprecate, restore)."""


@cli.group(name="questions")
def questions_group() -> None:
    """Manage open agent questions."""


def _compact(text: str, limit: int) -> str:
    collapsed = " ".join(text.split())
    return f"{collapsed[: limit - 3]}..." if len(collapsed) > limit else collapsed


@questions_group.command(name="list")
@click.option(
    "--path",
    "-p",
    default=".",
    envvar="SPEC_EDITOR_PROJECT",
    type=click.Path(exists=True),
    help="Project path",
)
@click.option("--full", is_flag=True, help="Show full question text and options")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
def questions_list(path: str, full: bool, json_output: bool) -> None:
    """Show open questions."""

    open_qs = QuestionList(Path(path).resolve()).list_open()
    if json_output:
        click.echo(
            json.dumps(
                [
                    {
                        "id": q.id,
                        "agent": q.agent,
                        "question": q.question,
                        "options": list(q.options or []),
                    }
                    for q in open_qs
                ],
                ensure_ascii=False,
            )
        )
        return
    if not open_qs:
        console.print("[dim]No open questions[/dim]")
        return
    table = Table(title=f"Open questions ({len(open_qs)})")
    table.add_column("ID", style="cyan")
    table.add_column("Agent", style="green")
    table.add_column("Question", style="white")
    table.add_column("Options", style="dim")
    for q in open_qs:
        options_text = ", ".join(q.options) if q.options else "-"
        q_text = q.question if full else _compact(q.question, 100)
        if not full and q.options:
            options_text = _compact(options_text, 40)
        table.add_row(q.id, q.agent, q_text, options_text)
    console.print(table)


def _resolve_question(
    path: str, qid: str, text: str, json_output: bool, dry_run: bool, verb: str
) -> None:

    project_path = str(Path(path).resolve())
    ql = QuestionList(Path(project_path))
    found = any(q.id == qid for q in ql.list_open())
    if found and not dry_run and verb == "answered":
        from src.agents.tools_questions import answer_question_tool

        result = asyncio.run(answer_question_tool(project_path, qid, text, actor="cli"))
        found = result["status"] == "ok"
    elif found and not dry_run:
        found = ql.answer(qid, text, actor="cli") is not None
    if json_output:
        click.echo(
            json.dumps(
                {
                    "id": qid,
                    "result": verb if found else "not_found",
                    "dry_run": dry_run,
                }
            )
        )
    elif found:
        console.print(f"[green]OK[/green] Question {qid} {verb}")
    else:
        console.print(f"[red]ERR[/red] Question {qid} not found or already answered")
    if not found:
        raise SystemExit(1)


@questions_group.command(name="answer")
@click.argument("question_id")
@click.argument("text")
@click.option(
    "--path",
    "-p",
    default=".",
    envvar="SPEC_EDITOR_PROJECT",
    type=click.Path(exists=True),
    help="Project path",
)
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
@click.option("--dry-run", is_flag=True, help="Show without changes")
def questions_answer(
    question_id: str, text: str, path: str, json_output: bool, dry_run: bool
) -> None:
    """Answer a question: questions answer Q-0001 'ISO 8601'."""
    _resolve_question(path, question_id, text, json_output, dry_run, "answered")


@questions_group.command(name="dismiss")
@click.argument("question_id")
@click.option(
    "--path",
    "-p",
    default=".",
    envvar="SPEC_EDITOR_PROJECT",
    type=click.Path(exists=True),
    help="Project path",
)
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
@click.option("--dry-run", is_flag=True, help="Show without changes")
def questions_dismiss(
    question_id: str, path: str, json_output: bool, dry_run: bool
) -> None:
    """Dismiss a question by ID."""
    _resolve_question(
        path, question_id, "[dismissed]", json_output, dry_run, "dismissed"
    )


@element_group.command(name="deprecate")
@click.option(
    "--path",
    "-p",
    default=".",
    envvar="SPEC_EDITOR_PROJECT",
    type=click.Path(exists=True),
    help="Project path",
)
@click.option(
    "--from-file",
    "-f",
    default=None,
    type=click.Path(exists=True),
    help="File describing what to remove",
)
@click.option("--text", "-t", default=None, help="Text describing what to remove")
@click.option("--dry-run", is_flag=True, help="Show without changes")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
@implements(
    "DSC-011", "COM-2730", note="fail before building a provider or writing anything."
)
def deprecate_cmd(
    path: str,
    from_file: str | None,
    text: str | None,
    dry_run: bool,
    json_output: bool,
) -> None:
    """Deprecate requirements by file or text.

    \b
    By file: spec-editor element deprecate -p . -f remove.txt
    Dry-run: spec-editor element deprecate -p . -f remove.txt --dry-run
    """
    from pathlib import Path

    from src.storage.filesystem import shared_storage

    if not from_file and not text:
        console.print("[red]Specify --from-file or --text[/red]")
        return

    project_path = Path(path).resolve()
    provider = None
    if not dry_run:
        from src.cli.commands_agents import require_usable_model_pool
        from src.llm.gateway import agent_provider

        require_usable_model_pool(str(project_path))
        provider = agent_provider(project_path, "analytic-1")
    storage = shared_storage(project_path)

    if text:
        import tempfile

        tmp = Path(tempfile.mktemp(suffix=".txt"))
        tmp.write_text(text, encoding="utf-8")
        from_file = str(tmp)

    async def _run():
        return await deprecate_from_file(
            storage, provider, Path(from_file), dry_run=dry_run
        )

    result = asyncio.run(_run())

    if json_output:
        click.echo(json.dumps(result, ensure_ascii=False, default=str))
        return

    if "error" in result:
        console.print(f"[red]{result['error']}[/red]")
        return

    if dry_run:
        items = result["candidates"]
        title = "Would be examined"
    else:
        items = result["deprecated"]
        title = "Deprecated"
        if not items:
            console.print("[yellow]No matches found[/yellow]")
            return

    table = Table(title=f"{title} ({len(items)})")
    table.add_column("ID", style="cyan")
    table.add_column("Title", style="white")
    table.add_column("Status", style="yellow")
    for item in items:
        table.add_row(item["id"], item["title"], item["status"])
    console.print(table)

    if dry_run:
        console.print(f"[dim]{result['message']}[/dim]")

    if result.get("not_found"):
        console.print(f"[dim]Not found: {', '.join(result['not_found'])}[/dim]")


@element_group.command(name="restore")
@click.option(
    "--path",
    "-p",
    default=".",
    envvar="SPEC_EDITOR_PROJECT",
    type=click.Path(exists=True),
    help="Project path",
)
@click.argument("ids", nargs=-1)
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
@click.option("--dry-run", is_flag=True, help="Show without changes")
@implements("DSC-011")
def restore_cmd(
    path: str, ids: tuple[str, ...], json_output: bool, dry_run: bool
) -> None:
    """Restore deprecated requirements.

    spec-editor element restore -p . NFR-export-pdf MOD-notifications
    """

    from src.ingestion.manager import restore_elements

    if not ids:
        console.print("[red]Specify requirement IDs[/red]")
        return

    project_path = Path(path).resolve()
    storage = shared_storage(project_path)
    if dry_run:
        result: dict[str, Any] = {"restored": [], "dry_run": True, "ids": list(ids)}
    else:
        result = restore_elements(storage, list(ids))

    if json_output:
        click.echo(json.dumps(result, ensure_ascii=False, default=str))
        return

    if result["restored"]:
        console.print(f"[green]Restored: {len(result['restored'])}[/green]")
        for item in result["restored"]:
            console.print(f"  {item['id']}: {item['title']}")
    if result.get("not_deprecated"):
        for item in result["not_deprecated"]:
            console.print(f"[dim]{item['id']}: was not deprecated[/dim]")
    if result.get("not_found"):
        console.print(f"[red]Not found: {', '.join(result['not_found'])}[/red]")


def _add_fail(field: str, message: str, json_output: bool) -> None:
    """Report an `element add` error naming ``field`` and exit non-zero."""
    if json_output:
        click.echo(json.dumps({"status": "error", "field": field, "message": message}))
    else:
        console.print(f"[red]--{field}: {message}[/red]")
    raise SystemExit(1)


@implements("COM-1338", note="MOD-001.attach_check_criteria")
def _check_criteria(checks: tuple[str, ...]) -> list[dict]:
    """One deterministic criterion (command, expected exit 0) per ``--check``.

    Stored by ``add_cmd`` through ``write_element_tool`` (the write_element
    storage path), not by a second write.


    """
    return [
        {
            "id": f"AC-{i}",
            "kind": "deterministic",
            "command": cmd,
            "expected": "exit 0",
            "needs_vision": False,
        }
        for i, cmd in enumerate(checks, start=1)
    ]


@element_group.command(name="add")
@click.option(
    "--path",
    "-p",
    default=".",
    envvar="SPEC_EDITOR_PROJECT",
    type=click.Path(exists=True),
    help="Project path",
)
@click.option("--type", "element_type", default="", help="Element type")
@click.option("--title", default="", help="Element title")
@click.option("--aspect", default="", help="Aspect (needed if the type is ambiguous)")
@click.option("--parent", default=None, help="Parent element id")
@click.option("--id", "element_id", default="", help="Explicit id (else allocated)")
@click.option("--description", default="", help="Element text")
@click.option("--status", default="draft", help="Status (default draft)")
@click.option("--check", "checks", multiple=True, help="Acceptance command, exit 0")
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
@click.option("--dry-run", is_flag=True, help="Check the element and write nothing")
@implements("COM-1337", "COM-1537", "COM-600")
def add_cmd(
    path: str,
    element_type: str,
    title: str,
    aspect: str,
    parent: str | None,
    element_id: str,
    description: str,
    status: str,
    checks: tuple[str, ...],
    json_output: bool,
    dry_run: bool,
) -> None:
    """Create one element and print `<id> <path>`.

    spec-editor element add --type module --title "Order Export" --check "pytest -q"


    """
    from src import tracing
    from src.agents.tools import system_caller, write_element_tool
    from src.config.methodology import load_methodology
    from src.config.project_identity import caller_identity

    if not element_type:
        _add_fail("type", "required", json_output)
    if not title.strip():
        _add_fail("title", "required", json_output)
    if any(not c.strip() for c in checks):
        _add_fail("check", "must not be empty", json_output)

    project_path = Path(path).resolve()
    # The explicit -p is this process's project (COM-1371), over the group's
    # cwd auto-detect, so the write's events land in the project written to;
    # a previous binding is restored when the command's context closes; with
    # none (cwd outside a project) the -p project stays bound, never unbound.
    previous = tracing._process_project
    if previous is not None:
        click.get_current_context().call_on_close(
            lambda: setattr(tracing, "_process_project", previous)
        )
    tracing._process_project = None
    tracing.resolve_native_core(tracing.bind_from_args_or_env(project_path))
    storage = shared_storage(project_path)
    methodology = load_methodology(project_path / "methodology.yaml")

    if not aspect:
        declaring = [
            a.name
            for a in methodology.aspects
            if any(et.name == element_type for et in a.element_types)
        ]
        if not declaring:
            _add_fail("type", f"unknown element type '{element_type}'", json_output)
        if len(declaring) > 1:
            _add_fail(
                "aspect",
                f"type '{element_type}' is in several aspects "
                f"({', '.join(declaring)}); pass --aspect",
                json_output,
            )
        aspect = declaring[0]

    if dry_run:
        would = {"aspect": aspect, "type": element_type, "title": title}
        if json_output:
            click.echo(json.dumps({"dry_run": True, "would_create": would}))
        else:
            click.echo(f"Dry run: would create {element_type} '{title}' in {aspect}")
        return

    with system_caller(project_path):
        result = asyncio.run(
            write_element_tool(
                storage,
                methodology,
                aspect=aspect,
                element_type=element_type,
                title=title,
                id=element_id,
                content=description,
                parent=parent,
                status=status,
                # COM-1338: the --check criteria go through write_element's own
                # storage path, never a second direct write.
                attributes={"acceptance": _check_criteria(checks)} if checks else None,
                intent="create",
                **cast(dict[str, Any], caller_identity(project_path)),
            )
        )
    if result.get("status") != "ok":
        message = result.get("message", "write failed")
        field = result.get("field")
        if not field:
            low = message.lower()
            field = (
                "id"
                if element_id and ("exist" in low or "taken" in low)
                else "parent"
                if parent and "parent" in low
                else "status"
                if "status" in low
                else "aspect"
                if "aspect" in low
                else "type"
                if "element_type" in low
                else "id"
                if element_id
                else "title"
            )
        _add_fail(field, message, json_output)

    new_id = result["element_id"]
    storage = shared_storage(project_path)
    file_path = storage.element_location(new_id) or ""
    if json_output:
        click.echo(json.dumps({"id": new_id, "path": file_path}))
    else:
        click.echo(f"{new_id} {file_path}")


@element_group.command(name="write-many")
@click.option(
    "--path",
    "-p",
    default=".",
    envvar="SPEC_EDITOR_PROJECT",
    type=click.Path(exists=True),
    help="Project path",
)
@click.argument("elements_file", type=click.Path(exists=True))
@click.option("--json", "json_output", is_flag=True, help="Output as JSON")
@click.option("--dry-run", is_flag=True, help="Count the elements and write nothing")
@implements("COM-923", "COM-600")
def write_many_cmd(
    path: str, elements_file: str, json_output: bool, dry_run: bool
) -> None:
    """Write many elements in one call (MCP write_elements).

    ELEMENTS_FILE is a JSON list of write_element argument objects.


    """
    from src.agents.tools import write_elements_tool
    from src.config.methodology import load_methodology

    project_path = Path(path).resolve()
    storage = shared_storage(project_path)
    methodology = load_methodology(project_path / "methodology.yaml")
    items = json.loads(Path(elements_file).read_text(encoding="utf-8"))
    if dry_run:
        if json_output:
            click.echo(json.dumps({"dry_run": True, "would_write": len(items)}))
        else:
            click.echo(f"Dry run: would write {len(items)} element(s)")
        return
    result = asyncio.run(write_elements_tool(storage, methodology, items))

    if json_output:
        click.echo(json.dumps(result, ensure_ascii=False, default=str))
    else:
        console.print(f"Written: {result['written']}, failed: {result['failed']}")
        for r in result["results"]:
            if r.get("status") != "ok":
                console.print(f"[red]{r.get('element_id')}: {r.get('message')}[/red]")
    if result["failed"]:
        raise SystemExit(1)
