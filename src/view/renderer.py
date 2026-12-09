"""Mermaid.js renderer — renders spec graph as interactive HTML."""

import html as _html
import os
import tempfile
import webbrowser
from pathlib import Path
from typing import Any

import frontmatter

from src.tracing import implements, implements_module

implements_module(
    "COM-610", note="type annotations keep the lint gate free of mypy remarks."
)


class MermaidRenderer:
    """Build Mermaid diagrams from spec-editor projects and render to HTML."""

    # Color scheme by aspect
    ASPECT_COLORS = {
        "modules": "#4A90D9",
        "user_scenarios": "#50B86C",
        "scenarios": "#50B86C",
        "data_entities": "#E8A838",
        "entities": "#E8A838",
        "non_functional": "#D94A4A",
        "nfr": "#D94A4A",
        "user_interface": "#9B59B6",
        "ui": "#9B59B6",
        "implementation": "#E67E22",
        "metrics": "#1ABC9C",
        "sources": "#95A5A6",
    }
    DEFAULT_COLOR = "#95A5A6"

    # An aspect with more nodes than this shows its top level only (REQ-338).
    GRAPH_TOP_LEVEL_CAP = 60

    # Edge colors by relationship type
    REL_COLORS = {
        "consists_of": "#4A90D9",  # blue — structural
        "depends_on": "#E8A838",  # orange — dependency
        "derived_from": "#95A5A6",  # grey — traceability
        "refines": "#50B86C",  # green — refinement
        "interacts_with": "#9B59B6",  # purple — interaction
        "applies_to": "#D94A4A",  # red — constraints
        "implements": "#E67E22",  # dark orange
        "covered_by": "#1ABC9C",  # teal
        "next_step": "#50B86C",  # green
    }

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def build_mermaid(
        self,
        project_path: Path,
        element_id: str | None = None,
        aspect_name: str | None = None,
        diagram_type: str = "graph",
        relation_scope: str | None = None,
    ) -> str:
        """Build a Mermaid diagram from the project's aspects/.

        Args:
            element_id: if set, show only this element and its direct connections
            aspect_name: if set, show all elements in this aspect and their relationships
            diagram_type: "graph" (default), "flowchart", "class", "er", "sequence",
                         "state", "gantt", "pie", "mindmap", "timeline", "sankey"
            relation_scope: if set, filter edges: "internal" (same aspect only),
                           "external" (different aspects only), None (all)

        Returns a complete Mermaid diagram string.
        """
        elements = self._load_elements(project_path)
        if not elements:
            return f"{diagram_type} TD\n  EMPTY[No elements found]\n"

        el_by_id = {el["id"]: el for el in elements}
        elements = self._select_elements(
            elements, el_by_id, element_id, aspect_name, relation_scope
        )

        if not elements:
            return f"{diagram_type} TD\n  EMPTY[No matching elements for '{element_id or aspect_name}']\n"

        # Dispatch to type-specific builder
        dt = diagram_type.lower() if diagram_type else "graph"
        if dt in ("graph", "flowchart"):
            return self._build_graph(
                elements, el_by_id, element_id, aspect_name, relation_scope
            )
        elif dt == "class":
            return self._build_class_diagram(elements, project_path)
        elif dt == "er":
            return self._build_er_diagram(elements)
        elif dt == "state":
            return self._build_state_diagram(elements, el_by_id)
        elif dt == "sequence":
            return self._build_sequence_diagram(elements, el_by_id)
        elif dt == "gantt":
            return self._build_gantt(elements)
        elif dt == "pie":
            return self._build_pie(elements)
        elif dt == "mindmap":
            return self._build_mindmap(elements, el_by_id, project_path)
        elif dt == "timeline":
            return self._build_timeline(elements)
        elif dt == "sankey":
            return self._build_sankey(elements, el_by_id)
        elif dt == "cycle":
            return self._build_cycle(elements, el_by_id, element_id)
        else:
            return self._build_graph(elements, el_by_id, element_id, aspect_name)

    # ------------------------------------------------------------------
    # PlantUML export
    # ------------------------------------------------------------------

    PLANTUML_THEME_FILE = "_theme.iuml"
    _DEFAULT_PLANTUML_THEME = "skinparam shadowing false\nskinparam roundcorner 12\n"

    @staticmethod
    def _puml_id(eid: str) -> str:
        import re

        return "E_" + re.sub(r"[^A-Za-z0-9_]", "_", str(eid))

    @staticmethod
    def _puml_text(text) -> str:
        return " ".join(str(text or "").replace('"', "'").split())

    def plantuml_theme(self, project_path: Path) -> str:
        """Text of the shared _theme.iuml the .puml includes."""
        for base in (project_path, project_path / "uml-diagrams"):
            theme = base / self.PLANTUML_THEME_FILE
            if theme.is_file():
                return theme.read_text(encoding="utf-8")
        return self._DEFAULT_PLANTUML_THEME

    @implements("COM-2142")
    def build_plantuml(
        self,
        project_path: Path,
        element_id: str | None = None,
        aspect_name: str | None = None,
        diagram_type: str = "graph",
        relation_scope: str | None = None,
    ) -> str:
        """Build the .puml text of the diagram `build_mermaid` shows.

        Same selection arguments and diagram types as `build_mermaid`; the text
        starts with ``!include _theme.iuml`` (the theme itself comes from
        `plantuml_theme`). PlantUML ignores text outside @start…@end, so the
        include is repeated inside the block.


        """
        dt = (diagram_type or "graph").lower()
        start, end = {
            "mindmap": ("@startmindmap", "@endmindmap"),
            "gantt": ("@startgantt", "@endgantt"),
        }.get(dt, ("@startuml", "@enduml"))
        head = ["!include _theme.iuml", f"{start} {dt}", "!include _theme.iuml"]

        elements = self._load_elements(project_path)
        el_by_id = {el["id"]: el for el in elements}
        elements = self._select_elements(
            elements, el_by_id, element_id, aspect_name, relation_scope
        )
        if not elements:
            what = self._puml_text(element_id or aspect_name or "project")
            body = [f'note "No matching elements for {what}" as EMPTY']
            if dt in ("mindmap", "gantt"):
                body = (
                    ["* No matching elements"]
                    if dt == "mindmap"
                    else [f"[No matching elements for {what}] lasts 1 day"]
                )
            return "\n".join(head + body + [end]) + "\n"

        if dt == "class":
            body = self._puml_class(elements)
        elif dt == "er":
            body = self._puml_er(elements)
        elif dt == "state":
            body = self._puml_state(elements)
        elif dt == "sequence":
            body = self._puml_sequence(elements)
        elif dt == "gantt":
            body = self._puml_gantt(elements)
        elif dt == "pie":
            body = self._puml_pie(elements)
        elif dt == "mindmap":
            body = self._puml_mindmap(elements, project_path)
        elif dt == "timeline":
            body = self._puml_timeline(elements)
        elif dt == "sankey":
            body = self._puml_sankey(elements, el_by_id)
        elif dt == "cycle":
            nodes, edges = self._cycle_model(elements, el_by_id, element_id)
            body = ["left to right direction"]
            for eid, (label, _color) in nodes.items():
                label = self._puml_text(label.replace("<br/>", "\\n"))
                body.append(f'rectangle "{label}" as {self._puml_id(eid)}')
            for src, label, tgt, dashed in edges:
                arrow = "..>" if dashed else "-->"
                body.append(
                    f"{self._puml_id(src)} {arrow} {self._puml_id(tgt)} : {label}"
                )
        else:  # graph and flowchart
            body = self._puml_graph(
                elements, el_by_id, element_id, aspect_name, relation_scope
            )
        return "\n".join(head + body + [end]) + "\n"

    def _puml_graph(self, elements, el_by_id, element_id, aspect_name, relation_scope):
        node_els, edges = self._graph_model(
            elements, el_by_id, element_id, aspect_name, relation_scope
        )
        lines = ["left to right direction"]
        for el in node_els:
            color = self.ASPECT_COLORS.get(el.get("aspect", ""), self.DEFAULT_COLOR)
            lines.append(
                f'rectangle "{self._puml_text(el.get("title", el["id"]))}"'
                f" as {self._puml_id(el['id'])} {color}"
            )
        for src, tgt, label in edges:
            lines.append(f"{self._puml_id(src)} --> {self._puml_id(tgt)} : {label}")
        return lines

    def _puml_relations(self, ids, el_by_id, arrow):
        lines = []
        for eid in ids:
            for rel_type, targets in el_by_id[eid].get("relationships", {}).items():
                for t in targets:
                    tid = t["target"] if isinstance(t, dict) else t
                    if tid not in ids:
                        continue
                    role = t.get("role", "") if isinstance(t, dict) else ""
                    label = f"{rel_type} ({role})" if role else rel_type
                    lines.append(
                        f"{self._puml_id(eid)} {arrow} {self._puml_id(tid)}"
                        f" : {self._puml_text(label)}"
                    )
        return lines

    def _puml_class(self, elements):
        groups = self._group_by_hierarchy(elements)
        el_by_id = {el["id"]: el for el in elements}
        lines = []
        for entity in groups.entities:
            eid = entity["id"]
            title = self._puml_text(entity.get("title", eid))
            lines.append(f'class "{eid.replace("-", "_")}" as {self._puml_id(eid)} {{')
            lines.append(f"  +String id = {eid}")
            lines.append(f"  +String title = {title}")
            for child in groups.children_of.get(eid, []):
                ctitle = self._puml_text(child.get("title", child["id"]))
                lines.append(f"  +{child.get('data_type', 'String')} {ctitle}")
            for op in entity.get("operations") or []:
                lines.append(f"  +{self._operation_line(op)}")
            lines.append("}")
        for el in groups.standalones:
            title = self._puml_text(el.get("title", el["id"]))
            lines.append(
                f'class "{el["id"].replace("-", "_")}" as {self._puml_id(el["id"])} {{'
            )
            lines.append(f"  +String id = {el['id']}")
            lines.append(f"  +String title = {title}")
            for op in el.get("operations") or []:
                lines.append(f"  +{self._operation_line(op)}")
            lines.append("}")
        ids = {e["id"] for e in groups.entities} | {s["id"] for s in groups.standalones}
        return lines + self._puml_relations(sorted(ids), el_by_id, "-->")

    def _puml_er(self, elements):
        groups = self._group_by_hierarchy(elements)
        el_by_id = {el["id"]: el for el in elements}
        lines = []
        for entity in groups.entities:
            eid = entity["id"]
            lines.append(
                f'entity "{self._sanitize_er_identifier(entity.get("title", eid))}"'
                f" as {self._puml_id(eid)} {{"
            )
            children = groups.children_of.get(eid, [])
            for child in children:
                dtype = self._sanitize_er_identifier(child.get("data_type", "string"))
                lines.append(
                    f"  {self._sanitize_er_identifier(child.get('title', child['id']))} : {dtype}"
                )
            if not children:
                lines.append(f"  id : {eid}")
                if entity.get("element_type"):
                    lines.append(f"  element_type : {entity['element_type']}")
            lines.append("}")
        for el in groups.standalones:
            lines.append(
                f'entity "{self._sanitize_er_identifier(el.get("title", el["id"]))}"'
                f" as {self._puml_id(el['id'])} {{"
            )
            lines.append(f"  id : {el['id']}")
            lines.append("}")
        ids = {e["id"] for e in groups.entities} | {s["id"] for s in groups.standalones}
        return lines + self._puml_relations(sorted(ids), el_by_id, "||--o{")

    def _puml_state(self, elements):
        statuses = sorted({el.get("status", "draft") for el in elements})
        lines = [f'state "{s}" as S_{s}' for s in statuses]
        for st in statuses:
            ids = ", ".join(e["id"] for e in elements if e.get("status", "draft") == st)
            lines.append(f"note right of S_{st} : {ids}")
        lines.append("[*] --> S_draft")
        if "reviewed" in statuses:
            lines.append("S_draft --> S_reviewed")
        if "tested" in statuses:
            lines.append("S_reviewed --> S_tested")
            lines.append("S_tested --> S_reviewed")
        if "confirmed" in statuses:
            lines.append(
                "S_tested --> S_confirmed"
                if "tested" in statuses
                else "S_reviewed --> S_confirmed"
            )
        if "deprecated" in statuses:
            lines.append("S_confirmed --> S_deprecated")
            lines.append("S_deprecated --> [*]")
        lines.append("S_draft --> [*]")
        return lines

    def _puml_sequence(self, elements):
        el_by_id = {el["id"]: el for el in elements}
        lines = [
            f'participant "{self._puml_text(el.get("title", el["id"]))}"'
            f" as {self._puml_id(el['id'])}"
            for el in elements
        ]
        for el in elements:
            for rel_type, targets in el.get("relationships", {}).items():
                for t in targets:
                    tid = t["target"] if isinstance(t, dict) else t
                    role = t.get("role", "") if isinstance(t, dict) else ""
                    label = f"{rel_type} ({role})" if role else rel_type
                    if tid not in el_by_id:
                        lines.append(
                            f'participant "{self._puml_text(tid)}" as {self._puml_id(tid)}'
                        )
                        el_by_id[tid] = {}
                    lines.append(
                        f"{self._puml_id(el['id'])} ->> {self._puml_id(tid)}"
                        f" : {self._puml_text(label)}"
                    )
        return lines

    def _puml_gantt(self, elements):
        import datetime

        lines = [
            "title Specification Elements",
            f"Project starts {datetime.date.today().isoformat()}",
        ]
        ordered = sorted(elements, key=lambda e: (e.get("aspect", "other"),))
        for i, el in enumerate(ordered):
            title = el.get("title", el["id"])[:40].replace(",", " ").replace(":", " ")
            label = self._puml_text(f"{el['id'].replace('-', '')}: {title}")
            label = label.replace("[", "(").replace("]", ")")
            lines.append(f"{'then ' if i else ''}[{label}] lasts 1 day")
        return lines

    def _puml_pie(self, elements: list[dict]) -> list[str]:
        counts: dict[str, int] = {}
        for el in elements:
            a = el.get("aspect", "other")
            counts[a] = counts.get(a, 0) + 1
        lines = ['map "Elements per Aspect" as pie {']
        lines += [f"  {self._puml_text(a)} => {n}" for a, n in sorted(counts.items())]
        return lines + ["}"]

    def _puml_mindmap(self, elements: list[dict], project_path: Path) -> list[str]:
        lines = [f"* {self._puml_text(project_path.name)}"]
        by_aspect: dict[str, list[dict]] = {}
        for el in elements:
            by_aspect.setdefault(el.get("aspect", "other"), []).append(el)
        for aspect, els in sorted(by_aspect.items()):
            lines.append(f"** {self._puml_text(aspect)}")
            for el in els:
                title = self._puml_text(el.get("title", el["id"])[:50])
                lines.append(f"*** {el['id']}")
                lines.append(f"**** {title}")
        return lines

    def _puml_timeline(self, elements: list[dict]) -> list[str]:
        lines = []
        by_aspect: dict[str, list[dict]] = {}
        for el in elements:
            by_aspect.setdefault(el.get("aspect", "other"), []).append(el)
        for aspect, els in sorted(by_aspect.items()):
            lines.append(
                f'package "{self._timeline_text(aspect)}" as {self._puml_id(aspect)} {{'
            )
            for etype, events in self._timeline_periods(els):
                group_id = self._puml_id(f"{aspect}_{etype}")
                lines.append(f'  rectangle "{self._puml_text(etype)}" as {group_id} {{')
                for i, event in enumerate(events):
                    lines.append(
                        f'    card "{self._puml_text(event)}" as {group_id}_{i}'
                    )
                lines.append("  }")
            lines.append("}")
        return lines

    def _puml_sankey(self, elements, el_by_id):
        flows = self._sankey_flows(elements, el_by_id)
        nodes = sorted({n for pair in flows for n in pair})
        lines = [
            f'rectangle "{self._puml_text(n)}" as {self._puml_id(n)}' for n in nodes
        ]
        for (src, tgt), n in sorted(flows.items()):
            lines.append(f"{self._puml_id(src)} --> {self._puml_id(tgt)} : {n}")
        if not nodes:
            lines.append('note "No cross-aspect flows" as NOFLOW')
        return lines

    def _select_elements(
        self,
        elements: list[dict],
        el_by_id: dict[str, dict],
        element_id: str | None,
        aspect_name: str | None,
        relation_scope: str | None,
    ) -> list[dict]:
        """Element selection shared by the Mermaid view and the PlantUML export."""
        # Filter elements
        # Apply element_id filter: focused element + 1-hop outgoing
        # relationships + its own hierarchy chain (parent + children).
        if element_id:
            related_ids = {element_id}

            # 1. Direct outgoing relationships (what this element points to)
            if element_id in el_by_id:
                for _rel_type, targets in (
                    el_by_id[element_id].get("relationships", {}).items()
                ):
                    for t in targets:
                        tid = t["target"] if isinstance(t, dict) else t
                        related_ids.add(tid)

            # 2. Parent chain (walk up)
            current = element_id
            while current:
                el = el_by_id.get(current)
                pid = el.get("parent") if el else None
                if pid and pid in el_by_id:
                    related_ids.add(pid)
                    current = pid
                else:
                    break

            # 3. Children chain for the focused element (recursive)
            def _add_children(eid: str, depth: int = 10) -> None:
                if depth <= 0:
                    return
                el = el_by_id.get(eid)
                if not el:
                    return
                for cid in el.get("children", []):
                    if cid not in related_ids and cid in el_by_id:
                        related_ids.add(cid)
                        _add_children(cid, depth - 1)

            _add_children(element_id)

            # 4. relation_scope element filter: remove elements from
            #    wrong aspects before passing to diagram builder.
            if relation_scope:
                focus_el = el_by_id.get(element_id, {})
                focus_aspect = focus_el.get("aspect", "")
                if relation_scope == "internal":
                    elements = [
                        el for el in elements if el.get("aspect") == focus_aspect
                    ]
                elif relation_scope == "external":
                    elements = [
                        el
                        for el in elements
                        if el.get("aspect") != focus_aspect or el["id"] == element_id
                    ]

            elements = [el for el in elements if el["id"] in related_ids]
        elif aspect_name:
            elements = [el for el in elements if el.get("aspect") == aspect_name]

        return elements

    def render_html(
        self,
        project_path: Path,
        output_path: Path | None = None,
        element_id: str | None = None,
        aspect_name: str | None = None,
    ) -> Path:
        """Render spec as self-contained interactive HTML.

        Opens in default browser when output_path is None (writes to temp).
        """
        mermaid = self.build_mermaid(
            project_path, element_id=element_id, aspect_name=aspect_name
        )
        title = f"Spec Editor — {project_path.name}"
        if element_id:
            title += f" — {element_id}"
        elif aspect_name:
            title += f" — {aspect_name}"

        safe_title = _html.escape(title)
        html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{safe_title}</title>
<script src="https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.min.js"></script>
<style>
  body {{ margin: 0; padding: 20px; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; background: #1a1a2e; color: #eee; }}
  h1 {{ color: #4A90D9; }}
  .mermaid {{ background: #16213e; border-radius: 8px; padding: 20px; }}
  .legend {{ margin-top: 20px; display: flex; gap: 16px; flex-wrap: wrap; }}
  .legend-item {{ display: flex; align-items: center; gap: 6px; }}
  .legend-dot {{ width: 14px; height: 14px; border-radius: 3px; }}
</style>
</head>
<body>
<h1>{safe_title}</h1>
<div class="mermaid">
{mermaid}
</div>
<div class="legend">
{self._build_legend()}
</div>
<script>mermaid.initialize({{ startOnLoad: true, theme: 'dark', securityLevel: 'strict' }});</script>
</body>
</html>"""

        if output_path is None:
            fd, tmp_name = tempfile.mkstemp(suffix=".html")
            os.close(fd)
            output_path = Path(tmp_name)
            auto_open = True
        else:
            auto_open = False

        output_path.write_text(html, encoding="utf-8")

        if auto_open:
            webbrowser.open(f"file://{output_path}")

        return output_path

    # ------------------------------------------------------------------
    # Hierarchy grouping (shared by ER, Class diagrams)
    # ------------------------------------------------------------------

    class HierarchyGroups:
        """Result of _group_by_hierarchy()."""

        def __init__(self) -> None:
            self.entities: list[dict] = []  # elements with children[] — structural
            self.standalones: list[dict] = []  # no parent, no children — leaf roots
            self.leaf_ids: set[str] = set()  # IDs of all leaf (non-structural) elements
            self.children_of: dict[
                str, list[dict]
            ] = {}  # entity_id → direct leaf children

    def _group_by_hierarchy(self, elements: list[dict]) -> HierarchyGroups:
        """Classify elements by structural role based solely on children[].

        Structural (entity): element has children[] (non-empty).
        Leaf (field/step):    element has no children[] (empty or absent).

        Leaves are grouped under their nearest structural ancestor
        (not necessarily the direct parent — this handles arbitrary nesting depth).

        Returns HierarchyGroups with entities, standalones, and children_of mapping.
        """
        result = self.HierarchyGroups()
        el_by_id = {el["id"]: el for el in elements}

        def _find_nearest_structural(eid: str) -> str | None:
            """Walk up parent chain to find nearest structural ancestor."""
            el = el_by_id.get(eid)
            if not el:
                return None
            pid = el.get("parent")
            if not pid:
                return None
            parent = el_by_id.get(pid)
            if not parent:
                return None
            if parent.get("children"):
                return pid  # structural
            return _find_nearest_structural(pid)  # keep walking up

        for el in elements:
            eid = el["id"]
            if el.get("children"):
                # Has children → structural entity
                result.entities.append(el)
            else:
                # No children → leaf
                result.leaf_ids.add(eid)

        # Group leaves under their nearest structural ancestor
        for eid in result.leaf_ids:
            nearest = _find_nearest_structural(eid)
            if nearest:
                result.children_of.setdefault(nearest, []).append(el_by_id[eid])
            else:
                # Leaf with no structural ancestor → standalone entity
                result.standalones.append(el_by_id[eid])

        # Deduplicate children (a leaf may appear multiple times if it has
        # multiple paths in the hierarchy).
        for eid in result.children_of:
            seen = set()
            unique = []
            for child in result.children_of[eid]:
                cid = child["id"]
                if cid not in seen:
                    seen.add(cid)
                    unique.append(child)
            result.children_of[eid] = unique

        return result

    # ------------------------------------------------------------------
    # Diagram type builders
    # ------------------------------------------------------------------

    def _graph_model(
        self,
        elements: list[dict],
        el_by_id: dict[str, dict],
        element_id: str | None,
        aspect_name: str | None,
        relation_scope: str | None = None,
    ) -> tuple[list[dict], list[tuple[str, str, str]]]:
        """Nodes (in view order) and sorted (from, to, label) edges of the graph view."""
        node_els: list[dict] = []

        edges: set[tuple[str, str, str]] = set()
        node_ids: set[str] = set()

        for el in elements:
            eid = el["id"]
            node_ids.add(eid)
            node_els.append(el)

            src_aspect = el.get("aspect", "")
            for rel_type, targets in el.get("relationships", {}).items():
                for t in targets:
                    target_id = t["target"] if isinstance(t, dict) else t

                    # relation_scope filter: compare source and target aspects
                    if relation_scope:
                        tgt_el = el_by_id.get(target_id, {})
                        tgt_aspect = tgt_el.get("aspect", "")
                        same_aspect = src_aspect == tgt_aspect
                        if relation_scope == "internal" and not same_aspect:
                            continue
                        if relation_scope == "external" and same_aspect:
                            continue
                        # When relation_scope is active, allow cross-aspect
                        # targets — they will be rendered as edge destinations.
                    elif element_id or aspect_name:
                        # Without relation_scope, keep current behaviour:
                        # skip targets not in the filtered element set.
                        if target_id not in node_ids and target_id not in {
                            e["id"] for e in elements
                        }:
                            continue

                    edges.add((eid, target_id, rel_type))

        # ── Implicit hierarchy edges from parent / children fields ──
        # Processed AFTER the main loop so node_ids is fully populated,
        # handling elements declared in any order within the aspect.
        # Only adds child→parent edges (not bidirectional) to avoid clutter.
        for el in elements:
            pid = el.get("parent")
            if pid and pid in node_ids:
                edges.add((el["id"], pid, "child_of"))

        # When relation_scope is active, add any cross-aspect target nodes
        # that are referenced by edges but not yet in the diagram.
        if relation_scope:
            for _from, to_id, _label in edges:
                if to_id not in node_ids and to_id in el_by_id:
                    node_ids.add(to_id)
                    node_els.append(el_by_id[to_id])

        return node_els, sorted(edges)

    @implements("REQ-338")
    def _build_graph(
        self,
        elements: list[dict],
        el_by_id: dict[str, dict],
        element_id: str | None,
        aspect_name: str | None,
        relation_scope: str | None = None,
    ) -> str:
        """Build a graph LR diagram: packages by parent, ID/title/child-count nodes.

        A large aspect (more than `GRAPH_TOP_LEVEL_CAP` nodes, no focus element)
        shows only its top level, each node with its child count, plus a note
        "shown N of M".


        """
        lines = ["graph LR"]
        node_els, edges = self._graph_model(
            elements, el_by_id, element_id, aspect_name, relation_scope
        )
        total = len(node_els)
        note = ""
        if aspect_name and not element_id and total > self.GRAPH_TOP_LEVEL_CAP:
            ids = {el["id"] for el in node_els}
            node_els = [el for el in node_els if el.get("parent") not in ids]
            shown = {el["id"] for el in node_els}
            edges = [e for e in edges if e[0] in shown and e[1] in shown]
            note = f"shown {len(node_els)} of {total}"

        shown_ids = {el["id"] for el in node_els}
        child_count = {el["id"]: len(el.get("children") or []) for el in node_els}

        def node_lines(el: dict, indent: str) -> list[str]:
            eid = el["id"]
            color = self.ASPECT_COLORS.get(el.get("aspect", ""), self.DEFAULT_COLOR)
            title = str(el.get("title", eid)).replace('"', "'")
            label = f"{eid}<br/>{title}"
            if child_count[eid]:
                label += f"<br/>({child_count[eid]})"
            safe = eid.replace("-", "_")
            return [
                f'{indent}{safe}["{label}"]',
                f"{indent}style {safe} fill:{color},stroke:#333,color:#fff",
            ]

        packages: dict[str, list[dict]] = {}
        for el in node_els:
            pid = el.get("parent")
            if pid and pid in shown_ids:
                packages.setdefault(pid, []).append(el)
        by_id = {el["id"]: el for el in node_els}

        def emit(el: dict, indent: str) -> list[str]:
            members = packages.get(el["id"])
            if not members:
                return node_lines(el, indent)
            safe = el["id"].replace("-", "_")
            title = str(el.get("title", el["id"])).replace('"', "'")
            out = [
                f'{indent}subgraph pkg_{safe}["{el["id"]} {title} ({child_count[el["id"]]})"]'
            ]
            out += node_lines(el, indent + "  ")
            for m in members:
                out += emit(m, indent + "  ")
            out.append(f"{indent}end")
            return out

        for el in node_els:
            pid = el.get("parent")
            if pid and pid in by_id:
                continue  # emitted inside its parent's package
            lines += emit(el, "  ")

        edge_lines = []
        for from_id, to_id, label in edges:
            safe_from = from_id.replace("-", "_")
            safe_to = to_id.replace("-", "_")
            edge_lines.append(f"  {safe_from} -->|{label}| {safe_to}")
        if note:
            edge_lines.append(f'  NOTE_SHOWN["{note}"]')
            edge_lines.append("  style NOTE_SHOWN fill:#fff,stroke:#999,color:#333")

        return "\n".join(lines + edge_lines)

    @staticmethod
    def _operation_line(op) -> str:
        """`name(inputs): outputs` — one class operation, as the UML drawing shows it."""
        if not isinstance(op, dict):
            return str(op).replace('"', "'")
        join = lambda v: (
            ", ".join(map(str, v)) if isinstance(v, (list, tuple)) else str(v or "")
        )
        line = f"{op.get('name', '')}({join(op.get('inputs'))})"
        outputs = join(op.get("outputs"))
        return (f"{line}: {outputs}" if outputs else line).replace('"', "'")

    @implements("COM-1298", note="operations compartment, same as the drawing")
    def _build_class_diagram(self, elements: list[dict], project_path: Path) -> str:
        """Build a classDiagram using hierarchy grouping.

        Elements with children[] are classes. Elements without children are
        attributes/methods and are grouped inside their nearest ancestor class.
        Standalone elements (no parent, no children) become empty classes.
        """
        groups = self._group_by_hierarchy(elements)
        lines = ["classDiagram"]

        # Render classes with their attributes
        for entity in groups.entities:
            eid = entity["id"]
            safe_eid = eid.replace("-", "_")
            title = entity.get("title", eid).replace('"', "'")
            lines.append(f"  class {safe_eid} {{")
            lines.append(f"    +String id = {eid}")
            lines.append(f"    +String title = {title}")

            # Children that are leaves → class members
            for child in groups.children_of.get(eid, []):
                cid = child["id"]
                ctitle = child.get("title", cid).replace('"', "'")
                dtype = child.get("data_type", "String")
                lines.append(f"    +{dtype} {ctitle}")

            for op in entity.get("operations") or []:
                lines.append(f"    +{self._operation_line(op)}")

            lines.append("  }")

            # Color by aspect
            aspect = entity.get("aspect", "")
            color = self.ASPECT_COLORS.get(aspect, self.DEFAULT_COLOR)
            lines.append(f"  style {safe_eid} fill:{color},stroke:#333,color:#fff")

        # Standalone elements → empty classes
        for el in groups.standalones:
            eid = el["id"]
            safe_eid = eid.replace("-", "_")
            title = el.get("title", eid).replace('"', "'")
            lines.append(f"  class {safe_eid} {{")
            lines.append(f"    +String id = {eid}")
            lines.append(f"    +String title = {title}")
            for op in el.get("operations") or []:
                lines.append(f"    +{self._operation_line(op)}")
            lines.append("  }")
            aspect = el.get("aspect", "")
            color = self.ASPECT_COLORS.get(aspect, self.DEFAULT_COLOR)
            lines.append(f"  style {safe_eid} fill:{color},stroke:#333,color:#fff")

        # Relationships — only between structural elements (entities + standalones)
        structural_ids = {e["id"] for e in groups.entities} | {
            s["id"] for s in groups.standalones
        }
        el_by_id = {el["id"]: el for el in elements}
        for eid in structural_ids:
            src_el = el_by_id.get(eid)
            if not src_el:
                continue
            src_safe = eid.replace("-", "_")
            for rel_type, targets in src_el.get("relationships", {}).items():
                for t in targets:
                    tid = t["target"] if isinstance(t, dict) else t
                    if tid not in structural_ids:
                        continue
                    role = t.get("role", "") if isinstance(t, dict) else ""
                    label = f"{rel_type}"
                    if role:
                        label += f" ({role})"
                    tgt_safe = tid.replace("-", "_")
                    lines.append(f"  {src_safe} --> {tgt_safe} : {label}")

        return "\n".join(lines)

    # ------------------------------------------------------------------
    # ER diagram helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _sanitize_er_identifier(s: str) -> str:
        """Sanitize a string for use as a Mermaid ER identifier.

        Mermaid ER entity names and field type/name must be valid identifiers:
        alphanumeric + underscore only. All other characters are replaced with
        underscore, and consecutive underscores are collapsed.
        """
        import re

        result = re.sub(r"[^a-zA-Z0-9_]", "_", s)
        result = re.sub(r"_+", "_", result)
        result = result.strip("_")
        return result or "_"  # never return empty

    def _build_er_diagram(self, elements: list[dict]) -> str:
        """Build an entity-relationship diagram using hierarchy grouping.

        Elements with children[] are entities. Elements without children are
        fields/attributes and are grouped inside their nearest ancestor entity.
        Standalone elements (no parent, no children) become entities without attributes.

        Only relationships between entity-level elements are shown.
        """
        groups = self._group_by_hierarchy(elements)
        lines = ["erDiagram"]

        el_by_id = {el["id"]: el for el in elements}

        # Render entities with their field children
        for entity in groups.entities:
            eid = entity["id"]
            title = entity.get("title", eid)
            safe_title = self._sanitize_er_identifier(title)

            lines.append(f"  {safe_title} {{")

            children = groups.children_of.get(eid, [])
            if children:
                for child in children:
                    ctitle = child.get("title", child["id"])
                    dtype = child.get("data_type", "string")
                    safe_ctitle = self._sanitize_er_identifier(ctitle)
                    safe_dtype = self._sanitize_er_identifier(dtype)
                    lines.append(f"    {safe_dtype} {safe_ctitle}")
            else:
                # Entity with no leaf children: show it exists
                eltype = entity.get("element_type", "")
                lines.append(f'    string id "{eid}"')
                if eltype:
                    lines.append(f'    string element_type "{eltype}"')

            lines.append("  }")

        # Standalone → entities without attributes
        for el in groups.standalones:
            eid = el["id"]
            title = el.get("title", eid)
            safe_title = self._sanitize_er_identifier(title)
            lines.append(f"  {safe_title} {{")
            lines.append(f'    string id "{eid}"')
            lines.append("  }")

        # Relationships — only between structural elements
        structural_ids = {e["id"] for e in groups.entities} | {
            s["id"] for s in groups.standalones
        }

        for eid in structural_ids:
            src_el = el_by_id.get(eid)
            if not src_el:
                continue
            src_title = self._sanitize_er_identifier(src_el.get("title", eid))
            for rel_type, targets in src_el.get("relationships", {}).items():
                for t in targets:
                    tid: Any = t["target"] if isinstance(t, dict) else t
                    if tid not in structural_ids:
                        continue
                    tgt_el = el_by_id.get(tid)
                    if not tgt_el:
                        continue
                    tgt_title = self._sanitize_er_identifier(tgt_el.get("title", tid))
                    role = t.get("role", "") if isinstance(t, dict) else ""
                    label = f"{rel_type}"
                    if role:
                        label += f" ({role})"
                    lines.append(f'  {src_title} ||--o{{ {tgt_title} : "{label}"')

        return "\n".join(lines)

    def _build_state_diagram(
        self, elements: list[dict], el_by_id: dict[str, dict]
    ) -> str:
        """Build a state diagram showing element statuses and transitions."""
        lines = ["stateDiagram-v2"]

        # Collect unique statuses
        statuses = sorted({el.get("status", "draft") for el in elements})
        for s in statuses:
            lines.append(f'  state "{s}" as {s}')

        # Show elements in each status
        for st in statuses:
            els_in_status = [el for el in elements if el.get("status", "draft") == st]
            if els_in_status:
                ids = ", ".join(e["id"] for e in els_in_status)
                lines.append(f"  note right of {st}")
                lines.append(f"    {ids}")
                lines.append("  end note")

        # Typical status transitions
        lines.append("  [*] --> draft")
        if "reviewed" in statuses:
            lines.append("  draft --> reviewed")
        if "tested" in statuses:
            lines.append("  reviewed --> tested")
            lines.append("  tested --> reviewed")
        if "confirmed" in statuses:
            lines.append(
                "  tested --> confirmed"
                if "tested" in statuses
                else "  reviewed --> confirmed"
            )
        if "deprecated" in statuses:
            lines.append("  confirmed --> deprecated")
            lines.append("  deprecated --> [*]")
        lines.append("  draft --> [*]")

        return "\n".join(lines)

    def _build_sequence_diagram(
        self, elements: list[dict], el_by_id: dict[str, dict]
    ) -> str:
        """Build a sequence diagram showing element interaction flow."""
        lines = ["sequenceDiagram"]

        # Use participants from the elements set
        participants_seen: set[str] = set()
        for el in elements:
            eid = el["id"]
            if eid not in participants_seen:
                participants_seen.add(eid)
                title = el.get("title", eid)
                lines.append(f"  participant {eid} as {title}")

        # Messages from relationships
        for el in elements:
            for rel_type, targets in el.get("relationships", {}).items():
                for t in targets:
                    tid = t["target"] if isinstance(t, dict) else t
                    role = t.get("role", "") if isinstance(t, dict) else ""
                    note = f"{rel_type}"
                    if role:
                        note += f" ({role})"
                    lines.append(f"  {el['id']} ->> {tid}: {note}")

        return "\n".join(lines)

    def _build_gantt(self, elements: list[dict]) -> str:
        """Build a Gantt chart showing elements grouped by aspect."""
        import datetime

        today = datetime.date.today().isoformat()
        lines = ["gantt", "  title Specification Elements", "  dateFormat YYYY-MM-DD"]

        # Group by aspect
        by_aspect: dict[str, list[dict]] = {}
        for el in elements:
            aspect = el.get("aspect", "other")
            by_aspect.setdefault(aspect, []).append(el)

        # Gantt: flat list with :after chain.
        # Mermaid 11 limitations:
        #  - Sections break :after references (can't cross section boundaries).
        #  - Hyphens AND underscores in :after IDs are parsed as operators.
        # Workaround: strip all separators from IDs (MOD003), no sections.
        prev_id = None
        for aspect, els in sorted(by_aspect.items()):
            for el in els:
                eid = el["id"]
                safe_eid = eid.replace("-", "")
                title = el.get("title", eid)[:40]
                safe_title = title.replace(",", " ").replace(":", " ")
                label = safe_title
                if prev_id:
                    safe_prev = prev_id.replace("-", "")
                    lines.append(f"  {safe_eid}: {label} :after {safe_prev}, 1d")
                else:
                    lines.append(f"  {safe_eid}: {label} :{today}, 1d")
                prev_id = eid

        return "\n".join(lines)

    def _build_pie(self, elements: list[dict]) -> str:
        """Build a pie chart showing elements per aspect."""
        lines = ["pie title Elements per Aspect"]

        by_aspect: dict[str, int] = {}
        for el in elements:
            aspect = el.get("aspect", "other")
            by_aspect[aspect] = by_aspect.get(aspect, 0) + 1

        for aspect, count in sorted(by_aspect.items()):
            lines.append(f'  "{aspect}" : {count}')

        return "\n".join(lines)

    def _build_mindmap(
        self,
        elements: list[dict],
        el_by_id: dict[str, dict],
        project_path: Path,
    ) -> str:
        """Build a mindmap with project root, aspects, and elements."""
        lines = ["mindmap"]
        lines.append(f"  root(({project_path.name}))")

        # Group by aspect
        by_aspect: dict[str, list[dict]] = {}
        for el in elements:
            aspect = el.get("aspect", "other")
            by_aspect.setdefault(aspect, []).append(el)

        for aspect, els in sorted(by_aspect.items()):
            lines.append(f"    {aspect}")
            for el in els:
                eid = el["id"]
                title = el.get("title", eid)[:50]
                safe_title = title.replace('"', "'")
                lines.append(f"      {eid}")
                lines.append(f"        {safe_title}")

        return "\n".join(lines)

    # Mermaid's timeline grammar treats ``:`` (period/event separator) and
    # ``;``/``#`` as syntax, and a line break ends a statement — a title such
    # as "ran reengineer …, got the following error: " broke the whole
    # diagram with "Parse error … got 'INVALID'". Labels are sanitized via
    # ``_timeline_text`` everywhere below, and that must stay.
    #
    # Mermaid lays a timeline's periods out horizontally and stacks each
    # period's events vertically underneath it — one period per ELEMENT
    # (the original approach) turned a 41-element aspect (e.g. "sources")
    # into a 41-column strip with unreadable labels. Periods are now the
    # element TYPES (``element_type``, as declared by the methodology),
    # ordered by how many elements have that type (most common first); the
    # elements themselves become the events listed under their type's
    # column, as "ID – title". A period's extra events (beyond the first)
    # are emitted using Mermaid's documented blank-period continuation
    # syntax (``    : event``, no period label repeated) rather than
    # repeating the period text.
    _TIMELINE_MAX_PER_SECTION = 30
    _TIMELINE_MAX_EVENTS_PER_PERIOD = 12
    _TIMELINE_LABEL_LEN = 40

    @classmethod
    def _timeline_text(cls, text: str, limit: int | None = None) -> str:
        cleaned = " ".join(
            str(text or "")
            .replace(":", " -")
            .replace(";", ",")
            .replace("#", " ")
            .split()
        )
        limit = limit or cls._TIMELINE_LABEL_LEN
        if len(cleaned) > limit:
            cleaned = cleaned[: limit - 1].rstrip() + "…"
        return cleaned or "-"

    @classmethod
    def _timeline_event_text(cls, e: dict) -> str:
        """Sanitized "ID – title" label for one element's event line."""
        eid = cls._timeline_text(e["id"])
        title = cls._timeline_text(e.get("title") or e["id"])
        return f"{eid} – {title}"

    def _build_timeline(self, elements: list[dict]) -> str:
        """Build a timeline grouped by aspect; periods are element types."""
        lines = ["timeline", "  title Specification Elements"]

        # Group by aspect
        by_aspect: dict[str, list[dict]] = {}
        for el in elements:
            aspect = el.get("aspect", "other")
            by_aspect.setdefault(aspect, []).append(el)

        for aspect, els in sorted(by_aspect.items()):
            lines.append(f"  section {self._timeline_text(aspect)}")
            lines.extend(self._build_timeline_section(els))

        return "\n".join(lines)

    def _build_timeline_section(self, els: list[dict]) -> list[str]:
        return [
            f"    {period + ' ' if i == 0 else ''}: {event}"
            for period, events in self._timeline_periods(els)
            for i, event in enumerate(events)
        ]

    def _timeline_periods(self, els: list[dict]) -> list[tuple[str, list[str]]]:
        """Periods = element types (most common first); events = elements.

        ``_TIMELINE_MAX_PER_SECTION`` caps the total number of event lines
        emitted for the whole section — the same cap the old one-period-
        per-element code applied per aspect, now applied as a total across
        all type columns. ``_TIMELINE_MAX_EVENTS_PER_PERIOD`` additionally
        caps how many elements are listed under any single type before the
        rest collapse into a trailing "+N more" event.
        """
        by_type: dict[str, list[dict]] = {}
        for e in els:
            etype = e.get("element_type") or "other"
            by_type.setdefault(etype, []).append(e)
        ordered_types = sorted(by_type.items(), key=lambda kv: (-len(kv[1]), kv[0]))

        periods: list[tuple[str, list[str]]] = []
        shown_total = 0
        cap = self._TIMELINE_MAX_PER_SECTION
        dropped_types = 0
        dropped_elements = 0
        for etype, type_els in ordered_types:
            if shown_total >= cap:
                # The section cap was already reached by earlier (larger)
                # types — don't silently drop these ones without a trace;
                # fold them into a trailing summary line below instead.
                dropped_types += 1
                dropped_elements += len(type_els)
                continue
            period = self._timeline_text(etype)
            budget = min(self._TIMELINE_MAX_EVENTS_PER_PERIOD, cap - shown_total)
            display = type_els[:budget]
            events = [self._timeline_event_text(e) for e in display]
            periods.append((period, events))
            shown_total += len(display)
            rest = len(type_els) - len(display)
            if rest > 0:
                events.append(f"+{rest} more")
                shown_total += 1

        if dropped_types:
            noun = "type" if dropped_types == 1 else "types"
            periods[-1][1].append(
                f"+{dropped_elements} more ({dropped_types} more {noun})"
            )

        return periods

    def _build_sankey(self, elements: list[dict], el_by_id: dict[str, dict]) -> str:
        return "\n".join(
            ["sankey-beta"]
            + [
                f"  {src},{tgt},{count}"
                for (src, tgt), count in sorted(
                    self._sankey_flows(elements, el_by_id).items()
                )
            ]
        )

    def _sankey_flows(self, elements, el_by_id) -> dict[tuple[str, str], int]:
        """Build a Sankey diagram showing relationships between aspects.

        Mermaid Sankey requires a strictly acyclic (DAG) graph. We:
        1. Count all flows between aspects
        2. Merge bidirectional pairs into net direction
        3. Topologically sort nodes; remove back-edges that create cycles
        """
        # 1. Count flows between aspects
        aspect_flows: dict[tuple[str, str], int] = {}
        for el in elements:
            src_aspect = el.get("aspect", "other")
            for _rel_type, targets in el.get("relationships", {}).items():
                for t in targets:
                    tid = t["target"] if isinstance(t, dict) else t
                    tgt = el_by_id.get(tid, {})
                    tgt_aspect = tgt.get("aspect", "other") if tgt else "other"
                    if src_aspect == tgt_aspect:
                        continue
                    key = (src_aspect, tgt_aspect)
                    aspect_flows[key] = aspect_flows.get(key, 0) + 1

        # 2. Merge bidirectional flows
        merged: dict[tuple[str, str], int] = {}
        processed: set[tuple[str, str]] = set()
        for (src, tgt), count in sorted(aspect_flows.items()):
            if (src, tgt) in processed:
                continue
            reverse = (tgt, src)
            reverse_count = aspect_flows.get(reverse, 0)
            if reverse_count > 0:
                processed.add(reverse)
                net = count - reverse_count
                if net > 0:
                    merged[(src, tgt)] = net
                elif net < 0:
                    merged[(tgt, src)] = -net
                # net == 0: omit
            else:
                merged[(src, tgt)] = count

        # 3. Greedy DAG: add edges in descending weight order,
        #    skipping those that would create a cycle (detected via DFS).
        # Collect nodes
        nodes: set[str] = set()
        for s, t in merged:
            nodes.add(s)
            nodes.add(t)

        # Sort edges by weight descending
        sorted_edges = sorted(merged.items(), key=lambda x: -x[1])

        # Build adjacency for cycle detection
        adj_dag: dict[str, set[str]] = {n: set() for n in nodes}
        acyclic: dict[tuple[str, str], int] = {}

        def _would_cycle(src: str, tgt: str) -> bool:
            """Check if adding src→tgt creates a cycle (DFS from tgt back to src)."""
            visited: set[str] = set()
            stack = [tgt]
            while stack:
                v = stack.pop()
                if v == src:
                    return True
                if v in visited:
                    continue
                visited.add(v)
                stack.extend(adj_dag.get(v, set()))
            return False

        for (src, tgt), count in sorted_edges:
            if src == tgt:
                continue
            if not _would_cycle(src, tgt):
                acyclic[(src, tgt)] = count
                adj_dag[src].add(tgt)

        return acyclic

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _load_elements(self, project_path: Path) -> list[dict]:
        """Load all elements from aspects/ directory."""
        aspects_dir = project_path / "aspects"
        if not aspects_dir.is_dir():
            return []

        elements = []
        for md_file in sorted(aspects_dir.rglob("*.md")):
            try:
                post = frontmatter.load(str(md_file))
                el = dict(post.metadata)
                # Skip elements without required 'id' field (e.g. README.md, template files)
                if "id" not in el:
                    continue
                # Normalize relationships from various frontmatter formats
                if "relationships" not in el:
                    rels = {}
                    for key in (
                        "relates_to",
                        "implements",
                        "derived_from",
                        "covered_by",
                        "depends_on",
                    ):
                        val = el.get(key)
                        if val:
                            rels[key] = val if isinstance(val, list) else [val]
                    if rels:
                        el["relationships"] = rels
                elements.append(el)
            except Exception:
                continue

        return elements

    def _build_legend(self) -> str:
        """Build HTML legend showing aspect colors."""
        items = []
        for aspect, color in self.ASPECT_COLORS.items():
            items.append(
                f'<div class="legend-item">'
                f'<div class="legend-dot" style="background:{color}"></div>'
                f"<span>{aspect}</span>"
                f"</div>"
            )
        return "\n".join(items)

    @implements("COM-850")
    def _build_cycle(
        self,
        elements: list[dict],
        el_by_id: dict[str, dict],
        focus_id: str | None,
    ) -> str:
        """Build a Mermaid graph showing the cycle traceability chain.

        Shows: bug → derived_from → affected requirement → @implements → code
        → emit_op_event → operations log → LogAnalyzer → bug (cycle closed).


        """
        nodes, edges = self._cycle_model(elements, el_by_id, focus_id)
        lines = ["graph LR"]
        for eid, (label, color) in nodes.items():
            style = f":::{color}" if color else ""
            lines.append(f'    {eid}["{label}"]{style}')
        for src, label, tgt, dashed in edges:
            arrow = "-.->" if dashed else "-->"
            lines.append(f'    {src} {arrow}|"{label}"| {tgt}')
        for name, color in (
            ("requirement", "#4a9"),
            ("code", "#49e"),
            ("bug", "#e44"),
            ("fix", "#49e"),
            ("log", "#999"),
        ):
            lines.append(f"    classDef {name} fill:{color},stroke:#333,color:#fff")
        return "\n".join(lines)

    @implements("COM-2142")
    def _cycle_model(
        self,
        elements: list[dict],
        el_by_id: dict[str, dict],
        focus_id: str | None,
    ) -> tuple[dict[str, tuple[str, str]], list[tuple[str, str, str, bool]]]:
        """Shared cycle nodes and links, including synthetic log nodes."""
        nodes: dict[str, tuple[str, str]] = {}
        edges: list[tuple[str, str, str, bool]] = []
        added_nodes: set[str] = set()
        added_edges: set[tuple[str, str, str]] = set()  # (src, label, tgt)

        def _node_id(eid: str) -> str:
            return eid.replace("-", "_").replace(".", "_")

        def _label(el: dict) -> str:
            tid = el.get("title", el["id"])[:60]
            return tid.replace('"', "'")

        def _add_node(eid: str, el: dict, color: str = "") -> str:
            nid = _node_id(eid)
            if nid not in added_nodes:
                lbl = _label(el)
                nodes[nid] = (lbl, color)
                added_nodes.add(nid)
            return nid

        def _add_edge(src: str, label: str, tgt: str) -> None:
            key = (src, label, tgt)
            if key not in added_edges:
                edges.append((_node_id(src), label, _node_id(tgt), False))
                added_edges.add(key)

        # Determine focus: specific bug, specific module, or overview.
        bug_elements = [e for e in elements if e["id"].startswith("SRC-BUG-")]

        if focus_id:
            # Show chain for focused element.
            if focus_id not in el_by_id:
                nodes["NONE"] = (f"Element {focus_id} not found", "")
                return nodes, edges

            focus_el = el_by_id[focus_id]

            if focus_id.startswith("SRC-BUG-"):
                # Bug → affected requirements → code → logs → back to bug.
                _add_node(focus_id, focus_el, "bug")

                for rtype, targets in focus_el.get("relationships", {}).items():
                    for t in targets:
                        tid = t["target"] if isinstance(t, dict) else t
                        if tid in el_by_id:
                            _add_node(tid, el_by_id[tid], "requirement")
                            _add_edge(focus_id, rtype, tid)

                            # Find elements that implement this requirement.
                            for eid, el in el_by_id.items():
                                for rt, tgs in el.get("relationships", {}).items():
                                    for tg in tgs:
                                        tgid = (
                                            tg["target"] if isinstance(tg, dict) else tg
                                        )
                                        if tgid == tid and rt == "implements":
                                            _add_node(eid, el, "code")
                                            _add_edge(eid, rt, tid)
                                            # Add log node.
                                            log_id = f"logs_{tid}"
                                            if log_id not in added_nodes:
                                                nodes[_node_id(log_id)] = (
                                                    f"Operations log<br/>({tid})",
                                                    "",
                                                )
                                                added_nodes.add(_node_id(log_id))
                                            _add_edge(eid, "emit_op_event", log_id)
                                            _add_edge(log_id, "LogAnalyzer", focus_id)

            elif focus_id.startswith("MOD-"):
                # Module → all bugs affecting it.
                _add_node(focus_id, focus_el, "requirement")

                for bug in bug_elements:
                    for rtype, targets in bug.get("relationships", {}).items():
                        for t in targets:
                            tid = t["target"] if isinstance(t, dict) else t
                            if tid == focus_id:
                                _add_node(bug["id"], bug, "bug")
                                _add_edge(bug["id"], rtype, focus_id)

                                # Spec changes derived from this bug.
                                for eid, el in el_by_id.items():
                                    for ref in el.get("derived_from", []):
                                        if ref == bug["id"] and eid != bug["id"]:
                                            _add_node(eid, el, "fix")
                                            _add_edge(eid, "derived_from", bug["id"])

            else:
                _add_node(focus_id, focus_el)
        else:
            # Overview: show abstract loop structure.
            nodes.update(
                {
                    "REQ": ("Requirements<br/>(MOD, SCN, NFR)", "requirement"),
                    "CODE": ("Code<br/>(@implements)", "code"),
                    "LOGS": ("Operations log", "log"),
                    "BUG": ("Bug Reports<br/>(SRC-BUG-*)", "bug"),
                    "SPEC": ("Spec Updates<br/>(NFR, STP)", "fix"),
                }
            )
            edges.extend(
                [
                    ("REQ", "@implements", "CODE", False),
                    ("CODE", "emit_op_event", "LOGS", False),
                    ("LOGS", "LogAnalyzer", "BUG", False),
                    ("BUG", "derived_from", "REQ", False),
                    ("BUG", "SpecUpdater", "SPEC", False),
                    ("SPEC", "next deploy", "CODE", True),
                ]
            )

        return nodes, edges
