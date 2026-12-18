# Copyright 2026 Marimo. All rights reserved.
"""Shared utilities for scratchpad execution."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import replace
from time import monotonic
from typing import TYPE_CHECKING, Any, TypedDict
from uuid import uuid4

from anyio.lowlevel import checkpoint

from marimo import _loggers
from marimo._ai._tools.types import CodeExecutionResult
from marimo._code_mode.screenshot_meta import (
    SCREENSHOT_AUTH_TOKEN_KEY,
    SCREENSHOT_FILE_KEY,
    SCREENSHOT_SERVER_URL_KEY,
)
from marimo._messaging.cell_output import CellChannel, CellOutput
from marimo._messaging.errors import (
    MarimoAncestorStoppedError,
    MarimoInterruptionError,
)
from marimo._messaging.notebook.outputs import CellOutputs, scratchpad_snapshot
from marimo._messaging.notification import (
    CellNotification,
    CompletedRunNotification,
    ExecutionNotification,
    InterruptedNotification,
)
from marimo._messaging.serde import deserialize_kernel_message
from marimo._runtime.commands import ExecuteScratchpadCommand, HTTPRequest
from marimo._runtime.scratch import SCRATCH_CELL_ID
from marimo._server.sse import format_sse_event
from marimo._session.extensions.types import EventAwareExtension
from marimo._session.model import ConnectionState
from marimo._session.requests import InstantiateNotebookRequest
from marimo._session.scratchpad import Caller

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, AsyncIterator, Iterator

    from starlette.requests import Request

    from marimo._messaging.errors import Error
    from marimo._messaging.notebook.document import (
        NotebookCell,
    )
    from marimo._messaging.notification import NotificationMessage
    from marimo._messaging.types import KernelMessage
    from marimo._session.session import Session
    from marimo._types.encodable import Encodable
    from marimo._types.ids import CellId_t

LOGGER = _loggers.marimo_logger()

EXECUTION_TIMEOUT = 30.0  # seconds — applies to wait()
_CONSOLE_FLUSH_WINDOW = 0.05
# Channel name constants for SSE events
_CHANNEL_MAP = {
    CellChannel.STDOUT: "stdout",
    CellChannel.STDERR: "stderr",
}


# -- SSE event payload types --------------------------------------------------


class OutputData(TypedDict):
    mimetype: str
    data: str


class ConsoleEvent(TypedDict):
    data: str


class Done(TypedDict):
    """Terminal SSE event for `/api/kernel/execute`.

    `success` drives the CLI exit code. `output` is the scratch
    cell's rendered value on success, or `{mimetype: "text/plain",
    data: ""}` on failure — the actual error detail (traceback, etc.)
    was already streamed via preceding `stderr` events.
    """

    success: bool
    output: OutputData


def _format_sse(event: str, data: Any) -> str:
    """Format a single SSE event (event + JSON data)."""
    return format_sse_event(json.dumps(data), event=event)


def _failure_event(message: str, *, partial_line: bool) -> str:
    """Put a server diagnostic on its own line without changing user output."""
    prefix = "\n" if partial_line else ""
    return _format_sse(
        "stderr", ConsoleEvent(data=prefix + message.rstrip("\n") + "\n")
    )


# -- Listeners ----------------------------------------------------------------


class ScratchCellListener(EventAwareExtension):
    """Capture one run. Pair streams console output instead of storing it in the result."""

    def __init__(self, *, run_id: str, streaming: bool = False) -> None:
        super().__init__()
        self._run_id = run_id
        self._queue: asyncio.Queue[str | None] | None = (
            asyncio.Queue() if streaming else None
        )
        self._console_deadline: float | None = None
        self._completed = asyncio.Event()
        self._scratch_execution_id: str | None = None
        self._interrupted = False
        self._has_interruption_error = False
        self._partial_stderr = False
        self._failure: str | None = None
        self._output: CellOutput | None = None
        self._stdout: list[str] = []
        self._stderr: list[str] = []
        self._errors: list[str] = []
        self._result: CodeExecutionResult | None = None

    @property
    def result(self) -> CodeExecutionResult:
        result = self._result
        if result is None:
            raise RuntimeError("Scratchpad execution is still in progress")
        return result

    def on_detach(self) -> None:
        if (
            self._session is not None
            and self.session.connection_state() == ConnectionState.CLOSED
        ):
            self.fail(
                "Session closed before execution finished. Check before retrying."
            )
        super().on_detach()

    def on_notification_sent(
        self, session: Session, notification: KernelMessage
    ) -> None:
        self.on_notification_decoded(
            session, notification, deserialize_kernel_message(notification)
        )

    def on_notification_decoded(
        self, session: Session, raw: KernelMessage, msg: NotificationMessage
    ) -> None:
        del session, raw

        if (
            not isinstance(
                msg,
                (
                    CellNotification,
                    ExecutionNotification,
                    InterruptedNotification,
                    CompletedRunNotification,
                ),
            )
            or msg.run_id != self._run_id
        ):
            return

        # The stream can still forward console output after the result freezes.
        if (
            isinstance(msg, CellNotification)
            and self._queue is not None
            and (
                self._console_deadline is None
                or monotonic() < self._console_deadline
            )
        ):
            for channel, text in _console_chunks(msg):
                if channel == "stderr" and text:
                    self._partial_stderr = not text.endswith("\n")
                self._queue.put_nowait(
                    _format_sse(channel, ConsoleEvent(data=text))
                )

        if self._completed.is_set():
            return

        if isinstance(msg, CompletedRunNotification):
            self._on_completed(msg)
        elif isinstance(msg, InterruptedNotification):
            self._interrupted = True
        elif isinstance(msg, ExecutionNotification):
            if (
                msg.phase == "planned"
                and msg.cell_id == SCRATCH_CELL_ID
                and msg.caused_by is None
            ):
                self._scratch_execution_id = msg.execution_id
                self._output = None
                self._stdout.clear()
        else:
            self._record_cell_notification(msg)

    def _record_cell_notification(self, msg: CellNotification) -> None:
        root_scratch = (
            msg.cell_id == SCRATCH_CELL_ID
            and msg.execution_id is not None
            and msg.execution_id == self._scratch_execution_id
        )
        if msg.output is not None:
            if root_scratch:
                self._output = msg.output
            if msg.output.channel == CellChannel.MARIMO_ERROR:
                self._record_errors(msg.cell_id, msg.output)

        if self._queue is not None or msg.console is None:
            return

        # A new attempt or console clear resets the scratch stdout. Keep
        # stderr in delivery order across all cells that took part in the run.
        if root_scratch and msg.console == []:
            self._stdout.clear()
        for channel, text in _console_chunks(msg):
            if channel == "stderr":
                self._stderr.append(text)
            elif root_scratch and channel == "stdout":
                self._stdout.append(text)

    def _record_errors(self, cell_id: CellId_t, output: CellOutput) -> None:
        errors = output.data
        if not isinstance(errors, list) or not errors:
            self._errors.append(f"Execution failed in cell '{cell_id}'")
            return

        for error in errors:
            if isinstance(error, MarimoInterruptionError):
                self._has_interruption_error = True
            if cell_id == SCRATCH_CELL_ID:
                self._errors.append(error.describe() or str(error))
            # mo.stop deliberately prevents dependent cells from running.
            elif not isinstance(error, MarimoAncestorStoppedError):
                self._errors.append(
                    f"cell '{cell_id}' raised {_child_error_detail(error)}"
                )

    def _on_completed(self, msg: CompletedRunNotification) -> None:
        interrupted = self._interrupted or msg.outcome == "interrupted"
        # Pair streams console events, so a structured cell error alone
        # cannot tell the client why the run stopped.
        if msg.outcome == "failed":
            self.fail(msg.error or "Execution failed")
        elif interrupted:
            self.fail(
                msg.error or "Execution was interrupted",
                already_reported=self._has_interruption_error
                and not msg.error,
            )
        elif not self._errors and self._scratch_execution_id is None:
            self.fail(
                "Scratchpad execution completed without reporting a scratch "
                "cell attempt. Check before retrying."
            )
        else:
            self._finish()

    def fail(self, message: str, *, already_reported: bool = False) -> None:
        """Finish with a terminal failure and keep earlier diagnostics."""
        if self._completed.is_set():
            return
        if not already_reported:
            self._errors.append(message)
        self._failure = message
        self._finish()

    def _finish(self) -> None:
        output = self._output
        data = output.data if output is not None else None
        if isinstance(data, dict):
            data = data.get("text/plain", data.get("text/html", str(data)))
        self._result = CodeExecutionResult(
            success=not self._errors,
            output=data if isinstance(data, str) else None,
            output_mimetype=output.mimetype if output is not None else None,
            stdout=self._stdout,
            stderr=self._stderr,
            errors=self._errors,
        )
        self._completed.set()
        if self._queue is not None:
            self._console_deadline = monotonic()
            if (
                self._scratch_execution_id is not None
                and self._session is not None
            ):
                self._console_deadline += _CONSOLE_FLUSH_WINDOW
            self._queue.put_nowait(None)

    async def stream(self) -> AsyncGenerator[str, None]:
        """Yield SSE events through completion and the trailing console flush."""
        queue = self._queue
        assert queue is not None
        while (event := await queue.get()) is not None:
            yield event

        # A slow reader may reach the sentinel after the flush window closed.
        assert self._console_deadline is not None
        remaining = self._console_deadline - monotonic()
        if remaining > 0 and self._session is not None:
            await asyncio.sleep(remaining)
        self._queue = None
        while not queue.empty():
            event = queue.get_nowait()
            if event is not None:
                yield event

        if self._failure:
            yield _failure_event(
                self._failure, partial_line=self._partial_stderr
            )

    async def wait(
        self, timeout: float = EXECUTION_TIMEOUT
    ) -> CodeExecutionResult | None:
        """Return the result, or `None` if the run exceeds the timeout."""
        try:
            async with asyncio.timeout(timeout):
                await self._completed.wait()
        except TimeoutError:
            pass
        return self._result


def _child_error_detail(error: Error) -> str:
    exc_type = getattr(error, "exception_type", None) or type(error).__name__
    detail = error.describe().strip()
    if not detail or detail == f"This cell raised an exception: {exc_type}":
        return exc_type
    if detail == exc_type or detail.startswith(f"{exc_type}:"):
        return detail
    return f"{exc_type}: {detail}"


# -- Helpers ------------------------------------------------------------------


def scratchpad_request_metadata(
    session: Session, *, server_url: str, auth_token: str
) -> dict[str, Encodable]:
    """Return server metadata for scratchpad screenshot callbacks.

    Args:
        session (Session): Session that owns the scratchpad.
        server_url (str): Trusted URL for screenshot callbacks.
        auth_token (str): Token for screenshot callbacks.
    """
    return {
        SCREENSHOT_SERVER_URL_KEY: server_url,
        SCREENSHOT_AUTH_TOKEN_KEY: auth_token,
        SCREENSHOT_FILE_KEY: session.app_file_manager.path
        or session.initialization_id,
    }


def snapshot_for_scratchpad(
    session: Session,
) -> tuple[tuple[NotebookCell, ...], CellOutputs]:
    """Snapshot the notebook document and per-cell outputs for code_mode.

    Returned by both `/api/execute` and the MCP `execute_code` tool
    and passed on `ExecuteScratchpadCommand` so `cm.get_context()`
    can expose cells and their last outputs.
    """
    return scratchpad_snapshot(session.document, session.session_view)


def _console_chunks(msg: CellNotification) -> Iterator[tuple[str, str]]:
    if msg.console is None:
        return
    outputs = msg.console if isinstance(msg.console, list) else [msg.console]
    for output in outputs:
        if output is not None and (
            channel := _CHANNEL_MAP.get(output.channel)
        ):
            yield channel, str(output.data)


_EMPTY_OUTPUT = OutputData(mimetype="text/plain", data="")


def build_done_event(listener: ScratchCellListener) -> str:
    """Build the terminal SSE event from the completed run."""
    result = listener.result
    output = _EMPTY_OUTPUT
    if result.success and result.output is not None:
        output = OutputData(
            mimetype=result.output_mimetype or "text/plain",
            data=result.output,
        )
    return _format_sse("done", Done(success=result.success, output=output))


async def run_scratchpad_code(
    session: Session,
    request: Request,
    *,
    code: str,
    server_url: str,
    auth_token: str,
    timeout: float = EXECUTION_TIMEOUT,
) -> CodeExecutionResult:
    """Drive the kernel scratchpad on behalf of code-mode"""
    async with execute_scratchpad(
        session,
        code=code,
        request=request,
        server_url=server_url,
        auth_token=auth_token,
        caller="sidebar",
    ) as listener:
        result = await listener.wait(timeout=timeout)
        if result is None:
            return CodeExecutionResult(
                success=False, errors=[timeout_message(timeout)]
            )
        return result


def _submit_scratchpad(
    session: Session,
    *,
    run_id: str,
    code: str,
    request: Request | None,
    server_url: str,
    auth_token: str,
) -> None:
    http_req = (
        HTTPRequest.from_request(request) if request is not None else None
    )
    scratchpad_req = None
    if http_req is not None:
        # Keep screenshot credentials out of notebook initialization.
        metadata = scratchpad_request_metadata(
            session, server_url=server_url, auth_token=auth_token
        )
        scratchpad_req = replace(http_req, meta={**http_req.meta, **metadata})
    notebook_cells, cell_outputs = snapshot_for_scratchpad(session)
    command = ExecuteScratchpadCommand(
        code=code,
        request=scratchpad_req,
        notebook_cells=notebook_cells,
        cell_outputs=cell_outputs,
        run_id=run_id,
    )
    session.instantiate(
        InstantiateNotebookRequest(object_ids=[], values=[], auto_run=False),
        http_request=http_req,
    )
    session.put_control_request(
        command, from_consumer_id=None, require_queue=True
    )


@asynccontextmanager
async def execute_scratchpad(
    session: Session,
    *,
    code: str,
    caller: Caller,
    request: Request | None = None,
    server_url: str = "",
    auth_token: str = "",
) -> AsyncIterator[ScratchCellListener]:
    """Serialize scratchpad submissions and cancel abandoned requests.

    Pair and the sidebar interrupt only after observing this run start.
    If the kernel hangs between dequeue and the running event, cancellation
    cannot stop it. If the server learns of completion too late, a
    process-wide interrupt can still reach the next run.
    MCP only withdraws queued work.

    Cancellation can release the lock before the kernel confirms completion.
    The next request snapshots the notebook at submission, so it can miss
    edits or output from a run that is still finishing.
    """
    async with session.scratchpad_lock:
        # The lock and a disconnect can become ready in the same turn.
        await checkpoint()
        run_id = str(uuid4())
        listener = ScratchCellListener(
            run_id=run_id, streaming=caller == "pair"
        )
        if session.connection_state() == ConnectionState.CLOSED:
            listener.fail("Session closed before the code could run.")
        elif not session.supports_scratchpad_results:
            listener.fail(
                "Code was not submitted. Upgrade marimo in the kernel environment "
                "to 0.25.2 or later and restart the kernel to use scratchpad execution."
            )
        else:
            runs = session.scratchpad_runs
            with session.scoped(listener):
                runs.track(run_id, caller)
                try:
                    _submit_scratchpad(
                        session,
                        run_id=run_id,
                        code=code,
                        request=request,
                        server_url=server_url,
                        auth_token=auth_token,
                    )
                except BaseException as exc:
                    runs.discard(run_id)
                    if not isinstance(exc, Exception):
                        raise
                    LOGGER.exception("Failed to submit scratchpad command")
                    listener.fail(
                        "Could not submit the code to the kernel. Check before retrying."
                    )
                else:
                    try:
                        yield listener
                    finally:
                        # Completion already removed this run from the tracker.
                        runs.cancel(run_id)
                    return

    # A slow client reading an error must not block the next request.
    yield listener


def timeout_message(timeout: float) -> str:
    return (
        f"Execution timed out after {timeout}s. "
        "The code may have run. Check before retrying."
    )
