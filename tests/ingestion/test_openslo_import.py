"""Tests for the OpenSLO -> `metrics` aspect importer (COM-562)."""

from pathlib import Path

import pytest

from src.config._data_path import data_path
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus
from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH

METHODOLOGY_PATH = SAMPLE_METHODOLOGY_PATH


@pytest.fixture(autouse=True)
def _methodology_in_project(tmp_path: Path) -> None:
    # FilesystemStorage's parse schema needs the methodology in the project
    # dir to recognize `metric_name`/`target`/etc. as attributes rather than
    # ad-hoc relationship types (src/storage/parser.py:ParseSchema).
    (tmp_path / "methodology.yaml").write_text(
        METHODOLOGY_PATH.read_text(encoding="utf-8"), encoding="utf-8"
    )


OPENSLO_YAML = """\
apiVersion: openslo/v1
kind: SLO
metadata:
  name: checkout-availability
spec:
  service: checkout
  description: 99.9% of checkout requests succeed
  indicatorRef: checkout-success-rate
  objectives:
    - target: 0.999
"""

OPENSLO_YAML_UPDATED = """\
apiVersion: openslo/v1
kind: SLO
metadata:
  name: checkout-availability
spec:
  service: checkout
  description: 99.95% of checkout requests succeed
  indicatorRef: checkout-success-rate
  objectives:
    - target: 0.9995
"""


def _import(
    tmp_path: Path, storage: FilesystemStorage, yaml_text: str, name: str = "slo.yaml"
):
    from src.ingestion.openslo_import import import_openslo

    openslo_path = tmp_path / name
    openslo_path.write_text(yaml_text, encoding="utf-8")
    return import_openslo(storage, openslo_path)


def test_openslo_import_metrics_aspect_creates_gauge(tmp_path: Path) -> None:
    storage = FilesystemStorage(tmp_path)

    report = _import(tmp_path, storage, OPENSLO_YAML)

    assert len(report.created) == 1
    gauge = storage.read_element(report.created[0])
    assert gauge.aspect == "metrics"
    assert gauge.element_type == "gauge"
    assert gauge.title == "checkout-availability"
    assert gauge.attributes["metric_name"] == "checkout-success-rate"
    assert gauge.attributes["target"] == "0.999"
    assert gauge.provenance.source.startswith("openslo:")


def test_openslo_import_is_idempotent(tmp_path: Path) -> None:
    storage = FilesystemStorage(tmp_path)

    first = _import(tmp_path, storage, OPENSLO_YAML)
    second = _import(tmp_path, storage, OPENSLO_YAML_UPDATED)

    assert len(first.created) == 1
    assert second.created == []
    assert second.updated == first.created

    gauge = storage.read_element(first.created[0])
    assert gauge.attributes["target"] == "0.9995"
    assert storage.count_aspect("metrics") == 1


def test_openslo_import_does_not_touch_manual_elements(tmp_path: Path) -> None:
    storage = FilesystemStorage(tmp_path)
    storage.write_element(
        Element(
            id="GAU-900",
            aspect="metrics",
            element_type="gauge",
            title="manual_gauge",
            status=ElementStatus.DRAFT,
            attributes={"metric_name": "manual_metric"},
        )
    )

    report = _import(tmp_path, storage, OPENSLO_YAML)

    assert report.created and report.created[0] != "GAU-900"
    manual = storage.read_element("GAU-900")
    assert manual.attributes["metric_name"] == "manual_metric"
    assert storage.count_aspect("metrics") == 2
