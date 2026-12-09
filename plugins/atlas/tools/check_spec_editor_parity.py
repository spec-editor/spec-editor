"""Development-only compatibility check against Spec Editor's own parser.

Run with Spec Editor's Python environment; Python is not an app dependency.
No storage objects, mutation tools, or journalling methodology loaders run.
"""

import json
import sys
import urllib.request
from collections import Counter
from pathlib import Path

root = Path(sys.argv[1]).resolve()
api = sys.argv[2] if len(sys.argv) > 2 else "http://127.0.0.1:4317"
sys.path.insert(0, str(root))
from src.config.methodology import Methodology  # noqa: E402
from src.storage.parser import ParseSchema, parse_md_file  # noqa: E402

with urllib.request.urlopen(f"{api}/api/snapshot") as response:
    snapshot = json.load(response)
assert Path(snapshot["sourcePath"]) == root
schema = ParseSchema.from_methodology(
    Methodology.model_validate(snapshot["methodology"])
)
actual = {element["id"]: element for element in snapshot["elements"]}
expected_edges: Counter[tuple] = Counter()
parsed = {}
metadata_fields = {
    "linked_at",
    "source_version",
    "target_version",
    "confirmed_by",
    "confirmed_at",
}


def metadata_key(metadata):
    return json.dumps(
        {
            key: value
            for key, value in metadata.items()
            if key in metadata_fields and value is not None
        },
        sort_keys=True,
    )


for path in sorted((root / "aspects").rglob("*.md")):
    if "_deleted" in path.relative_to(root / "aspects").parts:
        continue
    element = parse_md_file(path, schema=schema)
    parsed[element.id] = element
    received = actual[element.id]
    expected = {
        "id": element.id,
        "title": element.title,
        "aspect": element.aspect,
        "elementType": element.element_type,
        "status": element.status.value,
        "parent": element.parent,
        "children": element.children,
        "tags": element.tags,
        "sourcePath": str(path.relative_to(root)),
    }
    assert received == expected, f"Summary mismatch: {element.id}"
    for kind, entries in element.relationships.items():
        for entry in entries:
            expected_edges[
                (
                    element.id,
                    entry.target,
                    kind,
                    entry.role,
                    "relationship",
                    metadata_key(entry.model_dump()),
                )
            ] += 1
    for kind in ("parent", "children", "derived_from", "covered_by"):
        values = getattr(element, kind)
        if isinstance(values, str):
            values = [values]
        for target in values or []:
            expected_edges[
                (
                    element.id,
                    target,
                    "child" if kind == "children" else kind,
                    kind,
                    "frontmatter_reference",
                    "{}",
                )
            ] += 1
assert set(actual) == set(parsed), "Element set differs"
actual_edges = Counter(
    (
        edge["source"],
        edge["target"],
        edge["relationshipType"],
        edge["role"],
        edge["origin"],
        metadata_key(edge["metadata"]),
    )
    for edge in snapshot["relationships"]
)
assert actual_edges == expected_edges, (
    "Relationship identity or confirmation/version metadata differs"
)
sample = [
    eid
    for eid in ("ENT-002", "MOD-004", "COM-001", "FIE-010", "SCN-001", "SRC-090")
    if eid in parsed
]
for eid in sample:
    with urllib.request.urlopen(f"{api}/api/elements/{eid}") as response:
        detail = json.load(response)
    assert detail["attributes"] == parsed[eid].attributes, f"Attributes mismatch: {eid}"
    assert detail["content"] == parsed[eid].content, f"Content mismatch: {eid}"
print(
    json.dumps(
        {
            "elements_checked": len(parsed),
            "relationship_records_checked": sum(expected_edges.values()),
            "detail_samples_checked": len(sample),
            "result": "parity passed",
        },
        indent=2,
    )
)
