"""Agent tools for levels 2 and 3 of the skills catalog (COM-051).

Level 1 — the index of names and one-line summaries — is the only thing a
role's prompt is built with (see
:meth:`~skills_memory.api.SkillsMemoryService.skill_index_block`). These
two tools are the *explicit request* the other two levels are behind: a role
that has read the index and wants more calls ``list_skills`` for the metadata
and triggers of the skills it names (level 2), and ``view_skill`` for one
skill's full ``SKILL.md`` text (level 3). Neither is ever reached while a
prompt is assembled — only by a tool call the agent itself makes.


"""

from collections.abc import Callable
from pathlib import Path
from typing import Any

from src.providers.base import ToolDef
from src.providers.base import make_tool_params as _params
from src.tracing import implements, implements_module

implements_module("COM-051")


# ======================================================================
# Tool functions
# ======================================================================

#: One :class:`~skills_memory.api.SkillsMemoryService` per project, so
#: the level-3 view cache survives between tool calls of the same session.
_SERVICES: dict[str, Any] = {}


@implements("COM-051")
def skills_service(project_path: str) -> Any:
    """The project's skills service, reused across calls."""
    from src.extensions.symbols import plugin_symbol

    SkillsMemoryService = plugin_symbol("skills_memory", "SkillsMemoryService")
    key = str(Path(project_path).resolve()) if project_path else ""
    service = _SERVICES.get(key)
    if service is None:
        service = SkillsMemoryService(project_path)
        _SERVICES[key] = service
    return service


@implements("COM-051")
async def list_skills_tool(project_path: str, names: list[str] | None = None) -> dict:
    """Level 2 (COM-051): metadata and triggers of the skills you name.

    Answers for the named skills only — never for the whole catalog — and
    reads no skill body: use ``view_skill`` for that.


    """
    wanted = [str(name) for name in (names or []) if str(name).strip()]
    if not wanted:
        return {
            "status": "error",
            "code": "names_required",
            "message": (
                "names is required: level 2 answers only for the skills you "
                "name, taken from the index in your prompt."
            ),
        }

    listing = skills_service(project_path).skill_listing(wanted)
    found = {item.name for item in listing}
    return {
        "status": "ok",
        "level": 2,
        "skills": [
            {
                "name": item.name,
                "description": item.description,
                "triggers": list(item.triggers),
                "tools": list(item.tools),
                "requires_owner_confirmation": item.requires_owner_confirmation,
            }
            for item in listing
        ],
        "unknown": [name for name in wanted if name not in found],
    }


@implements("COM-051")
async def view_skill_tool(project_path: str, name: str) -> dict:
    """Level 3 (COM-051): the full ``SKILL.md`` text of one named skill.

    The only way a skill body reaches a role's context, and it takes this
    explicit call to get there.


    """
    skill_name = str(name or "").strip()
    if not skill_name:
        return {
            "status": "error",
            "code": "name_required",
            "message": "name is required: level 3 shows one named skill's SKILL.md.",
        }

    text = skills_service(project_path).view_skill(skill_name)
    if text is None:
        return {
            "status": "error",
            "code": "unknown_skill",
            "message": f"No skill named '{skill_name}' in the catalog.",
        }
    return {"status": "ok", "level": 3, "name": skill_name, "skill_md": text}


# ======================================================================
# Tool definitions
# ======================================================================

SKILLS_RO_TOOLS: list[ToolDef] = [
    ToolDef(
        name="list_skills",
        description=(
            "[Skills] Level 2 of the skills catalog: metadata and triggers of "
            "the skills you name (from the index in your prompt). Does not "
            "return skill bodies — use view_skill for those."
        ),
        parameters=_params(
            {
                "names": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Skill names to describe (from the index).",
                },
                "project_path": {
                    "type": "string",
                    "description": (
                        "Project root (optional — the loaded project by default)."
                    ),
                },
            },
            ["names"],
        ),
    ),
    ToolDef(
        name="view_skill",
        description=(
            "[Skills] Level 3 of the skills catalog: the full SKILL.md text of "
            "one named skill. Ask for it only when you are going to use the skill."
        ),
        parameters=_params(
            {
                "name": {"type": "string", "description": "Skill name to view."},
                "project_path": {
                    "type": "string",
                    "description": (
                        "Project root (optional — the loaded project by default)."
                    ),
                },
            },
            ["name"],
        ),
    ),
]


# ======================================================================
# Handler registration
# ======================================================================


@implements("COM-051")
def add_skill_tools_handlers(
    handlers: dict[str, Callable],
    source_dir: str | None = None,
) -> None:
    """Add the level-2/level-3 skill tool handlers to the handlers dict."""
    sd = source_dir or ""
    proj_path = str(Path(sd).parent) if sd else ""

    handlers.update(
        {
            "list_skills": lambda project_path="", names=None: list_skills_tool(
                project_path or proj_path, names
            ),
            "view_skill": lambda project_path="", name="": view_skill_tool(
                project_path or proj_path, name
            ),
        }
    )
