# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import io
import logging
import sys
import time
from contextlib import contextmanager
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path
from typing import TYPE_CHECKING, TextIO

from marimo._utils.log_formatter import LogFormatter

if TYPE_CHECKING:
    from collections.abc import Generator, Iterator

# This file manages and creates loggers used throughout marimo.
#
# It contains a global log level, which can be updated and all handlers
# will be updated to use the new level.
#
# Our loggers contain two handlers:
# - A StreamHandler to stderr
# - A FileHandler to a rotating log file
#
# The stream handler is set to the global log level, but the file handler
# is set to either INFO or DEBUG, depending on the global log level.
#
# NB: As is best practice for Python libraries, we do not configure the
# root logger, and in particular we don't call basicConfig() (which would
# preclude client of our library from configuring the root logger to their
# own end).
# See https://docs.python.org/3/howto/logging.html#configuring-logging-for-a-library

# Global log level for loggers
_LOG_LEVEL: int = logging.WARNING

_LOG_FORMATTER = LogFormatter(
    without_log_prefix_fmt=LogFormatter.WITHOUT_LOG_PREFIX_FORMAT
)

# Cache of initialized loggers
_LOGGERS: dict[str, logging.Logger] = {}


class _MarimoStreamHandler(logging.StreamHandler[TextIO]):
    def handleError(self, record: logging.LogRecord) -> None:
        error = sys.exception()
        # A spawned Windows kernel can inherit an unusable stderr handle.
        if (
            isinstance(error, OSError)
            and getattr(error, "winerror", None) == 1
        ):
            return
        super().handleError(record)


class _MarimoFileHandler(TimedRotatingFileHandler):
    _retry_at: int = 0

    def _open(self) -> io.TextIOWrapper:
        try:
            return super()._open()
        except FileNotFoundError:
            # The cache may have been cleared since uvicorn closed the stream.
            Path(self.baseFilename).parent.mkdir(parents=True, exist_ok=True)
            return super()._open()

    def shouldRollover(self, record: logging.LogRecord) -> int:
        if self._retry_at:
            if time.time() < self._retry_at:
                return False
            self._retry_at = 0
        return super().shouldRollover(record)

    def doRollover(self) -> None:
        rollover_at = self.rolloverAt
        try:
            # Rotation lists old backups before reopening the file.
            Path(self.baseFilename).parent.mkdir(parents=True, exist_ok=True)
            super().doRollover()
        except PermissionError:
            # Python 3.15 can advance rolloverAt before the rename succeeds.
            # Retry the original interval so the backup keeps its date.
            self.rolloverAt = rollover_at
            self._retry_at = int(time.time()) + min(60, self.interval)

    def handleError(self, record: logging.LogRecord) -> None:
        if self.stream is None and isinstance(
            sys.exception(), PermissionError
        ):
            # Retry opening on the next record without flooding stderr.
            return
        super().handleError(record)


class WindowsSafeRotatingFileHandler(_MarimoFileHandler):
    """
    A Windows-compatible rotating file handler that closes the file
    before rotation to avoid PermissionError on Windows.

    On Windows, TimedRotatingFileHandler.doRollover() can fail with
    PermissionError when attempting to rename a file that's still open
    by another process or handler.
    """

    def doRollover(self) -> None:
        """
        Override doRollover to close the stream before rotation on Windows.
        """
        if self.stream:
            self.stream.close()
            self.stream = None  # type: ignore[assignment]
        try:
            super().doRollover()
        finally:
            # Reopen the stream
            if self.stream is None:
                self.stream = self._open()


def log_level_string_to_int(level: str) -> int:
    level = level.upper()
    if level == "DEBUG":
        return logging.DEBUG
    elif level == "INFO":
        return logging.INFO
    elif level == "WARN" or level == "WARNING":
        return logging.WARNING
    elif level == "ERROR":
        return logging.ERROR
    elif level == "CRITICAL":
        return logging.CRITICAL
    else:
        raise ValueError(f"Unrecognized log level {level}")


def set_level(level: str | int = logging.WARNING) -> None:
    """Globally set the log level for all loggers."""

    global _LOG_LEVEL
    if isinstance(level, str):
        _LOG_LEVEL = log_level_string_to_int(level)
    elif level not in [
        logging.DEBUG,
        logging.INFO,
        logging.WARNING,
        logging.ERROR,
        logging.CRITICAL,
    ]:
        raise ValueError(f"Unrecognized log level {level}")
    else:
        _LOG_LEVEL = level

    for logger in _LOGGERS.values():
        # We have to set update the logger's level in order
        # for its handlers level's to be respected.
        # but it needs to be set to the minimum LOG_LEVEL and INFO
        # so the file handler can still pick it up
        logger.setLevel(min(_LOG_LEVEL, logging.INFO))
        for handler in logger.handlers:
            if isinstance(handler, logging.FileHandler):
                # Don't increase the log level of a file handler
                handler.setLevel(min(_LOG_LEVEL, handler.level))
            elif isinstance(handler, logging.StreamHandler):
                handler.setLevel(_LOG_LEVEL)


def get_logger(name: str, level: int | None = None) -> logging.Logger:
    """
    Get a logger with a given name and level.
    If the logger is already created, we return the cached logger.
    Otherwise, we create a new logger and cache it.
    """

    # Cache loggers
    if name in _LOGGERS:
        return _LOGGERS[name]

    # Create logger
    logger = logging.getLogger(name)

    # Stream to stderr
    # We set the level on the StreamHandler, instead of the Logger,
    # because the FileHandler may have a different level
    stream_handler = _MarimoStreamHandler()
    stream_handler.setFormatter(_LOG_FORMATTER)
    if level is None:
        stream_handler.setLevel(_LOG_LEVEL)
        logger.setLevel(_LOG_LEVEL)
    else:
        stream_handler.setLevel(level)
        logger.setLevel(level)

    logger.addHandler(stream_handler)

    # Cache logger
    _LOGGERS[name] = logger

    # Don't propagate to parent loggers
    logger.propagate = False
    return logger


has_added_handler = False


def marimo_logger() -> logging.Logger:
    """Get a logger for marimo."""
    logger = get_logger("marimo")

    # Add file handler to log to file
    global has_added_handler
    if not has_added_handler:
        has_added_handler = True
        try:
            logger.addHandler(_file_handler())
        except Exception as e:
            logger.debug(f"Failed to add file handler: {e}")

    return logger


def get_log_directory() -> Path:
    from marimo._utils.xdg import marimo_log_dir

    return marimo_log_dir()


def make_log_directory() -> None:
    try:
        log_dir = get_log_directory()
        log_dir.mkdir(parents=True, exist_ok=True)
    except Exception as e:
        marimo_logger().debug(f"Failed to create log directory: {e}")


def _file_handler() -> logging.FileHandler:
    from marimo._utils.platform import is_windows

    make_log_directory()

    # Use Windows-safe handler on Windows to avoid PermissionError during rotation
    handler_class = (
        WindowsSafeRotatingFileHandler if is_windows() else _MarimoFileHandler
    )

    # We log to the same file daily, and keep the last 7 days of logs
    file_handler = handler_class(
        get_log_directory() / "marimo.log",
        when="D",
        interval=1,
        backupCount=7,
        encoding="utf-8",
    )
    file_log_formatter = LogFormatter(
        fmt="[%(asctime)s] %(levelname)-8s %(name)s:%(lineno)d - %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        color=False,
    )
    file_handler.setFormatter(file_log_formatter)

    # We set this to either INFO or DEBUG, depending on the global log level
    file_handler.setLevel(min(_LOG_LEVEL, logging.INFO))

    return file_handler


class ListHandler(logging.Handler):
    """Log handler that captures records in a list for processing."""

    def __init__(self, level: int = logging.NOTSET) -> None:
        super().__init__(level)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


@contextmanager
def capture_output(
    *, log_level: int = logging.DEBUG
) -> Iterator[tuple[io.StringIO, io.StringIO, list[logging.LogRecord]]]:
    """
    Capture stdout, stderr, and log records during execution.

    Yields: (stdout_buf, stderr_buf, log_records)
    - log_records are raw LogRecord objects with full metadata (name, level, pathname, lineno, created, etc.).
    - Log emission to existing handlers is silenced inside the context.
    """
    import contextlib

    logger = marimo_logger()
    out, err = io.StringIO(), io.StringIO()
    h: ListHandler = ListHandler(log_level)

    # Snapshot and suppress existing handlers
    old_handlers, old_propagate = logger.handlers[:], logger.propagate
    logger.addHandler(h)
    logger.handlers = [h]
    logger.propagate = False

    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            yield out, err, h.records
    finally:
        logger.removeHandler(h)
        logger.handlers = old_handlers
        logger.propagate = old_propagate


@contextmanager
def suppress_warnings_logs(name: str) -> Generator[None, None, None]:
    """Suppress logs for a given logger."""
    logger = get_logger(name)
    original_level = logger.level
    logger.setLevel(logging.ERROR)
    try:
        yield
    finally:
        logger.setLevel(original_level)
