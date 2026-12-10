from __future__ import annotations

import logging
import os
import shutil
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest

from marimo import _loggers
from marimo._loggers import (
    MarimoRotatingFileHandler,
    WindowsSafeRotatingFileHandler,
    get_log_directory,
    get_logger,
    make_log_directory,
    marimo_logger,
    set_level,
)
from marimo._utils.log_formatter import LogFormatter

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture(autouse=True)
def isolate_loggers(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    # The standard library retains named loggers even when marimo's cache is cleared.
    monkeypatch.setattr(
        logging.Logger, "manager", logging.Manager(logging.root)
    )
    monkeypatch.setattr(_loggers, "_LOGGERS", {})
    monkeypatch.setattr(_loggers, "_LOG_LEVEL", logging.WARNING)
    monkeypatch.setattr(_loggers, "has_added_handler", False)

    try:
        yield
    finally:
        for logger in _loggers._LOGGERS.values():
            for handler in logger.handlers:
                handler.close()


@pytest.fixture
def logger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> logging.Logger:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    return marimo_logger()


def test_error_format_without_log_prefix():
    record = logging.LogRecord(
        "marimo",
        logging.ERROR,
        __file__,
        1,
        "Invalid config: %s\nDetails",
        ("test",),
        None,
    )
    record.omit_log_prefix = True
    formatter = LogFormatter(
        color=False,
        without_log_prefix_fmt=LogFormatter.WITHOUT_LOG_PREFIX_FORMAT,
    )
    assert formatter.format(record) == (
        "Error: Invalid config: test\nDetails\n"
    )
    formatter._colors = {logging.ERROR: "\033[31m"}
    formatter._normal = "\033[0m"
    assert formatter.format(record) == (
        "\033[31mError: Invalid config: test\nDetails\033[0m\n"
    )
    assert "[E " in LogFormatter(color=False).format(record)
    record.omit_log_prefix = False
    assert "[E " in formatter.format(record)


def test_set_level():
    # Test with integer levels
    set_level(logging.DEBUG)
    logger = get_logger("test1")
    assert logger.level == logging.DEBUG
    assert logger.handlers[0].level == logging.DEBUG

    set_level(logging.INFO)
    assert logger.level == logging.INFO
    assert logger.handlers[0].level == logging.INFO

    # Test with string levels
    for level in ["WARNING", "WARN", "DEBUG", "INFO", "ERROR", "CRITICAL"]:
        set_level(level)
        assert logger.level == min(logging._nameToLevel[level], logging.INFO)
        assert logger.handlers[0].level == logging._nameToLevel[level]

    # Test invalid levels
    with pytest.raises(ValueError):
        set_level("INVALID")

    with pytest.raises(ValueError):
        set_level(999)


def test_get_logger():
    # Test basic logger creation
    logger1 = get_logger("test2")
    assert logger1.name == "test2"
    assert not logger1.propagate
    assert len(logger1.handlers) == 1

    # Test logger caching
    logger2 = get_logger("test2")
    assert logger1 is logger2  # Same logger instance

    # Test custom level
    logger3 = get_logger("test3", level=logging.DEBUG)
    assert logger3.level == logging.DEBUG

    # Test handlers
    handler = logger3.handlers[0]
    assert isinstance(handler, logging.StreamHandler)


def test_marimo_logger(logger: logging.Logger):
    assert logger.name == "marimo"
    first_handler = logger.handlers[0]
    assert isinstance(first_handler, logging.StreamHandler)
    second_handler = logger.handlers[1]
    assert isinstance(second_handler, logging.FileHandler)

    # Test file handler
    file_handler = next(
        h for h in logger.handlers if isinstance(h, logging.FileHandler)
    )
    assert isinstance(file_handler, TimedRotatingFileHandler)


def test_log_directory():
    # Test default directory
    default_dir = Path.home() / ".cache" / "marimo" / "logs"
    assert get_log_directory() == default_dir


def test_make_log_directory(tmp_path: Path):
    test_dir = tmp_path / "marimo_test_logs"

    with patch.dict(os.environ, {"XDG_CACHE_HOME": str(test_dir)}):
        make_log_directory()

    assert test_dir.exists()
    assert test_dir.is_dir()


def test_handler_levels(logger: logging.Logger):
    stream_handler = logger.handlers[0]
    file_handler = logger.handlers[1]
    assert isinstance(stream_handler, logging.StreamHandler)
    assert isinstance(file_handler, logging.FileHandler)

    # Test level changes affect stream handler but not file handler
    set_level(logging.WARNING)
    assert stream_handler.level == logging.WARNING
    assert file_handler.level == logging.INFO

    set_level(logging.DEBUG)
    assert stream_handler.level == logging.DEBUG
    assert file_handler.level == logging.DEBUG


def test_windows_safe_handler(tmp_path: Path):
    """Test that WindowsSafeRotatingFileHandler handles rotation gracefully."""
    log_file = tmp_path / "test.log"

    # Create handler
    handler = WindowsSafeRotatingFileHandler(
        log_file,
        when="S",  # Rotate every second for testing
        interval=1,
        backupCount=3,
        encoding="utf-8",
    )

    # Write some logs
    logger = logging.getLogger("test_windows")
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)

    logger.info("Test message 1")
    logger.info("Test message 2")

    # Test that doRollover doesn't crash even with PermissionError
    try:
        handler.doRollover()
        # Should succeed or gracefully handle errors
        assert True
    except PermissionError:
        # Should not raise PermissionError
        pytest.fail("WindowsSafeRotatingFileHandler raised PermissionError")
    finally:
        handler.close()
        logger.removeHandler(handler)


@pytest.fixture
def closed_file_handler(
    tmp_path: Path,
) -> Iterator[tuple[logging.Logger, Path]]:
    log_file = tmp_path / "logs" / "marimo.log"
    log_file.parent.mkdir()
    handler = MarimoRotatingFileHandler(log_file, when="D", encoding="utf-8")
    logger = logging.getLogger("test_file_handler")
    logger.addHandler(handler)
    # uvicorn's `dictConfig` closes every handler while marimo's stays attached
    handler.close()
    try:
        yield logger, log_file
    finally:
        handler.close()


def test_file_handler_recreates_a_removed_log_directory(
    closed_file_handler: tuple[logging.Logger, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    logger, log_file = closed_file_handler
    shutil.rmtree(log_file.parent)

    logger.warning("after server start")

    assert "Logging error" not in capsys.readouterr().err
    assert "after server start" in log_file.read_text(encoding="utf-8")


def test_file_handler_drops_records_it_cannot_write(
    closed_file_handler: tuple[logging.Logger, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    logger, log_file = closed_file_handler
    log_file.unlink()
    log_file.mkdir()

    logger.warning("unwritable log file")

    assert "Logging error" not in capsys.readouterr().err


def test_file_handler_uses_windows_safe_on_windows(tmp_path: Path):
    """Test that _file_handler uses WindowsSafeRotatingFileHandler on Windows."""
    from marimo._loggers import _file_handler

    # Test on Windows
    with patch("sys.platform", "win32"):
        with patch("marimo._loggers.get_log_directory", return_value=tmp_path):
            handler = _file_handler()
            assert isinstance(handler, WindowsSafeRotatingFileHandler)
            handler.close()

    # Test on non-Windows
    with patch("sys.platform", "linux"):
        with patch("marimo._loggers.get_log_directory", return_value=tmp_path):
            handler = _file_handler()
            assert isinstance(handler, MarimoRotatingFileHandler)
            # Should not be the Windows-safe subclass on non-Windows
            assert not isinstance(handler, WindowsSafeRotatingFileHandler)
            handler.close()
