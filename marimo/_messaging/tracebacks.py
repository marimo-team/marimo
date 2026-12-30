# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import sys
import traceback as tb
from html.parser import HTMLParser

import msgspec

from marimo._messaging.cell_output import CellChannel, CellOutput
from marimo._messaging.command_output import console_notification
from marimo._messaging.context import is_code_mode_request
from marimo._messaging.notification_utils import broadcast_notification
from marimo._messaging.types import Stderr
from marimo._runtime.context.types import safe_get_context
from marimo._runtime.context.utils import get_mode


def _highlight_traceback(traceback: str) -> str:
    """
    Highlight the traceback with color.
    """

    from pygments import highlight
    from pygments.formatters import HtmlFormatter
    from pygments.lexers import PythonTracebackLexer

    formatter = HtmlFormatter()

    body = highlight(traceback, PythonTracebackLexer(), formatter)
    return f'<span class="codehilite">{body}</span>'


class _HTMLTextExtractor(HTMLParser):
    """Extract plain text from HTML."""

    def __init__(self) -> None:
        super().__init__()
        self.text_parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.text_parts.append(data)

    def get_text(self) -> str:
        return "".join(self.text_parts)


def traceback_html_to_text(html_traceback: str) -> str:
    """Convert a traceback from `_highlight_traceback` back to plain text."""
    parser = _HTMLTextExtractor()
    parser.feed(html_traceback)
    parser.close()
    return parser.get_text()


def format_exception(exc: BaseException) -> str:
    """Format `exc` like `traceback.format_exception`.

    If that formatting raises, format `exc` alone, without its causes.
    """
    try:
        return "".join(tb.format_exception(exc))
    except Exception:
        # On Python 3.12+, formatting a chained `NameError` iterates the frame
        # locals to suggest a similar name. Libraries such as patsy evaluate
        # code against a mapping that cannot be iterated, so formatting raises.
        lines = tb.format_tb(exc.__traceback__)
        if lines:
            lines.insert(0, "Traceback (most recent call last):\n")
        exc_type = type(exc)
        name = exc_type.__qualname__
        if exc_type.__module__ not in ("builtins", "__main__"):
            name = f"{exc_type.__module__}.{name}"
        try:
            message = str(exc)
        except Exception:
            message = "<exception str() failed>"
        lines.append(f"{name}: {message}\n" if message else f"{name}\n")
        return "".join(lines)


def _show_tracebacks_enabled() -> bool:
    """Returns True if show_tracebacks is enabled in the current config."""
    from marimo._runtime.context.types import (
        ContextNotInitializedError,
        get_context,
    )

    try:
        ctx = get_context()
        return bool(ctx.marimo_config.runtime.show_tracebacks)
    except ContextNotInitializedError:
        return True  # no context → not in run mode, always show


def write_traceback(traceback: str, *, code: str | None = None) -> None:
    in_run_mode = get_mode() == "run"
    if in_run_mode:
        code = None
    code_mode = is_code_mode_request()
    ctx = safe_get_context()

    if isinstance(sys.stderr, Stderr) and not code_mode:
        # In run mode, only forward to the frontend if show_tracebacks is on.
        if in_run_mode and not _show_tracebacks_enabled():
            return
        sys.stderr._write_with_mimetype(
            _highlight_traceback(traceback),
            mimetype="application/vnd.marimo+traceback",
            code=code,
        )
    else:
        # When stderr is not redirected (e.g., run mode with redirect_console_to_browser=False),
        # send the traceback directly via the stream to ensure exceptions reach the frontend
        if ctx is not None and ctx.cell_id is not None:
            # In run mode, only forward to the frontend if show_tracebacks is on.
            if in_run_mode and not _show_tracebacks_enabled():
                sys.stderr.write(traceback)
                return
            broadcast_notification(
                console_notification(
                    cell_id=ctx.cell_id,
                    console=CellOutput(
                        channel=CellChannel.STDERR,
                        mimetype="application/vnd.marimo+traceback",
                        data=traceback
                        if code_mode
                        else _highlight_traceback(traceback),
                        code=code if code is not None else msgspec.UNSET,
                        traceback_format="text" if code_mode else "html",
                    ),
                ),
                ctx.stream,
            )
        else:
            # Fallback to regular stderr if no context is available
            sys.stderr.write(traceback)


def format_exception_message(exc: BaseException) -> str:
    """Return an exception's message, including Python's helpful hints.

    `str(exc)` yields only the bare message (`exc.args[0]`). Python's
    "Did you mean: ..." suggestions for `NameError`, `AttributeError`,
    `ImportError`, etc. are computed by the `traceback` module from the
    exception's frame, so they are dropped by `str()`. Format via
    `TracebackException` to keep them, while stripping the leading
    "ExceptionType: " prefix (marimo displays the exception type separately).

    Falls back to `str(exc)` when the formatted output isn't a single
    "ExceptionType: message" line (e.g. `SyntaxError`, whose formatting
    spans multiple lines, or an exception with no message).
    """
    base = str(exc)
    try:
        formatted = "".join(
            tb.TracebackException.from_exception(exc).format_exception_only()
        ).strip()
    except Exception:
        return base
    # `format_exception_only` emits a single "{ExceptionType}: {message}"
    # line, with any "Did you mean: ..." hint appended to the message.
    # Partition on the first ": " to drop the type prefix; an exception
    # type name never contains ": ", so a colon in the message is kept.
    type_str, sep, rest = formatted.partition(": ")
    if sep and "\n" not in type_str:
        return rest
    return base


def is_code_highlighting(value: str) -> bool:
    return 'class="codehilite"' in value
