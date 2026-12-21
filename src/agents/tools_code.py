"""Agent tools for working with code: read source/, export, compaction.

The actual CODE-searching/verification tools (search_code, get_file_tree,
read_lints, verify_implements, verify_traceability, annotate_code,
search_symbol, search_semantic) and request_helper are plugin-owned —
see ``docs/PLUGINS.md``. Their ``CODE_RO_TOOLS`` schemas stay here (pure,
import-free data — the CYCLE_TOOLS precedent in ``src/agents/tools.py``);
only the handlers moved, merged in by ``build_read_only_handlers``'s
plugin loop.
"""

from collections.abc import Callable
from pathlib import Path
from typing import Any

from src.agents.tools_traceability import (
    verify_implements_tool,
    verify_traceability_tool,
)
from src.config import get_logger
from src.config.methodology import Methodology
from src.providers.base import ToolDef
from src.providers.base import make_tool_params as _params
from src.storage.adapter import StorageAdapter

logger = get_logger(__name__)

# ======================================================================
# Tool functions
# ======================================================================


async def read_source_document(source_dir, filename: str | None = None) -> dict:
    """Read raw input documents from source/ folder (NOT specification elements).
    These are unprocessed inputs — chats, PDFs, text files. Use read_element
    to read specification elements. Without arguments — file listing."""
    import os

    sp = source_dir
    if not os.path.isdir(sp):
        return {"error": "source/ folder not found"}

    if filename:
        fp = os.path.join(sp, filename)
        if not os.path.isfile(fp):
            return {
                "error": f"File '{filename}' not found in source/",
                "files": os.listdir(sp),
            }
        with open(fp, encoding="utf-8") as f:
            return {"filename": filename, "content": f.read()}
    else:
        files = sorted([f for f in os.listdir(sp) if f.endswith((".md", ".txt"))])
        return {"files": files, "count": len(files)}


async def convert_source_file(file_path: str) -> dict:
    """Convert a file (PDF, HTML, DOCX) to Markdown text.

    Uses SourcePreprocessor.read_file() from the ingestion pipeline.
    """
    from src.ingestion.preprocessor import SourcePreprocessor

    try:
        text = SourcePreprocessor.read_file(Path(file_path))
        return {"status": "ok", "content": text, "file_path": file_path}
    except Exception as e:
        return {"status": "error", "message": str(e), "file_path": file_path}


async def compact_context_tool(agent=None, reason: str = "") -> dict:
    """Compact the agent's context. Agent calls when it feels the context is overloaded."""
    if agent and hasattr(agent, "compact_now"):
        agent.compact_now(reason or "manual call")
        return {
            "status": "ok",
            "message": "Context will be compacted on the next LLM call",
        }
    return {"status": "error", "message": "Compaction is unavailable"}


async def export_srs_tool(
    storage: StorageAdapter, project_path: str, template_path: str
) -> dict:
    """Export the specification to an SRS document."""
    from src.export.pipeline import pipeline_from_config

    pipeline = pipeline_from_config(
        {"gatherer": "srs", "formatter": "markdown", "transport": "file"},
        storage,
        Path(project_path),
    )
    _, data = pipeline.run(
        storage,
        Path(template_path),
        Path(project_path),
        transport_config={"output": str(Path(project_path) / "srs.md")},
    )
    total = sum(len(s.elements) for s in data.sections)
    return {
        "status": "ok",
        "sections": len(data.sections),
        "elements": total,
        "duplicates_found": data.metadata.get("duplicates", 0),
        "content": "\n\n".join(
            f"## {s.title}\n"
            + "\n".join(
                f"**{e.id}** — {e.title}\n{e.content[:500]}" for e in s.elements[:20]
            )
            for s in data.sections
        ),
    }


# ======================================================================
# ToolDef entries
# ======================================================================


CODE_RO_TOOLS: list[ToolDef] = [
    ToolDef(
        name="read_source_document",
        description="[Export] Read RAW input documents from source/ folder (chats, PDFs, text files). These are NOT specification elements — use read_element for those. No args — list files. With filename — file contents.",
        parameters=_params(
            {"filename": {"type": "string", "description": "Filename (optional)"}}
        ),
    ),
    ToolDef(
        name="export_srs",
        description="[Export] Export specification to SRS format (IEEE 830). Renders all elements with their relationships and content.",
        parameters=_params({}),
    ),
    ToolDef(
        name="compact_context",
        description="[Agent] Compact the agent context to free memory. Call when the context becomes overloaded.",
        parameters=_params(
            {"reason": {"type": "string", "description": "Reason for compaction"}}
        ),
    ),
    ToolDef(
        name="verify_traceability",
        description="[Trace] Check the declared links between aspects (source to requirement to component and the others): reports broken links and elements with no source. Reads the model only, not the code index.",
        parameters=_params({}),
    ),
    ToolDef(
        name="verify_implements",
        description="[Trace] Check that implementation elements declare resolvable implements links. element_id limits the check to one element. Reads the model only, not the code index.",
        parameters=_params(
            {
                "element_id": {
                    "type": "string",
                    "description": "Element to check (optional; default all implementation elements)",
                }
            }
        ),
    ),
    # request_helper/search_code/get_file_tree/read_lints/annotate_code/
    # search_symbol: both schema AND handler are plugin-owned — see
    # docs/PLUGINS.md.
]


# ======================================================================
# Handler registration
# ======================================================================


def add_code_tools_handlers(
    handlers: dict[str, Callable],
    storage: StorageAdapter,
    methodology: Methodology,
    source_dir: str,
    spawner: Callable | None,
    agent_for_compact=None,
    srs_template_path: str = "srs_template.yaml",
) -> None:
    """Add code tool handlers to the handlers dict.

    ``spawner`` is unused here — it was only ``request_helper``'s, which
    is now plugin-owned; kept as a parameter for call-site compatibility.

    search_code/get_file_tree/read_lints/verify_implements/
    verify_traceability/annotate_code/search_symbol/search_semantic/
    request_helper's handlers (their ``CODE_RO_TOOLS`` schemas, above,
    stay core) are added by the caller's own plugin-merge loop instead
    (``build_read_only_handlers``/``build_all_handlers`` in
    ``src/agents/tools.py``) — see docs/PLUGINS.md.
    """
    del spawner
    sd = source_dir or ""

    def _export_srs() -> Any:
        return export_srs_tool(storage, sd, srs_template_path)

    def _compact_context(reason: str = "") -> Any:
        return compact_context_tool(agent_for_compact, reason)

    def _verify_traceability(**kw: Any) -> Any:
        return verify_traceability_tool(storage, **kw)

    def _verify_implements(**kw: Any) -> Any:
        return verify_implements_tool(storage, **kw)

    def _read_source_document(filename: str | None = None) -> Any:
        return read_source_document(sd, filename)

    entries: dict[str, Callable[..., Any]] = {
        "export_srs": _export_srs,
        "compact_context": _compact_context,
        "verify_traceability": _verify_traceability,
        "verify_implements": _verify_implements,
        "read_source_document": _read_source_document,
    }
    handlers.update(entries)
