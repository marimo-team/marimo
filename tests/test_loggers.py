from __future__ import annotations

import io
import logging
import os
import time
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest

from marimo import _loggers
from marimo._loggers import (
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


@pytest.mark.parametrize("operation", ["write", "flush"])
def test_broken_windows_stderr(
    logger: logging.Logger, capsys: pytest.CaptureFixture[str], operation: str
):
    console, file_handler = logger.handlers[:2]
    assert isinstance(file_handler, logging.FileHandler)
    error = OSError(1, "Incorrect function")
    error.winerror = 1
    stream = io.StringIO()
    with patch.object(console, "stream", stream):
        with patch.object(stream, operation, side_effect=error):
            logger.warning("broken stderr")
        logger.warning("working stderr")

    assert not capsys.readouterr().err
    assert stream.getvalue().count("working stderr") == 1
    log_file = Path(file_handler.baseFilename)
    assert "broken stderr" in log_file.read_text(encoding="utf-8")


def test_unexpected_stream_error(
    logger: logging.Logger, capsys: pytest.CaptureFixture[str]
):
    with patch.object(logger.handlers[0], "stream") as stream:
        stream.write.side_effect = PermissionError(1, "not permitted")
        logger.warning("test")

    assert "PermissionError" in capsys.readouterr().err


@pytest.mark.parametrize("rollover", [False, True])
def test_recreate_deleted_log_directory(
    logger: logging.Logger, capsys: pytest.CaptureFixture[str], rollover: bool
):
    handler = logger.handlers[1]
    assert isinstance(handler, TimedRotatingFileHandler)
    # uvicorn's logging configuration closes the still-attached handler.
    handler.close()
    log_file = Path(handler.baseFilename)
    log_file.unlink()
    log_file.parent.rmdir()
    if rollover:
        handler.rolloverAt = int(time.time()) - 1

    handler.handle(logging.makeLogRecord({"msg": "after deletion"}))

    assert not capsys.readouterr().err
    assert "after deletion" in log_file.read_text(encoding="utf-8")


def test_retry_rollover_after_permission_error(
    logger: logging.Logger, capsys: pytest.CaptureFixture[str]
):
    handler = logger.handlers[1]
    assert isinstance(handler, TimedRotatingFileHandler)
    # A stale log belongs to an earlier interval than the retry.
    handler.rolloverAt = int(time.time()) - 2 * handler.interval
    with patch.object(
        handler, "rotate", side_effect=PermissionError
    ) as rotate:
        handler.handle(logging.makeLogRecord({"msg": "rotation denied"}))
        handler.handle(logging.makeLogRecord({"msg": "still appending"}))

    rotate.assert_called_once()
    original_backup = Path(rotate.call_args.args[1])
    log_file = Path(handler.baseFilename)
    contents = log_file.read_text(encoding="utf-8")
    assert "rotation denied" in contents
    assert "still appending" in contents

    with (
        patch("logging.handlers.time", wraps=time) as clock,
        patch("marimo._loggers.time", clock),
    ):
        clock.time.return_value = int(time.time()) + 60
        handler.handle(logging.makeLogRecord({"msg": "rotation recovered"}))

    assert not capsys.readouterr().err
    (backup,) = log_file.parent.glob("marimo.log.*")
    assert backup == original_backup
    assert backup.read_text(encoding="utf-8") == contents
    assert "rotation recovered" in log_file.read_text(encoding="utf-8")


def test_retry_after_reopen_denied(
    logger: logging.Logger, capsys: pytest.CaptureFixture[str]
):
    handler = logger.handlers[1]
    assert isinstance(handler, logging.FileHandler)
    handler.close()
    with patch.object(handler, "_open", side_effect=PermissionError):
        handler.handle(logging.makeLogRecord({"msg": "unwritable"}))

    assert not capsys.readouterr().err
    handler.handle(logging.makeLogRecord({"msg": "writable again"}))
    assert "writable again" in Path(handler.baseFilename).read_text(
        encoding="utf-8"
    )


def test_unexpected_file_handler_error(
    logger: logging.Logger, capsys: pytest.CaptureFixture[str]
):
    handler = logger.handlers[1]
    with patch.object(handler, "format", side_effect=ValueError("bad format")):
        handler.handle(logging.makeLogRecord({"msg": "test"}))

    assert "ValueError: bad format" in capsys.readouterr().err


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
            assert isinstance(handler, TimedRotatingFileHandler)
            # Should not be the Windows-safe subclass on non-Windows
            assert not isinstance(handler, WindowsSafeRotatingFileHandler)
            handler.close()
