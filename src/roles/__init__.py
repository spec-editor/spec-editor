"""Canonical role identity — the SOUL loader."""

from src.roles.soul_loader import (
    SOUL_FILENAME,
    SoulAmbiguousError,
    SoulFile,
    SoulNotFoundError,
    default_soul_roots,
    find_soul_file,
    load_soul,
    load_souls,
)
from src.tracing import implements_module

implements_module("COM-054")


__all__ = [
    "SOUL_FILENAME",
    "SoulAmbiguousError",
    "SoulFile",
    "SoulNotFoundError",
    "default_soul_roots",
    "find_soul_file",
    "load_soul",
    "load_souls",
]
