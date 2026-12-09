"""Tests of the code-folder and secret-file guard."""

from pathlib import Path

import pytest

from src.code_index.folder_guard import (
    CodeReadRefusedError,
    guard_code_folder_read,
    may_read,
)
from src.tracing import implements_module

implements_module("COM-2826")


# Assembled so that the public-tree audit does not take this file for a key.
BEGIN = "-" * 5 + "BEGIN "
PEM = BEGIN + "OPENSSH PRIVATE KEY-----\nabc\n"
BOM = chr(0xFEFF)


@pytest.fixture
def code_dir(tmp_path: Path) -> Path:
    root = tmp_path / "code"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "app.py").write_text("x = 1\n")
    (tmp_path / "outside.py").write_text("y = 2\n")
    return root


def _refused(code_dir: Path, path: str | Path) -> None:
    assert not may_read(code_dir, path)
    with pytest.raises(CodeReadRefusedError):
        guard_code_folder_read(code_dir, path)


def test_file_inside_folder_is_allowed(code_dir: Path):
    expected = (code_dir / "pkg" / "app.py").resolve()
    assert guard_code_folder_read(code_dir, "pkg/app.py") == expected
    assert guard_code_folder_read(code_dir, expected) == expected
    assert may_read(code_dir, "pkg/app.py")


def test_missing_file_inside_folder_is_left_to_the_reader(code_dir: Path):
    assert not guard_code_folder_read(code_dir, "pkg/none.py").exists()


@pytest.mark.parametrize("path", ["../outside.py", "pkg/../../outside.py", "a\0b"])
def test_path_outside_folder_is_refused(code_dir: Path, path: str):
    _refused(code_dir, path)


def test_absolute_path_outside_folder_is_refused(code_dir: Path):
    _refused(code_dir, code_dir.parent / "outside.py")


@pytest.mark.parametrize(
    "name",
    [
        ".env",
        ".ENV",
        ".env.local",
        "prod.env",
        ".envrc",
        "id_rsa",
        "id_ed25519",
        "server.key",
        "server.PEM",
        "store.p12",
        "store.pfx",
        "app.keystore",
        "ca.crt",
        "ca.cer",
    ],
)
def test_secret_name_is_refused(code_dir: Path, name: str):
    (code_dir / "pkg" / name).write_text("SECRET\n")
    _refused(code_dir, f"pkg/{name}")


@pytest.mark.parametrize(
    "content",
    [PEM, BOM + BEGIN + "CERTIFICATE-----\nabc\n"],
)
def test_pem_content_is_refused_under_any_name(code_dir: Path, content: str):
    (code_dir / "deploy").write_text(content, encoding="utf-8")
    _refused(code_dir, "deploy")


def test_source_that_mentions_a_pem_header_is_allowed(code_dir: Path):
    (code_dir / "pem.py").write_text(f'HEADER = "{BEGIN}PRIVATE KEY-----"\n')
    assert may_read(code_dir, "pem.py")


@pytest.mark.parametrize(
    ("link", "target"),
    [
        ("outside_link.py", "../outside.py"),
        ("env_link.py", ".env"),
        ("key_link.txt", "server.key"),
        # a secret name stays refused even over a harmless target
        ("linked.pem", "pkg/app.py"),
    ],
)
def test_link_to_refused_target_is_refused(code_dir: Path, link: str, target: str):
    (code_dir / ".env").write_text("A=1\n")
    (code_dir / "server.key").write_text("k\n")
    (code_dir / link).symlink_to(code_dir / target)
    _refused(code_dir, link)


def test_link_to_outside_folder_and_loop_are_refused(code_dir: Path):
    (code_dir / "up").symlink_to(code_dir.parent, target_is_directory=True)
    _refused(code_dir, "up/outside.py")
    (code_dir / "loop").symlink_to(code_dir / "loop")
    _refused(code_dir, "loop")


def test_link_to_ordinary_file_is_allowed(code_dir: Path):
    (code_dir / "alias.py").symlink_to(code_dir / "pkg" / "app.py")
    assert may_read(code_dir, "alias.py")
