"""CLI ``element add`` and ``--check`` criteria."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from click.testing import CliRunner

from src.cli.commands import cli
from src.config._data_path import data_path
from src.storage.filesystem import FilesystemStorage
from src.tracing import implements_module
from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH

implements_module("COM-1337", "COM-1338")


def _project(tmp_path: Path) -> str:
    shutil.copy(SAMPLE_METHODOLOGY_PATH, tmp_path / "methodology.yaml")
    (tmp_path / "project.yaml").write_text("name: t\nkey: t\n")
    return str(tmp_path)


def _add(p: str, *args: str):
    return CliRunner().invoke(cli, ["element", "add", "-p", p, *args])


def _last(res) -> str:
    return res.output.strip().splitlines()[-1]


def _element_files(tmp_path: Path) -> list[Path]:
    return sorted((tmp_path / "aspects").rglob("*.md"))


def test_element_add_check_criteria_stored(tmp_path):
    p = _project(tmp_path)
    parent = _add(p, "--type", "module", "--title", "Parent")
    assert parent.exit_code == 0, parent.output
    pid, ppath = _last(parent).split()
    res = _add(
        p,
        "--type",
        "module",
        "--title",
        "Order Export",
        "--parent",
        pid,
        "--check",
        "pytest a -q",
        "--check",
        "pytest b -q",
    )
    assert res.exit_code == 0, res.output
    eid, path = _last(res).split()
    assert Path(path) == Path(ppath).parent / pid / f"{eid}.md"
    assert Path(path).is_file()
    text = Path(path).read_text()
    assert "pytest a -q" in text and "pytest b -q" in text
    el = FilesystemStorage(tmp_path).read_element(eid)
    assert el.status.value == "draft"
    assert el.parent == pid
    acc = el.attributes["acceptance"]
    assert [(c["kind"], c["command"]) for c in acc] == [
        ("deterministic", "pytest a -q"),
        ("deterministic", "pytest b -q"),
    ]
    assert all("0" in c["expected"] for c in acc)


def test_element_add_check_criteria_single_storage_write(tmp_path, monkeypatch):
    p = _project(tmp_path)
    calls = []
    real = FilesystemStorage.write_element

    def spy(self, element, *a, **kw):
        calls.append(element)
        return real(self, element, *a, **kw)

    monkeypatch.setattr(FilesystemStorage, "write_element", spy)
    res = _add(
        p,
        "--type",
        "module",
        "--title",
        "T",
        "--check",
        "pytest a -q",
        "--check",
        "pytest b -q",
    )
    assert res.exit_code == 0, res.output
    assert len(calls) == 1
    acc = calls[0].attributes["acceptance"]
    assert [c["command"] for c in acc] == ["pytest a -q", "pytest b -q"]


def test_cli_element_add_duplicate_id_refused(tmp_path):
    p = _project(tmp_path)
    first = _add(p, "--type", "module", "--title", "First")
    eid, path = _last(first).split()
    before = Path(path).read_text()
    files = _element_files(tmp_path)
    again = _add(p, "--type", "module", "--title", "Second", "--id", eid)
    assert again.exit_code != 0
    assert "--id" in again.output
    assert _element_files(tmp_path) == files
    assert Path(path).read_text() == before
    assert FilesystemStorage(tmp_path).read_element(eid).title == "First"


def test_cli_element_add_json_field_error(tmp_path):
    p = _project(tmp_path)
    res = _add(p, "--type", "module", "--title", "T", "--json")
    assert res.exit_code == 0, res.output
    out = json.loads(_last(res))
    assert set(out) == {"id", "path"}
    assert Path(out["path"]).is_file()
    assert FilesystemStorage(tmp_path).read_element(out["id"]).title == "T"
    bad = _add(p, "--type", "module", "--json")
    assert bad.exit_code != 0
    assert json.loads(_last(bad))["field"] == "title"
    plain = _add(p, "--type", "module")
    assert plain.exit_code != 0
    assert "--title" in plain.output
    assert len(_element_files(tmp_path)) == 1


def test_cli_element_add_aspect_from_type(tmp_path):
    p = _project(tmp_path)
    res = _add(p, "--type", "module", "--title", "A")
    assert res.exit_code == 0, res.output
    eid, path = _last(res).split()
    assert FilesystemStorage(tmp_path).read_element(eid).aspect == "modules"
    assert Path(path).parent == tmp_path.resolve() / "aspects" / "modules"
    bad = _add(p, "--type", "nope", "--title", "A")
    assert bad.exit_code != 0
    assert "--type" in bad.output


def test_cli_element_add_parent_description(tmp_path):
    p = _project(tmp_path)
    parent = _add(p, "--type", "module", "--title", "Parent")
    pid, ppath = _last(parent).split()
    res = _add(
        p,
        "--type",
        "module",
        "--title",
        "Child",
        "--parent",
        pid,
        "--description",
        "child text",
    )
    assert res.exit_code == 0, res.output
    cid, cpath = _last(res).split()
    assert Path(cpath).parent == Path(ppath).parent / pid
    el = FilesystemStorage(tmp_path).read_element(cid)
    assert el.parent == pid
    assert "child text" in el.content
    assert "child text" in Path(cpath).read_text()
