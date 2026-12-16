"""REQ-263/REQ-278: runner facts and worker settings are outside the HOST schema."""

import pytest
import yaml

from src.config._data_path import data_path
from src.config.methodology import (
    export_effective_methodology,
    host_attr,
    load_methodology,
)

RUNNER_ATTRIBUTES = {"cpus", "free_memory_mb", "runners", "e2e_workers"}
METHODOLOGIES = sorted(data_path("methodologies").glob("*.yaml"))


@pytest.mark.parametrize("path", METHODOLOGIES, ids=lambda path: path.name)
def test_host_excludes_runner_attributes_before_and_after_kernel_merge(path):
    """Check every shipped copy and the effective schema exported to clients."""
    declared = yaml.safe_load(path.read_text(encoding="utf-8"))
    effective = export_effective_methodology(load_methodology(path))
    documents = [
        (effective, "elementTypes", "commonAttributes"),
    ]
    if "aspects" in declared:
        documents.insert(0, (declared, "element_types", "common_attributes"))
    for document, types_key, common_key in documents:
        host = next(
            element_type
            for aspect in document["aspects"]
            if aspect["name"] == "implementation"
            for element_type in aspect[types_key]
            if element_type["name"] == "host"
        )
        names = {attribute["name"] for attribute in host["attributes"]}
        names.update(attribute["name"] for attribute in document.get(common_key, []))
        assert names.isdisjoint(RUNNER_ATTRIBUTES)
        assert {"kind", "repository", "runner_labels", "onboarding"} <= names


@pytest.mark.parametrize("name", sorted(RUNNER_ATTRIBUTES))
def test_kernel_rejects_runner_attribute_access(name):
    with pytest.raises(ValueError, match=f"host attribute '{name}' is not declared"):
        host_attr(name)
