"""COM-1007: server and loop logs rotate by size, capped at max_file_mb × keep."""

from __future__ import annotations

import logging
from pathlib import Path

from src.config import install_rotating_log_handler
from src.tracing import implements_module

implements_module("COM-1007")


def test_rotating_log_handler_caps_total_size(tmp_path: Path) -> None:
    """Writing past max_file_mb rotates; total size stays within max_file_mb × keep."""
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    logger = logging.getLogger("test.rotating_log.cap")
    logger.propagate = False
    logger.setLevel(logging.INFO)
    log_path = log_dir / "execution_loop.log"
    handler = install_rotating_log_handler(
        log_path, max_file_mb=1, backups=2, logger=logger
    )
    try:
        line = "repeating error " + "x" * 1000
        for _ in range(6 * 1024):  # ~6 MB, a flood of the same error
            logger.info(line)
    finally:
        logger.removeHandler(handler)
        handler.close()

    files = sorted(p.name for p in log_dir.iterdir())
    assert files == [
        "execution_loop.log",
        "execution_loop.log.1",
        "execution_loop.log.2",
    ]
    cap = 1024**2
    assert all((log_dir / name).stat().st_size <= cap for name in files)
    assert sum((log_dir / name).stat().st_size for name in files) <= cap * 3
