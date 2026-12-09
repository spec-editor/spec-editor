""""""

import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

from src.tracing import implements_module, verifies

implements_module(
    "REQ-280", note="the declared Python range is bounded and consistent."
)


PYPROJECT = Path(__file__).resolve().parent.parent / "pyproject.toml"

# Python 3.15 installation is exercised by REQ-280#AC-4.
NEWEST_ADMITTED = (3, 15)


def _project():
    return tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]


def test_requires_python_is_bounded_above():
    spec = _project()["requires-python"].replace(" ", "")
    m = re.fullmatch(r">=(\d+)\.(\d+),<(\d+)\.(\d+)", spec)
    assert m, f"requires-python must be '>=X.Y,<A.B', got {spec!r}"
    lo = (int(m[1]), int(m[2]))
    upper = (int(m[3]), int(m[4]))
    assert upper == (NEWEST_ADMITTED[0], NEWEST_ADMITTED[1] + 1)
    assert lo <= NEWEST_ADMITTED


def test_classifiers_match_requires_python():
    proj = _project()
    m = re.fullmatch(
        r">=(\d+)\.(\d+),<(\d+)\.(\d+)", proj["requires-python"].replace(" ", "")
    )
    lo_minor, hi_minor = int(m[2]), int(m[4]) - 1
    versions = sorted(
        int(c.rsplit(".", 1)[1])
        for c in proj["classifiers"]
        if re.fullmatch(r"Programming Language :: Python :: 3\.\d+", c)
    )
    assert versions == list(range(lo_minor, hi_minor + 1))


@pytest.mark.parametrize("layout", ["homebrew-arm64", "homebrew-intel", "system"])
@verifies(
    "REQ-280",
    "REQ-500",
    "REQ-501",
    note="#AC-4: exercise CMake with the configured build environment.; CMake configures a C project: name a missing tool.; an installed compiler may be unable to link (no libc",
)
def test_ladybug_build_finds_openssl3(tmp_path, monkeypatch, layout):
    """"""
    cmake = shutil.which("cmake")
    if cmake is None:
        pytest.skip("CMake is required to check native dependency discovery")
    compilers = [os.environ.get("CC") or "cc", "gcc", "clang"]
    if not any(shutil.which(name) for name in compilers):
        pytest.skip("a C compiler (cc, gcc or clang) is required to configure CMake")
    make = shutil.which("make") or shutil.which("gmake")
    if not (make or shutil.which("ninja")):
        pytest.skip("a CMake build tool (make or ninja) is required")
    # The default generator on a Unix host needs make, so ask for Ninja without it.
    generator = [] if make else ["-G", "Ninja"]
    config = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    build_env = config["tool"]["uv"]["extra-build-variables"]["ladybug"]
    for key in ("OPENSSL_ROOT_DIR", "CMAKE_PREFIX_PATH", "PKG_CONFIG_PATH"):
        monkeypatch.delenv(key, raising=False)
    for key, value in build_env.items():
        monkeypatch.setenv(key, value)

    # Root all dependency searches in a synthetic host so installed libraries
    # cannot mask missing system paths or the selection of Homebrew OpenSSL 4.
    host = tmp_path / "host"
    prefix = (
        host
        / {
            "homebrew-arm64": "opt/homebrew/opt/openssl@3",
            "homebrew-intel": "usr/local/opt/openssl@3",
            "system": "usr",
        }[layout]
    )
    installs = [(prefix, "3.0.0")]
    if layout != "system":
        installs.append((host / "opt/homebrew", "4.0.0"))
    for base, version in installs:
        headers = base / "include/openssl"
        headers.mkdir(parents=True)
        (headers / "ssl.h").touch()
        (headers / "opensslv.h").write_text(
            f'#define OPENSSL_VERSION_STR "{version}"\n', encoding="utf-8"
        )
        libs = base / "lib"
        libs.mkdir()
        for name in ("ssl", "crypto"):
            (libs / f"lib{name}.a").touch()

    (tmp_path / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.20)\n"
        "project(openssl_discovery C)\n"
        # No host pkg-config. Disabling the PkgConfig package instead breaks
        # FindOpenSSL of CMake 3.28, which calls pkg_check_modules regardless.
        f'set(PKG_CONFIG_EXECUTABLE "{tmp_path.as_posix()}/no-pkg-config")\n'
        "find_package(OpenSSL 3 REQUIRED)\n"
        'if(NOT OPENSSL_VERSION MATCHES "^3[.]")\n'
        '  message(FATAL_ERROR "Expected OpenSSL 3, found ${OPENSSL_VERSION}")\n'
        "endif()\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            cmake,
            *generator,
            "-S",
            str(tmp_path),
            "-B",
            str(tmp_path / "build"),
            f"-DCMAKE_FIND_ROOT_PATH={host}",
            "-DCMAKE_FIND_ROOT_PATH_MODE_INCLUDE=ONLY",
            "-DCMAKE_FIND_ROOT_PATH_MODE_LIBRARY=ONLY",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    # development files); project() then fails before any discovery is exercised.
    if "is not able to compile a simple test program" in result.stderr:
        pytest.skip(
            "a working C compiler is required to configure CMake: it cannot build "
            "a test program (are the libc development files, e.g. libc6-dev, missing?)"
        )
    assert result.returncode == 0, result.stdout + result.stderr
    assert str(prefix / "lib/libcrypto.a") in result.stdout
