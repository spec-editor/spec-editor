"""Configuration and settings."""

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

import structlog

from src.config.settings import Settings
from src.tracing import implements
from src.utils.log_signature import stamp_signature


def setup_logging(settings: Settings) -> None:
    """Configure structlog and the tracing scenario filters according to settings."""

    log_level = getattr(logging, settings.log_level.upper(), logging.INFO)

    # Base level for standard logging
    logging.basicConfig(
        format="%(message)s",
        stream=sys.stderr,
        level=log_level,
    )

    # Shared processors
    shared_processors: list[structlog.types.Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        stamp_signature,  # COM-956
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.dev.set_exc_info,
    ]

    if settings.log_json or settings.log_file:
        processors = shared_processors + [
            structlog.processors.dict_tracebacks,
            structlog.processors.JSONRenderer(),
        ]
    else:
        processors = shared_processors + [
            structlog.dev.ConsoleRenderer(colors=True),
        ]

    structlog.configure(
        processors=processors,  # type: ignore[arg-type]
        wrapper_class=structlog.stdlib.BoundLogger,
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),
    )

    # If a file is specified — add a file handler to the root logger
    if settings.log_file:
        install_rotating_log_handler(
            Path(settings.log_file),
            max_file_mb=settings.log_retention_max_file_mb,
            backups=settings.log_retention_backups,
            level=log_level,
        )


@implements("COM-1006", "COM-1007")
def install_rotating_log_handler(
    log_path: Path,
    *,
    max_file_mb: int = 50,
    backups: int = 3,
    level: int = logging.INFO,
    logger: logging.Logger | None = None,
) -> logging.Handler:
    """Attach a size-rotating file handler for server and loop logs.



    Rotates at ``logging.retention.max_file_mb`` keeping ``backups`` files.
    Not for per-run LLM transcripts, which are append-only (REQ-007).
    """
    log_path.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        log_path,
        maxBytes=max_file_mb * 1024 * 1024,
        backupCount=backups,
        encoding="utf-8",
    )
    handler.setLevel(level)
    (logger or logging.getLogger()).addHandler(handler)
    return handler


def get_logger(name: str | None = None) -> structlog.stdlib.BoundLogger:
    """Get a structured logger with the given name."""
    return structlog.get_logger(name or __name__)
