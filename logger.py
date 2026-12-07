"""Structured file logger.

Named ``logger.py`` (not ``logging.py``) so it never shadows the standard library.

Every record carries the run's ``execution_id``. The id lives in a ``ContextVar``
that a logging filter copies onto each record, so *any* logger in the process
(including third-party libraries routed through the root handlers) is stamped
without having to pass the id around.
"""
from __future__ import annotations

import logging
import os
import sys
from contextvars import ContextVar
from logging.handlers import RotatingFileHandler
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
LOG_FILE_NAME = "logs_dimensional_data_pipeline.txt"
LOG_FORMAT = "%(asctime)s | %(levelname)-8s | %(execution_id)s | %(name)s | %(message)s"
LOGGER_NAME = "dimensional_data_pipeline"

_execution_id: ContextVar[str] = ContextVar("execution_id", default="-")


class ExecutionIdFilter(logging.Filter):
    """Stamp the current execution_id onto every record."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.execution_id = _execution_id.get()
        return True


def set_execution_id(execution_id: str | None) -> None:
    """Bind an execution id to all subsequent log records (``None`` resets to '-')."""
    _execution_id.set(str(execution_id) if execution_id else "-")


def get_execution_id() -> str:
    return _execution_id.get()


def get_log_file_path(log_dir: str | os.PathLike | None = None) -> Path:
    directory = Path(log_dir or os.environ.get("PIPELINE_LOG_DIR") or PROJECT_ROOT / "logs")
    directory.mkdir(parents=True, exist_ok=True)
    return directory / LOG_FILE_NAME


def setup_logger(
    execution_id: str | None = None,
    level: int | str = logging.INFO,
    log_dir: str | os.PathLike | None = None,
    console: bool = True,
) -> logging.Logger:
    """Configure (idempotently) and return the pipeline logger.

    Calling it again replaces our handlers instead of stacking duplicates, so
    repeated runs in one process (tests, notebooks) never double-log.
    """
    if execution_id is not None:
        set_execution_id(execution_id)

    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(level)
    logger.propagate = False

    for handler in list(logger.handlers):
        if getattr(handler, "_pipeline_handler", False):
            logger.removeHandler(handler)
            handler.close()

    formatter = logging.Formatter(LOG_FORMAT)
    execution_filter = ExecutionIdFilter()

    file_handler = RotatingFileHandler(
        get_log_file_path(log_dir), maxBytes=5_000_000, backupCount=5, encoding="utf-8"
    )
    handlers: list[logging.Handler] = [file_handler]
    if console:
        handlers.append(logging.StreamHandler(sys.stdout))

    for handler in handlers:
        handler.setFormatter(formatter)
        handler.addFilter(execution_filter)
        handler._pipeline_handler = True  # type: ignore[attr-defined]
        logger.addHandler(handler)
    return logger


def get_logger(name: str | None = None) -> logging.Logger:
    """Return the pipeline logger or a child of it (inherits handlers)."""
    return logging.getLogger(f"{LOGGER_NAME}.{name}" if name else LOGGER_NAME)
