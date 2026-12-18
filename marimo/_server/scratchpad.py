# Copyright 2026 Marimo. All rights reserved.
"""Shared utilities for scratchpad execution."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import TYPE_CHECKING, Any, TypedDict
from uuid import uuid4

from anyio.lowlevel import checkpoint

from marimo._ai._tools.types import CodeExecutionResult
from marimo._code_mode.screenshot_meta import (
    SCREENSHOT_AUTH_TOKEN_KEY,
    SCREENSHOT_FILE_KEY,
    SCREENSHOT_SERVER_URL_KEY,
)
from marimo._messaging.cell_output import CellChannel
from marimo._messaging.errors import MarimoAncestorStoppedError
from marimo._messaging.notebook.outputs import CellOutputs, scratchpad_snapshot
from marimo._messaging.notification import (
    CellNotification,
    CompletedRunNotification,
)
from marimo._messaging.serde import deserialize_kernel_message
from marimo._runtime.commands import ExecuteScratchpadCommand, HTTPRequest
from marimo._runtime.scratch import SCRATCH_CELL_ID
from marimo._server.sse import format_sse_event
from marimo._session.extensions.types import EventAwareExtension
from marimo._session.model import ConnectionState
from marimo._session.requests import InstantiateNotebookRequest

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, AsyncIterator

    from starlette.requests import Request

    from marimo._messaging.notebook.document import (
        NotebookCell,
    )
    from marimo._messaging.notification import NotificationMessage
    from marimo._messaging.types import KernelMessage
    from marimo._session.session import Session
    from marimo._types.encodable import Encodable


EXECUTION_TIMEOUT = (
    30.0  # seconds — used only by wait(); stream() has no timeout
)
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
    """Listens for scratch cell notifications via an asyncio.Queue.

    Supports both SSE streaming (via `stream()`) and simple blocking
    wait (via `wait()`) so the same listener works for the HTTP
    `/execute` endpoint and the MCP `execute_code` tool.

    In addition to the scratch cell's own output, the listener captures
    console output (stdout/stderr) from *other* cells that execute while
    the scratchpad is active — e.g. cells created and run by
    `_code_mode`.  The done sentinel fires on the
    `CompletedRunNotification` whose `run_id` matches this
    listener's `run_id` — other completion events (e.g. from the
    `session.instantiate` that happens before the scratchpad runs, or
    from concurrent browser activity) are ignored, so we can't
    misidentify someone else's completion as ours.
    """

    def __init__(self, *, run_id: str) -> None:
        super().__init__()
        self._queue: asyncio.Queue[CellNotification | None] = asyncio.Queue()
        self._run_id = run_id
        self._scratch_started = False
        self._completed = False
        self.failure: str | None = None
        self.timed_out = False
        self.child_error_summaries: list[str] = []
        self.stdout: list[str] = []
        self.stderr: list[str] = []

    def fail(self, message: str) -> None:
        if not self._completed:
            self._completed = True
            self.failure = message
            self._queue.put_nowait(None)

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

        # Completion sentinel: the `CompletedRunNotification` tagged
        # with OUR run_id means the scratchpad's full cascade (including
        # any `state_updates` flushed after the scratch cell goes
        # idle) has settled. `CompletedRun`s with other ids belong to
        # unrelated commands — skip them.
        if isinstance(msg, CompletedRunNotification):
            if msg.run_id == self._run_id:
                self._completed = True
                self._queue.put_nowait(None)
            return

        if not isinstance(msg, CellNotification) or msg.run_id not in (
            None,
            self._run_id,
        ):
            return

        if msg.cell_id == SCRATCH_CELL_ID:
            self._scratch_started = True
            self._queue.put_nowait(msg)
        else:
            # Ignore notifications from an execution that was already active
            # when this listener was attached. Child cells run by _code_mode
            # cannot execute before the scratch cell itself starts.
            if not self._scratch_started:
                return
            if msg.console is not None:
                # Stream console output from cells run by _code_mode
                # during this scratchpad execution.
                self._queue.put_nowait(msg)

        # Keep the existing SSE grace period for trailing console output, but
        # freeze structured diagnostics at this request's completion boundary.
        if self._completed:
            return

        if msg.cell_id != SCRATCH_CELL_ID:
            if (
                msg.output is not None
                and msg.output.channel == CellChannel.MARIMO_ERROR
                and isinstance(msg.output.data, list)
                and msg.output.data
            ):
                for err in msg.output.data:
                    # `mo.stop` is intentional control flow. The runtime marks
                    # cells downstream of the stopped cell with this structured
                    # error so the frontend can explain why they did not run,
                    # but it must not turn a successful scratchpad edit into a
                    # failed code-mode request.
                    if isinstance(err, MarimoAncestorStoppedError):
                        continue
                    exc_type = (
                        getattr(err, "exception_type", None)
                        or type(err).__name__
                    )
                    raw_detail = getattr(err, "msg", "")
                    detail = str(raw_detail or "").strip()
                    empty_detail = f"This cell raised an exception: {exc_type}"
                    if detail == empty_detail:
                        detail = ""
                    if detail == exc_type or detail.startswith(f"{exc_type}:"):
                        diagnostic = detail
                    elif detail:
                        diagnostic = f"{exc_type}: {detail}"
                    else:
                        diagnostic = exc_type
                    self.child_error_summaries.append(
                        f"cell '{msg.cell_id}' raised {diagnostic}"
                    )

        if msg.console is not None:
            console_outputs = (
                msg.console if isinstance(msg.console, list) else [msg.console]
            )
            if msg.cell_id == SCRATCH_CELL_ID and msg.run_id == self._run_id:
                if msg.console == []:
                    self.stdout.clear()
                self.stdout.extend(
                    str(output.data)
                    for output in console_outputs
                    if output is not None
                    and output.channel == CellChannel.STDOUT
                )
            # `wait()` consumes queued notifications without formatting them,
            # so retain stderr in notification order for the structured tool
            # result.
            self.stderr.extend(
                str(output.data)
                for output in console_outputs
                if output is not None and output.channel == CellChannel.STDERR
            )

    async def stream(self) -> AsyncGenerator[str, None]:
        """Stream console output until completion or client disconnect."""
        while True:
            msg = await self._queue.get()

            if msg is None:
                # Done sentinel — but stdout/stderr are flushed every
                # 10ms by the buffered writer thread. Wait 50ms so
                # trailing console output arrives before we finish.
                if self.failure:
                    last = next(
                        (text for text in reversed(self.stderr) if text), ""
                    )
                    yield _failure_event(
                        self.failure,
                        partial_line=bool(last and not last.endswith("\n")),
                    )
                    return
                await asyncio.sleep(0.05)
                # New writes during a slow drain must not extend the flush.
                for _ in range(self._queue.qsize()):
                    trailing = self._queue.get_nowait()
                    if trailing is not None:
                        for event_str in _format_console(trailing):
                            yield event_str
                return

            for event_str in _format_console(msg):
                yield event_str

    async def wait(self, timeout: float = EXECUTION_TIMEOUT) -> None:
        """Block until execution completes, discarding streamed events.

        Sets `self.timed_out` if the deadline is exceeded.
        """
        import time

        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.timed_out = True
                return
            try:
                msg = await asyncio.wait_for(
                    self._queue.get(), timeout=remaining
                )
            except TimeoutError:
                self.timed_out = True
                return
            if msg is None:
                if self.failure is None:
                    await asyncio.sleep(0.05)
                return


# -- Helpers ------------------------------------------------------------------


def build_scratchpad_request(
    session: Session,
    request: Request,
    *,
    server_url: str,
    auth_token: str,
) -> HTTPRequest:
    """Build kernel request metadata for scratchpad execution.

    Args:
        session (Session): Notebook that owns the scratchpad.
        request (Request): HTTP request to serialize.
        server_url (str): Trusted URL for screenshot callbacks.
        auth_token (str): Token for screenshot callbacks.
    """
    http_req = HTTPRequest.from_request(request)
    http_req.meta.update(
        scratchpad_request_metadata(
            session, server_url=server_url, auth_token=auth_token
        )
    )
    return http_req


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


def _format_console(msg: CellNotification) -> list[str]:
    """Extract SSE-formatted stdout/stderr events from a CellNotification."""
    if msg.console is None:
        return []
    console_list = (
        msg.console if isinstance(msg.console, list) else [msg.console]
    )
    return [
        _format_sse(channel, ConsoleEvent(data=str(out.data)))
        for out in console_list
        if out is not None
        for channel in (_CHANNEL_MAP.get(out.channel),)
        if channel is not None
    ]


_EMPTY_OUTPUT = OutputData(mimetype="text/plain", data="")


def build_done_event(
    session: Session,
    listener: ScratchCellListener | None = None,
) -> str:
    """Build the terminal `done` SSE event.

    `success` is false when the scratch cell itself errored OR any
    downstream cell captured by the listener errored. The actual error
    detail was already streamed via `stderr` events earlier in the
    response — `done` carries only the success bit plus the scratch
    cell's rendered output on success (empty on failure).
    """
    if listener and listener.failure:
        return _format_sse("done", Done(success=False, output=_EMPTY_OUTPUT))
    output = session.session_view.current_execution_output(SCRATCH_CELL_ID)

    scratch_errored = (
        output is not None and output.channel == CellChannel.MARIMO_ERROR
    )
    has_child_errors = bool(listener and listener.child_error_summaries)
    success = not (scratch_errored or has_child_errors)

    if success and output is not None and output.channel == CellChannel.OUTPUT:
        data = output.data
        if isinstance(data, dict):
            data = data.get("text/plain", data.get("text/html", str(data)))
        output_data = OutputData(mimetype=str(output.mimetype), data=str(data))
    else:
        output_data = _EMPTY_OUTPUT

    return _format_sse("done", Done(success=success, output=output_data))


def extract_result(
    session: Session,
    listener: ScratchCellListener | None = None,
) -> CodeExecutionResult:
    """Read the scratch cell's final state from the session view."""
    if listener and listener.failure:
        return CodeExecutionResult(
            success=False,
            stdout=listener.stdout,
            stderr=listener.stderr,
            errors=[*listener.child_error_summaries, listener.failure],
        )
    cell_notif = session.session_view.cell_notifications.get(SCRATCH_CELL_ID)
    if cell_notif is None:
        return CodeExecutionResult(success=True)

    output = session.session_view.current_execution_output(SCRATCH_CELL_ID)
    output_data = None
    if output is not None:
        data = output.data
        if isinstance(data, str):
            output_data = data
        elif isinstance(data, dict):
            output_data = data.get(
                "text/plain", data.get("text/html", str(data))
            )

    stdout: list[str] = []
    stderr: list[str] = []
    for out in (
        cell_notif.console if isinstance(cell_notif.console, list) else []
    ):
        if out is None:
            continue
        if out.channel == CellChannel.STDOUT:
            stdout.append(str(out.data))
        elif out.channel == CellChannel.STDERR and listener is None:
            stderr.append(str(out.data))

    errors: list[str] = []
    if output is not None and isinstance(output.data, list):
        for err in output.data:
            errors.append(str(getattr(err, "msg", None) or err))

    # Include child cell error summaries.
    if listener:
        stderr.extend(listener.stderr)
        errors.extend(listener.child_error_summaries)

    return CodeExecutionResult(
        success=len(errors) == 0,
        output=output_data,
        output_mimetype=output.mimetype if output is not None else None,
        stdout=stdout,
        stderr=stderr,
        errors=errors,
    )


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
    http_req = build_scratchpad_request(
        session, request, server_url=server_url, auth_token=auth_token
    )

    session.instantiate(
        InstantiateNotebookRequest(object_ids=[], values=[], auto_run=False),
        http_request=http_req,
    )

    run_id = str(uuid4())
    listener = ScratchCellListener(run_id=run_id)

    # Ensure we take a lock on the scratchpad before scoping the listener.
    # See #10035.
    async with session.scratchpad_lock:
        with session.scoped(listener):
            notebook_cells, cell_outputs = snapshot_for_scratchpad(session)
            session.put_control_request(
                ExecuteScratchpadCommand(
                    code=code,
                    request=http_req,
                    notebook_cells=notebook_cells,
                    cell_outputs=cell_outputs,
                    run_id=run_id,
                ),
                from_consumer_id=None,
            )
            settled = False
            try:
                await listener.wait(timeout=timeout)
                settled = not listener.timed_out
            finally:
                if not settled:
                    session.try_interrupt()
            if listener.timed_out:
                return CodeExecutionResult(
                    success=False,
                    errors=[f"Execution timed out after {timeout}s"],
                )

        return extract_result(session, listener)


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
    session.put_control_request(command, from_consumer_id=None)


@asynccontextmanager
async def execute_scratchpad(
    session: Session,
    *,
    code: str,
    request: Request | None = None,
    server_url: str = "",
    auth_token: str = "",
) -> AsyncIterator[ScratchCellListener]:
    """Serialize scratchpad submissions and cancel abandoned requests.

    Pair interrupts only after observing this run start.
    If the kernel hangs between dequeue and the running event, cancellation
    cannot stop it. If the server learns of completion too late, a
    process-wide interrupt can still reach the next run.
    """
    async with session.scratchpad_lock:
        # The lock and a disconnect can become ready in the same turn.
        await checkpoint()
        run_id = str(uuid4())
        listener = ScratchCellListener(run_id=run_id)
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
                runs.track(run_id)
                try:
                    _submit_scratchpad(
                        session,
                        run_id=run_id,
                        code=code,
                        request=request,
                        server_url=server_url,
                        auth_token=auth_token,
                    )
                except BaseException:
                    runs.discard(run_id)
                    raise
                else:
                    try:
                        yield listener
                    finally:
                        # Completion already removed this run from the tracker.
                        runs.cancel(run_id)
                    return

    # A slow client reading an error must not block the next request.
    yield listener
