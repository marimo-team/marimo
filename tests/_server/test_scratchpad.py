# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import asyncio
import json
from contextlib import contextmanager
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast
from unittest.mock import MagicMock, patch

import msgspec
import pytest
from inline_snapshot import snapshot

from marimo._ai._tools.types import CodeExecutionResult
from marimo._code_mode.screenshot_meta import (
    SCREENSHOT_AUTH_TOKEN_KEY,
    SCREENSHOT_FILE_KEY,
    SCREENSHOT_SERVER_URL_KEY,
)
from marimo._messaging.cell_output import CellChannel, CellOutput
from marimo._messaging.errors import MarimoExceptionRaisedError
from marimo._messaging.notification import (
    CellNotification,
    CompletedRunNotification,
    ExecutionNotification,
    NotificationMessage,
)
from marimo._messaging.serde import serialize_kernel_message
from marimo._runtime.commands import (
    CancelRunCommand,
    CommandMessage,
    CreateNotebookCommand,
    ExecuteScratchpadCommand,
    HTTPRequest,
)
from marimo._runtime.scratch import SCRATCH_CELL_ID
from marimo._server.scratchpad import (
    ScratchCellListener,
    _format_console,
    _format_sse,
    build_done_event,
    execute_scratchpad,
    extract_result,
    run_scratchpad_code,
    snapshot_for_scratchpad,
)
from marimo._session.events import SessionEventBus
from marimo._session.extensions.types import EventAwareExtension
from marimo._session.model import ConnectionState
from marimo._session.requests import InstantiateNotebookRequest
from marimo._session.scratchpad import Caller, ScratchpadRuns
from marimo._session.state.session_view import SessionView
from marimo._session.types import KernelState

if TYPE_CHECKING:
    from collections.abc import Iterator

    from starlette.types import Scope

    from marimo._session.session import Session

_TEST_RUN_ID = "test-run-id"


def _completed_run(run_id: str = _TEST_RUN_ID) -> CompletedRunNotification:
    return CompletedRunNotification(run_id=run_id)


def _make_session(
    notification: CellNotification | None = None,
) -> MagicMock:
    session = MagicMock()
    session.session_view = SessionView()
    if notification is not None:
        session.session_view.cell_notifications[SCRATCH_CELL_ID] = notification
    return session


def _parse_sse(sse: str) -> tuple[str, dict[str, object]]:
    """Parse an SSE string into (event_name, json_data)."""
    event = ""
    data = ""
    for line in sse.strip().splitlines():
        if line.startswith("event: "):
            event = line[len("event: ") :]
        elif line.startswith("data: "):
            data = line[len("data: ") :]
    return event, json.loads(data)


class TestSnapshotForScratchpad:
    """Snapshot helper shared by `/api/execute` and MCP `execute_code`."""

    def test_packages_document_and_outputs(self) -> None:
        from marimo._ast.cell import CellConfig
        from marimo._messaging.notebook.document import (
            NotebookCell as DocCell,
        )
        from marimo._types.ids import CellId_t

        cell = DocCell(
            id=CellId_t("a"),
            code="print('hi'); x = 1",
            name="",
            config=CellConfig(),
        )
        output = CellOutput(
            channel=CellChannel.OUTPUT, mimetype="text/plain", data="1"
        )
        console = [CellOutput.stdout("hi\n")]

        session = MagicMock()
        session.document.cells = (cell,)
        session.document.cell_ids = (cell.id,)
        session.session_view.get_cell_outputs.return_value = {cell.id: output}
        session.session_view.get_cell_console_outputs.return_value = {
            cell.id: console
        }

        notebook_cells, cell_outputs = snapshot_for_scratchpad(session)
        assert notebook_cells == (cell,)
        assert cell_outputs.output == snapshot({"a": output})
        assert cell_outputs.console_outputs == snapshot({"a": console})


def _build_request(
    *,
    scheme: str = "http",
    host: str = "localhost",
    port: int = 1234,
):
    """Build a real Starlette Request so `HTTPRequest.from_request`
    can read it without an exhaustive MagicMock setup."""
    from starlette.requests import Request

    scope: Scope = {
        "type": "http",
        "method": "POST",
        "scheme": scheme,
        "server": (host, port),
        "path": "/",
        "raw_path": b"/",
        "query_string": b"",
        "headers": [(b"host", f"{host}:{port}".encode())],
    }
    return Request(scope)


class _FakeSession:
    """Minimal duck-typed Session for `run_scratchpad_code` tests.

    Behaves like a real Session in the ways the runner cares about:

    * `scoped` registers a listener for the duration of the context.
    * `put_control_request` routes a `CompletedRunNotification` to
      the active listener so `listener.wait()` returns naturally —
      no need to monkey-patch listener internals.

    Set `auto_complete=False` to drive the timeout path (the listener
    will never see a completion event).
    """

    document: SimpleNamespace
    session_view: SessionView
    scratchpad_lock: asyncio.Lock
    control_requests: list[CommandMessage]
    instantiate_calls: list[
        tuple[InstantiateNotebookRequest, HTTPRequest | None]
    ]
    interrupt_count: int
    _auto_complete: bool
    _pre_complete_notifs: list[NotificationMessage]

    def __init__(self, *, auto_complete: bool = True) -> None:
        self.app_file_manager = SimpleNamespace(path=None)
        self.initialization_id = "__new__notebook"
        self.document = SimpleNamespace(cells=(), cell_ids=())
        self.session_view = SessionView()
        self.scratchpad_lock = asyncio.Lock()
        self.control_requests = []
        self.instantiate_calls = []
        self.interrupt_count = 0
        self._auto_complete = auto_complete
        self.bus = SessionEventBus()
        self.scratchpad_runs = ScratchpadRuns()
        self.scratchpad_runs.on_attach(self.as_session(), self.bus)
        self.supports_scratchpad_results = True
        self.supports_scratchpad_cancellation = True
        self.pid = 42
        self.attached: list[EventAwareExtension] = []
        self.submitted = asyncio.Event()
        self._pre_complete_notifs = []

    def as_session(self) -> Session:
        """Type-only cast to `Session` for the runner's signature."""
        return cast("Session", cast(object, self))

    def emit(self, notification: NotificationMessage) -> None:
        """Schedule a notification to be delivered to the active
        listener just before the auto-generated completion event."""
        self._pre_complete_notifs.append(notification)

    @contextmanager
    def scoped(
        self, listener: EventAwareExtension
    ) -> Iterator[EventAwareExtension]:
        self.attached.append(listener)
        listener.on_attach(self.as_session(), self.bus)
        try:
            yield listener
        finally:
            listener.on_detach()
            self.attached.remove(listener)

    def connection_state(self) -> ConnectionState:
        return ConnectionState.OPEN

    def kernel_pid(self) -> int:
        return self.pid

    def kernel_state(self) -> KernelState:
        return KernelState.RUNNING

    def notify(self, msg: NotificationMessage) -> None:
        self.bus.emit_notification_sent(
            self.as_session(), serialize_kernel_message(msg), msg
        )

    def start(self, run_id: str) -> None:
        self.notify(
            ExecutionNotification(
                cell_id=SCRATCH_CELL_ID,
                run_id=run_id,
                execution_id="exec",
                phase="running",
            )
        )

    @property
    def run_id(self) -> str:
        command = next(
            cmd
            for cmd in reversed(self.control_requests)
            if isinstance(cmd, ExecuteScratchpadCommand)
        )
        assert command.run_id is not None
        return command.run_id

    def instantiate(
        self,
        request: InstantiateNotebookRequest,
        *,
        http_request: HTTPRequest | None,
    ) -> None:
        self.instantiate_calls.append((request, http_request))

    def put_control_request(
        self,
        req: CommandMessage,
        from_consumer_id: object = None,
        *,
        require_queue: bool = False,
    ) -> None:
        del from_consumer_id, require_queue
        self.control_requests.append(req)
        if not isinstance(req, ExecuteScratchpadCommand):
            return
        self.submitted.set()
        pending, self._pre_complete_notifs = self._pre_complete_notifs, []
        for notif in pending:
            if (
                isinstance(notif, (CellNotification, ExecutionNotification))
                and notif.run_id is None
            ):
                notif = msgspec.structs.replace(notif, run_id=req.run_id)
            self.notify(notif)
        if self._auto_complete:
            self.notify(
                ExecutionNotification(
                    "exec", SCRATCH_CELL_ID, req.run_id, "planned"
                )
            )
            self.notify(CompletedRunNotification(run_id=req.run_id))

    def try_interrupt(self) -> None:
        self.interrupt_count += 1


class TestExtractResult:
    def test_no_notification(self) -> None:
        result = extract_result(_make_session())
        assert result == CodeExecutionResult(success=True)

    def test_string_output(self) -> None:
        notif = CellNotification(
            cell_id=SCRATCH_CELL_ID,
            output=CellOutput(
                channel=CellChannel.OUTPUT,
                mimetype="text/plain",
                data="hello",
            ),
            console=None,
            status="idle",
        )
        result = extract_result(_make_session(notif))
        assert result.success is True
        assert result.output == "hello"

    def test_dict_output_text_plain(self) -> None:
        notif = CellNotification(
            cell_id=SCRATCH_CELL_ID,
            output=CellOutput(
                channel=CellChannel.OUTPUT,
                mimetype="text/plain",
                data={"text/plain": "value", "text/html": "<b>value</b>"},
            ),
            console=None,
            status="idle",
        )
        result = extract_result(_make_session(notif))
        assert result.output == "value"

    def test_dict_output_html_fallback(self) -> None:
        notif = CellNotification(
            cell_id=SCRATCH_CELL_ID,
            output=CellOutput(
                channel=CellChannel.OUTPUT,
                mimetype="text/html",
                data={"text/html": "<b>hi</b>"},
            ),
            console=None,
            status="idle",
        )
        result = extract_result(_make_session(notif))
        assert result.output == "<b>hi</b>"

    def test_stdout_stderr(self) -> None:
        notif = CellNotification(
            cell_id=SCRATCH_CELL_ID,
            output=None,
            console=[
                CellOutput(
                    channel=CellChannel.STDOUT,
                    mimetype="text/plain",
                    data="out1",
                ),
                CellOutput(
                    channel=CellChannel.STDERR,
                    mimetype="text/plain",
                    data="err1",
                ),
                CellOutput(
                    channel=CellChannel.STDOUT,
                    mimetype="text/plain",
                    data="out2",
                ),
            ],
            status="idle",
        )
        result = extract_result(_make_session(notif))
        assert result.stdout == ["out1", "out2"]
        assert result.stderr == ["err1"]

    def test_listener_stderr_preserves_cross_cell_order(self) -> None:
        notif = CellNotification(
            cell_id=SCRATCH_CELL_ID,
            output=None,
            console=[
                CellOutput.stderr("scratch before\n"),
                CellOutput.stderr("scratch after\n"),
            ],
            status="idle",
        )
        listener = ScratchCellListener(run_id=_TEST_RUN_ID)
        listener.stderr.extend(
            ["scratch before\n", "child\n", "scratch after\n"]
        )

        result = extract_result(_make_session(notif), listener)

        assert result.stderr == [
            "scratch before\n",
            "child\n",
            "scratch after\n",
        ]

    def test_errors(self) -> None:
        err_obj = MagicMock()
        err_obj.msg = "NameError: x is not defined"
        notif = CellNotification(
            cell_id=SCRATCH_CELL_ID,
            output=CellOutput(
                channel=CellChannel.MARIMO_ERROR,
                mimetype="application/vnd.marimo+error",
                data=[err_obj],
            ),
            console=None,
            status="idle",
        )
        result = extract_result(_make_session(notif))
        assert result.success is False
        assert len(result.errors) == 1
        assert "NameError" in result.errors[0]

    def test_child_cell_errors_included(self) -> None:
        """extract_result reports failure when listener saw child errors."""
        notif = CellNotification(
            cell_id=SCRATCH_CELL_ID,
            output=CellOutput(
                channel=CellChannel.OUTPUT,
                mimetype="text/plain",
                data="summary",
            ),
            console=None,
            status="idle",
        )
        listener = ScratchCellListener(run_id=_TEST_RUN_ID)
        listener.child_error_summaries.append(
            "cell 'abc12345' raised ZeroDivisionError"
        )
        result = extract_result(_make_session(notif), listener)
        assert result.success is False
        assert result.errors == ["cell 'abc12345' raised ZeroDivisionError"]

    def test_none_console_entries_skipped(self) -> None:
        notif = CellNotification(
            cell_id=SCRATCH_CELL_ID,
            output=None,
            console=[
                None,
                CellOutput(  # type: ignore[list-item]
                    channel=CellChannel.STDOUT,
                    mimetype="text/plain",
                    data="ok",
                ),
            ],
            status="idle",
        )
        result = extract_result(_make_session(notif))
        assert result.stdout == ["ok"]


class TestFormatSse:
    def test_json_payload(self) -> None:
        result = _format_sse("done", {"success": True})
        assert result == 'event: done\ndata: {"success": true}\n\n'

    def test_newlines_in_json_are_escaped(self) -> None:
        result = _format_sse("stdout", {"data": "line1\nline2\n"})
        # The JSON string escapes \n, so it's a single data: line
        assert result.count("\ndata: ") == 1
        event, payload = _parse_sse(result)
        assert event == "stdout"
        assert payload["data"] == "line1\nline2\n"


class TestFormatConsole:
    def test_stdout(self) -> None:
        msg = CellNotification(
            cell_id=SCRATCH_CELL_ID,
            console=CellOutput.stdout("hello world\n"),
        )
        events = _format_console(msg)
        assert len(events) == 1
        event, payload = _parse_sse(events[0])
        assert event == "stdout"
        assert payload["data"] == "hello world\n"

    def test_stderr(self) -> None:
        msg = CellNotification(
            cell_id=SCRATCH_CELL_ID,
            console=CellOutput.stderr("warning\n"),
        )
        events = _format_console(msg)
        assert len(events) == 1
        event, payload = _parse_sse(events[0])
        assert event == "stderr"
        assert payload["data"] == "warning\n"

    def test_list_of_outputs(self) -> None:
        msg = CellNotification(
            cell_id=SCRATCH_CELL_ID,
            console=[
                CellOutput.stdout("line1\n"),
                CellOutput.stderr("err1\n"),
            ],
        )
        events = _format_console(msg)
        assert len(events) == 2
        assert _parse_sse(events[0])[0] == "stdout"
        assert _parse_sse(events[1])[0] == "stderr"

    def test_none_console(self) -> None:
        msg = CellNotification(cell_id=SCRATCH_CELL_ID)
        assert _format_console(msg) == []

    def test_none_entries_skipped(self) -> None:
        msg = CellNotification(
            cell_id=SCRATCH_CELL_ID,
            console=[
                None,  # type: ignore[list-item]
                CellOutput.stdout("ok\n"),
            ],
        )
        events = _format_console(msg)
        assert len(events) == 1

    def test_multiline_data_stays_single_sse_line(self) -> None:
        msg = CellNotification(
            cell_id=SCRATCH_CELL_ID,
            console=CellOutput.stdout("a\nb\nc\n"),
        )
        events = _format_console(msg)
        assert len(events) == 1
        # Should be exactly one data: line (newlines escaped in JSON)
        assert events[0].count("\ndata: ") == 1
        _, payload = _parse_sse(events[0])
        assert payload["data"] == "a\nb\nc\n"


class TestBuildDoneEvent:
    # `done` shape is uniform `{success, output}`. Failures always
    # carry an empty output — the actual error detail was streamed via
    # preceding `stderr` events.
    _EMPTY = {"mimetype": "text/plain", "data": ""}

    def test_quiet_rerun_has_no_previous_result(self) -> None:
        session = _make_session(
            CellNotification(
                SCRATCH_CELL_ID,
                output=CellOutput(
                    channel=CellChannel.OUTPUT,
                    mimetype="text/plain",
                    data="previous",
                ),
            )
        )
        session.session_view.add_notification(
            ExecutionNotification("second", SCRATCH_CELL_ID, "run", "planned")
        )
        assert extract_result(session) == CodeExecutionResult(success=True)
        _, data = _parse_sse(build_done_event(session))
        assert data == {"success": True, "output": self._EMPTY}

    def test_no_notification(self) -> None:
        event, data = _parse_sse(build_done_event(_make_session()))
        assert event == "done"
        assert data == snapshot({"success": True, "output": self._EMPTY})

    def test_success_with_output(self) -> None:
        notif = CellNotification(
            cell_id=SCRATCH_CELL_ID,
            output=CellOutput(
                channel=CellChannel.OUTPUT,
                mimetype="text/plain",
                data="42",
            ),
            status="idle",
        )
        _, data = _parse_sse(build_done_event(_make_session(notif)))
        assert data == snapshot(
            {
                "success": True,
                "output": {"mimetype": "text/plain", "data": "42"},
            }
        )

    def test_success_with_dict_output(self) -> None:
        notif = CellNotification(
            cell_id=SCRATCH_CELL_ID,
            output=CellOutput(
                channel=CellChannel.OUTPUT,
                mimetype="text/plain",
                data={"text/plain": "value", "text/html": "<b>v</b>"},
            ),
            status="idle",
        )
        _, data = _parse_sse(build_done_event(_make_session(notif)))
        assert data == snapshot(
            {
                "success": True,
                "output": {"mimetype": "text/plain", "data": "value"},
            }
        )

    def test_scratch_cell_error(self) -> None:
        """Scratch cell's own MARIMO_ERROR marks the done event as failed;
        the traceback itself is in preceding stderr events, not here."""
        err = MarimoExceptionRaisedError(
            msg="NameError: x is not defined",
            exception_type="NameError",
            raising_cell=None,
        )
        notif = CellNotification(
            cell_id=SCRATCH_CELL_ID,
            output=CellOutput.errors([err]),
            status="idle",
        )
        _, data = _parse_sse(build_done_event(_make_session(notif)))
        assert data == snapshot({"success": False, "output": self._EMPTY})

    def test_child_cell_error_reports_failure(self) -> None:
        """done event reports failure when listener saw child errors."""
        notif = CellNotification(
            cell_id=SCRATCH_CELL_ID,
            output=CellOutput(
                channel=CellChannel.OUTPUT,
                mimetype="text/plain",
                data="summary",
            ),
            status="idle",
        )
        listener = ScratchCellListener(run_id=_TEST_RUN_ID)
        listener.child_error_summaries.append(
            "cell 'abc12345' raised ZeroDivisionError"
        )
        _, data = _parse_sse(build_done_event(_make_session(notif), listener))
        assert data == snapshot({"success": False, "output": self._EMPTY})

    def test_no_child_errors_still_succeeds(self) -> None:
        """done event succeeds when listener has no child errors."""
        listener = ScratchCellListener(run_id=_TEST_RUN_ID)
        notif = CellNotification(
            cell_id=SCRATCH_CELL_ID,
            output=CellOutput(
                channel=CellChannel.OUTPUT,
                mimetype="text/plain",
                data="42",
            ),
            status="idle",
        )
        _, data = _parse_sse(build_done_event(_make_session(notif), listener))
        assert data == snapshot(
            {
                "success": True,
                "output": {"mimetype": "text/plain", "data": "42"},
            }
        )


class TestScratchCellListener:
    @pytest.mark.asyncio
    async def test_stream_basic(self) -> None:
        from marimo._messaging.serde import serialize_kernel_message

        listener = ScratchCellListener(run_id=_TEST_RUN_ID)
        event_bus = MagicMock()
        session = MagicMock()
        listener.on_attach(session, event_bus)

        running = CellNotification(cell_id=SCRATCH_CELL_ID, status="running")
        console = CellNotification(
            cell_id=SCRATCH_CELL_ID,
            console=CellOutput.stdout("hello\n"),
        )
        idle = CellNotification(cell_id=SCRATCH_CELL_ID, status="idle")

        for notif in [running, console, idle, _completed_run()]:
            listener.on_notification_sent(
                session, serialize_kernel_message(notif)
            )

        events: list[str] = []
        async for event in listener.stream():
            events.append(event)

        # running has no console → no events; console has stdout; idle has no console
        assert len(events) == 1
        name, payload = _parse_sse(events[0])
        assert name == "stdout"
        assert payload["data"] == "hello\n"

    @pytest.mark.asyncio
    async def test_ignores_unrelated_completed_run(self) -> None:
        """CompletedRun with a different run_id must NOT fire the sentinel."""
        import asyncio

        from marimo._messaging.serde import serialize_kernel_message

        listener = ScratchCellListener(run_id=_TEST_RUN_ID)
        event_bus = MagicMock()
        session = MagicMock()
        listener.on_attach(session, event_bus)

        # A CompletedRun from an unrelated command (e.g. session.instantiate)
        listener.on_notification_sent(
            session, serialize_kernel_message(_completed_run("other-run-id"))
        )

        # Consumer should still be blocked — no sentinel fired.
        got_event = asyncio.Event()

        async def consume() -> None:
            async for _ in listener.stream():
                got_event.set()

        task = asyncio.create_task(consume())
        try:
            await asyncio.wait_for(got_event.wait(), timeout=0.1)
            raise AssertionError("listener exited on wrong run_id")
        except TimeoutError:
            pass
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    @pytest.mark.asyncio
    async def test_ignores_other_cell_status(self) -> None:
        """Status-only notifications from non-scratch cells are ignored."""
        from marimo._messaging.serde import serialize_kernel_message

        listener = ScratchCellListener(run_id=_TEST_RUN_ID)
        event_bus = MagicMock()
        session = MagicMock()
        listener.on_attach(session, event_bus)

        other_cell = CellNotification(
            cell_id="other_cell_id",
            status="running",  # type: ignore[arg-type]
        )
        listener.on_notification_sent(
            session, serialize_kernel_message(other_cell)
        )
        assert listener._queue.empty()

    @pytest.mark.asyncio
    async def test_captures_other_cell_console(self) -> None:
        """Console output from non-scratch cells is captured."""
        from marimo._messaging.serde import serialize_kernel_message

        listener = ScratchCellListener(run_id=_TEST_RUN_ID)
        event_bus = MagicMock()
        session = MagicMock()
        listener.on_attach(session, event_bus)

        listener.on_notification_sent(
            session,
            serialize_kernel_message(
                CellNotification(cell_id=SCRATCH_CELL_ID, status="running")
            ),
        )
        other_console = CellNotification(
            cell_id="other_cell_id",
            console=CellOutput.stderr("error trace\n"),
        )
        listener.on_notification_sent(
            session, serialize_kernel_message(other_console)
        )
        assert not listener._queue.empty()

        listener.on_notification_sent(
            session, serialize_kernel_message(_completed_run())
        )

        events: list[str] = []
        async for event in listener.stream():
            events.append(event)

        assert len(events) == 1
        name, payload = _parse_sse(events[0])
        assert name == "stderr"
        assert payload["data"] == "error trace\n"

        assert listener.stderr == ["error trace\n"]

    @pytest.mark.asyncio
    async def test_captures_stderr_in_emission_order(self) -> None:
        """Scratch and child stderr retain their notification order."""
        from marimo._messaging.serde import serialize_kernel_message

        listener = ScratchCellListener(run_id=_TEST_RUN_ID)
        session = MagicMock()

        notifications = [
            CellNotification(
                cell_id=SCRATCH_CELL_ID,
                console=CellOutput.stderr("scratch before\n"),
            ),
            CellNotification(
                cell_id="other_cell_id",
                console=[
                    CellOutput.stderr("first child error\n"),
                    CellOutput.stdout("ordinary output\n"),
                    CellOutput.stderr("second child error\n"),
                ],
            ),
            CellNotification(
                cell_id=SCRATCH_CELL_ID,
                console=CellOutput.stderr("scratch after\n"),
            ),
        ]
        for notification in notifications:
            listener.on_notification_sent(
                session, serialize_kernel_message(notification)
            )

        assert listener.stderr == [
            "scratch before\n",
            "first child error\n",
            "second child error\n",
            "scratch after\n",
        ]

    @pytest.mark.asyncio
    async def test_ignores_stderr_outside_scratch_run(self) -> None:
        """Unrelated stderr before or after the scratch run is ignored."""
        from marimo._messaging.serde import serialize_kernel_message

        listener = ScratchCellListener(run_id=_TEST_RUN_ID)
        session = MagicMock()

        notifications: list[NotificationMessage] = [
            CellNotification(
                cell_id="browser-cell",
                console=CellOutput.stderr("before\n"),
            ),
            CellNotification(cell_id=SCRATCH_CELL_ID, status="running"),
            CellNotification(
                cell_id="child-cell",
                console=CellOutput.stderr("during\n"),
            ),
            _completed_run(),
            CellNotification(
                cell_id="child-cell",
                console=CellOutput.stderr("trailing\n"),
            ),
            CellNotification(
                cell_id="browser-cell",
                console=CellOutput.stderr("after\n"),
            ),
        ]
        for notification in notifications:
            listener.on_notification_sent(
                session, serialize_kernel_message(notification)
            )

        assert listener.stderr == ["during\n"]

    @pytest.mark.asyncio
    async def test_stream_cancelled_on_disconnect(self) -> None:
        """stream() can be cancelled externally (simulating client disconnect)."""
        import asyncio

        from marimo._messaging.serde import serialize_kernel_message

        listener = ScratchCellListener(run_id=_TEST_RUN_ID)
        event_bus = MagicMock()
        session = MagicMock()
        listener.on_attach(session, event_bus)

        # Send one stdout event but no sentinel — stream would block forever
        console = CellNotification(
            cell_id=SCRATCH_CELL_ID,
            console=CellOutput.stdout("partial\n"),
        )
        listener.on_notification_sent(
            session, serialize_kernel_message(console)
        )

        events: list[str] = []
        got_first_event = asyncio.Event()

        async def consume() -> None:
            async for event in listener.stream():
                events.append(event)
                got_first_event.set()

        task = asyncio.create_task(consume())
        await got_first_event.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        # Got the partial event before cancellation
        assert len(events) == 1
        name, payload = _parse_sse(events[0])
        assert name == "stdout"
        assert payload["data"] == "partial\n"


class TestRunScratchpadCode:
    """Regression guards for `run_scratchpad_code` — the runner that
    backs the AI `execute_code` tool."""

    @staticmethod
    def _execute_command(session: _FakeSession) -> ExecuteScratchpadCommand:
        cmds = [
            c
            for c in session.control_requests
            if isinstance(c, ExecuteScratchpadCommand)
        ]
        assert len(cmds) == 1, (
            f"expected one ExecuteScratchpadCommand, got {session.control_requests!r}"
        )
        return cmds[0]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", [None, "notebooks/my notebook.py"])
    async def test_stamps_screenshot_meta_and_run_id_on_command(
        self, path: str | None
    ) -> None:
        """Regression guard: `run_id` and screenshot meta must reach
        the `ExecuteScratchpadCommand` unchanged. Without `run_id`,
        `ScratchCellListener` filters out the completion event and
        every code-mode tool call hangs ~30s before timing out."""
        session = _FakeSession()
        session.app_file_manager.path = path
        request = _build_request()
        request.scope["meta"] = {"trace": "original"}

        result = await run_scratchpad_code(
            session.as_session(),
            request,
            code="x = 1",
            server_url="http://localhost:1234",
            auth_token="fake-token",
        )

        assert result.success is True
        cmd = self._execute_command(session)
        assert cmd.run_id is not None
        assert cmd.request is not None
        assert cmd.request.meta[SCREENSHOT_SERVER_URL_KEY] == (
            "http://localhost:1234"
        )
        assert cmd.request.meta[SCREENSHOT_AUTH_TOKEN_KEY] == "fake-token"
        assert cmd.request.meta["trace"] == "original"
        _, initialization = session.instantiate_calls[0]
        assert initialization is not None
        assert (
            initialization.meta
            == request.scope["meta"]
            == {"trace": "original"}
        )
        assert cmd.request.meta[SCREENSHOT_FILE_KEY] == (
            path or session.initialization_id
        )

    @pytest.mark.asyncio
    async def test_snapshots_cell_outputs_onto_command(self) -> None:
        """`run_scratchpad_code` must snapshot existing cell outputs
        onto the command (via `snapshot_for_scratchpad`), same as the
        `/execute` endpoint and MCP code server. Without this, code-mode
        invoked by the AI `execute_code` tool sees every `cell.output`
        as `None` while the other entry points expose them."""
        from marimo._types.ids import CellId_t

        session = _FakeSession()
        output = CellOutput(
            channel=CellChannel.OUTPUT, mimetype="text/plain", data="42"
        )
        console = CellOutput.stdout("hi\n")
        session.document.cell_ids = (CellId_t("a"),)
        session.session_view.add_notification(
            CellNotification(CellId_t("a"), output=output, console=console)
        )

        await run_scratchpad_code(
            session.as_session(),
            _build_request(),
            code="x = 1",
            server_url="u",
            auth_token="t",
        )

        cmd = self._execute_command(session)
        assert cmd.cell_outputs is not None
        assert cmd.cell_outputs.output == snapshot({"a": output})
        assert cmd.cell_outputs.console_outputs == snapshot({"a": [console]})

    @pytest.mark.asyncio
    async def test_instantiates_session_without_auto_run(self) -> None:
        """The runner must seed the dependency graph before executing
        (so `_code_mode.run_cell` can resolve cell IDs) but it must
        NOT auto-run the notebook's cells."""
        session = _FakeSession()

        await run_scratchpad_code(
            session.as_session(),
            _build_request(),
            code="x = 1",
            server_url="u",
            auth_token="t",
        )

        assert len(session.instantiate_calls) == 1
        instantiate_req, _ = session.instantiate_calls[0]
        assert instantiate_req.auto_run is False

    @pytest.mark.asyncio
    async def test_holds_scratchpad_lock_while_putting_execute_command(
        self,
    ) -> None:
        """`scratchpad_lock` must be held while putting the execute
        command so two concurrent code-mode calls can't interleave."""
        session = _FakeSession()
        lock_held: list[bool] = []
        original_put = session.put_control_request

        def spy(
            req: CommandMessage,
            from_consumer_id: object = None,
            *,
            require_queue: bool = False,
        ) -> None:
            if isinstance(req, ExecuteScratchpadCommand):
                lock_held.append(session.scratchpad_lock.locked())
            original_put(req, from_consumer_id, require_queue=require_queue)

        session.put_control_request = spy  # type: ignore[method-assign]

        await run_scratchpad_code(
            session.as_session(),
            _build_request(),
            code="x = 1",
            server_url="u",
            auth_token="t",
        )

        assert lock_held == [True]

    @pytest.mark.asyncio
    async def test_slow_reader_does_not_extend_the_console_flush(self) -> None:
        session = _FakeSession()
        async with execute_scratchpad(
            session.as_session(), code="pass", caller="pair"
        ) as listener:

            def write(text: str) -> None:
                session.notify(
                    CellNotification(
                        cell_id=SCRATCH_CELL_ID,
                        run_id=session.run_id,
                        console=CellOutput.stdout(text),
                    )
                )

            write("buffered")
            stream = listener.stream()
            assert _parse_sse(await anext(stream)) == (
                "stdout",
                {"data": "buffered"},
            )
            write("after the flush")
            assert [event async for event in stream] == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("supported", [True, False])
    async def test_disconnect_before_start(self, supported: bool) -> None:
        session = _FakeSession(auto_complete=False)
        session.supports_scratchpad_cancellation = supported
        with pytest.raises(GeneratorExit):
            async with execute_scratchpad(
                session.as_session(), code="pass", caller="pair"
            ):
                raise GeneratorExit
        assert session.control_requests[1:] == (
            [CancelRunCommand(run_id=session.run_id)] if supported else []
        )
        session.start("other")
        await asyncio.sleep(0)
        assert session.interrupt_count == 0
        session.start(session.run_id)
        await asyncio.sleep(0)
        assert session.interrupt_count == 1

    @pytest.mark.asyncio
    async def test_disconnect_and_lock_release_in_same_turn(self) -> None:
        from anyio import CancelScope

        session = _FakeSession()
        await session.scratchpad_lock.acquire()
        with CancelScope() as scope:
            loop = asyncio.get_running_loop()
            loop.call_soon(session.scratchpad_lock.release)
            loop.call_soon(scope.cancel)
            async with execute_scratchpad(
                session.as_session(), code="pass", caller="pair"
            ):
                pytest.fail("Submitted disconnected request")
        assert not session.control_requests
        assert not session.attached
        assert not session.scratchpad_lock.locked()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("initialized", [True, False])
    async def test_queue_error_reaches_caller_and_releases_run(
        self, initialized: bool
    ) -> None:
        from marimo._session.extensions.extensions import QueueExtension
        from marimo._session.extensions.types import ExtensionRegistry
        from marimo._session.session import SessionImpl

        session = _FakeSession(auto_complete=False)
        real = SessionImpl.__new__(SessionImpl)
        real.extensions = ExtensionRegistry()
        real._event_bus = session.bus
        real._closed = False
        real._instantiated = initialized
        real.app_file_manager = MagicMock()
        manager = MagicMock()
        manager.put_control_request.side_effect = OSError("queue unavailable")
        queue = QueueExtension(manager)
        real.extensions.add(queue)
        with (
            session.scoped(queue),
            patch.object(session, "instantiate", real.instantiate),
            patch.object(
                session, "put_control_request", real.put_control_request
            ),
        ):
            result = await run_scratchpad_code(
                session.as_session(),
                _build_request(),
                code="pass",
                server_url="u",
                auth_token="t",
                timeout=1,
            )
            assert manager.put_control_request.call_count == 1
            assert real._instantiated is initialized
            if not initialized:
                manager.put_control_request.side_effect = None
                real.instantiate(
                    InstantiateNotebookRequest(
                        object_ids=[], values=[], auto_run=False
                    ),
                    http_request=None,
                )
                assert manager.put_control_request.call_count == 2
                assert isinstance(
                    manager.put_control_request.call_args.args[0],
                    CreateNotebookCommand,
                )
        # Registration alone is insufficient once the queue unsubscribes.
        with pytest.raises(RuntimeError, match="not subscribed"):
            real.put_control_request(
                CancelRunCommand(run_id="detached"),
                from_consumer_id=None,
                require_queue=True,
            )
        assert not result.success
        assert "Could not submit" in result.errors[0]
        assert not session.scratchpad_runs._runs
        assert not session.attached

    @pytest.mark.asyncio
    async def test_early_exit_withdraws_unfinished_request(self) -> None:
        session = _FakeSession(auto_complete=False)
        async with execute_scratchpad(
            session.as_session(),
            code="pass",
            caller="pair",
            request=_build_request(),
            server_url="url",
            auth_token="token",
        ):
            _, initial = session.instantiate_calls[0]
            assert initial is not None
            assert SCREENSHOT_AUTH_TOKEN_KEY not in initial.meta
            assert SCREENSHOT_SERVER_URL_KEY not in initial.meta
        assert session.control_requests[1:] == [
            CancelRunCommand(run_id=session.run_id)
        ]

    @pytest.mark.asyncio
    async def test_submission_cancellation_releases_tracking(self) -> None:
        session = _FakeSession()
        with (
            patch.object(
                session,
                "put_control_request",
                side_effect=asyncio.CancelledError,
            ),
            pytest.raises(asyncio.CancelledError),
        ):
            async with execute_scratchpad(
                session.as_session(), code="pass", caller="pair"
            ):
                pytest.fail("Cancelled before submission")
        assert not session.scratchpad_runs._runs
        assert not session.attached

    @pytest.mark.asyncio
    async def test_untagged_kernel_rejected_before_submission(self) -> None:
        session = _FakeSession()
        session.supports_scratchpad_results = False
        async with execute_scratchpad(
            session.as_session(), code="pass", caller="pair"
        ) as listener:
            assert not session.scratchpad_lock.locked()
            assert "0.25.2" in await anext(listener.stream())
        assert not session.control_requests
        assert not session.instantiate_calls

    @pytest.mark.asyncio
    async def test_session_close_preserves_stderr_for_this_run(self) -> None:
        listener = ScratchCellListener(run_id=_TEST_RUN_ID)
        session = _FakeSession(auto_complete=False)
        with (
            session.scoped(listener),
            patch.object(
                session,
                "connection_state",
                return_value=ConnectionState.CLOSED,
            ),
        ):
            for run in ("other", _TEST_RUN_ID):
                session.notify(
                    CellNotification(
                        SCRATCH_CELL_ID,
                        run_id=run,
                        console=CellOutput.stderr(run),
                    )
                )
            session.notify(
                CellNotification(
                    SCRATCH_CELL_ID,
                    run_id=_TEST_RUN_ID,
                    console=CellOutput.stdout("prior"),
                )
            )
            listener.on_detach()
        result = extract_result(session, listener)
        assert result.stdout == ["prior"]
        assert result.stderr == [_TEST_RUN_ID]
        assert "Session closed" in result.errors[-1]
        events = [_parse_sse(e) async for e in listener.stream()]
        assert events[-1][1]["data"] == "\n" + result.errors[-1] + "\n"

    @pytest.mark.asyncio
    async def test_closed_session_finishes_stream(self) -> None:
        session = _FakeSession()
        state = ConnectionState.CLOSED
        async with session.scratchpad_lock:

            async def collect() -> list[str]:
                async with execute_scratchpad(
                    session.as_session(), code="pass", caller="pair"
                ) as listener:
                    return [event async for event in listener.stream()] + [
                        build_done_event(session, listener)
                    ]

            task = asyncio.create_task(collect())
            await asyncio.sleep(0)
        with patch.object(session, "connection_state", return_value=state):
            events = await asyncio.wait_for(task, timeout=2)
        assert len(events) == 2
        assert "Session closed" in events[0]
        assert _parse_sse(events[-1])[1]["success"] is False
        assert not session.control_requests
        assert not session.scratchpad_runs._runs

    @pytest.mark.asyncio
    async def test_rename_while_waiting_for_scratchpad(self) -> None:
        session = _FakeSession()
        session.app_file_manager.path = "old.py"
        async with session.scratchpad_lock:
            task = asyncio.create_task(
                run_scratchpad_code(
                    session.as_session(),
                    _build_request(),
                    code="pass",
                    server_url="u",
                    auth_token="t",
                )
            )
            await asyncio.sleep(0)
            session.app_file_manager.path = "new.py"
        assert (await task).success
        request = self._execute_command(session).request
        assert request is not None
        assert request.meta[SCREENSHOT_FILE_KEY] == "new.py"

    @pytest.mark.asyncio
    async def test_failed_cancel_still_interrupts_a_late_start(self) -> None:
        session = _FakeSession(auto_complete=False)
        submit = session.put_control_request

        def put(command: CommandMessage, **_kwargs: object) -> None:
            if isinstance(command, CancelRunCommand):
                raise OSError("queue unavailable")
            submit(command)

        with patch.object(session, "put_control_request", put):
            async with execute_scratchpad(
                session.as_session(), code="pass", caller="pair"
            ):
                pass
        session.start(session.run_id)
        await asyncio.sleep(0)
        assert session.interrupt_count == 1
        assert not session.scratchpad_runs._runs

    @pytest.mark.asyncio
    async def test_failed_submission_detaches_before_streaming(self) -> None:
        session = _FakeSession()
        with patch.object(session, "put_control_request", side_effect=OSError):
            async with execute_scratchpad(
                session.as_session(), code="pass", caller="pair"
            ) as listener:
                assert not session.attached
                assert not session.scratchpad_runs._runs
                assert not session.scratchpad_lock.locked()
                assert "Could not submit" in await anext(listener.stream())

    @pytest.mark.asyncio
    async def test_waiting_cancellations_share_one_subscription(self) -> None:
        session = _FakeSession(auto_complete=False)
        for _ in range(5):
            async with execute_scratchpad(
                session.as_session(), code="pass", caller="sidebar"
            ):
                pass
        assert not session.attached
        assert len(session.scratchpad_runs._runs) == 5
        for command in session.control_requests:
            if isinstance(command, CancelRunCommand):
                session.notify(_completed_run(command.run_id))
        assert not session.scratchpad_runs._runs

    @pytest.mark.asyncio
    async def test_session_close_disarms_pending_interrupt(self) -> None:
        session = _FakeSession(auto_complete=False)
        async with execute_scratchpad(
            session.as_session(), code="pass", caller="sidebar"
        ):
            session.start(session.run_id)
        session.scratchpad_runs.on_detach()
        await asyncio.sleep(0)
        assert not session.attached
        assert session.interrupt_count == 0

    @pytest.mark.asyncio
    async def test_submission_failure_wins_over_expired_deadline(self) -> None:
        listener = ScratchCellListener(run_id=_TEST_RUN_ID)
        listener.fail("Kernel unavailable")
        with patch(
            "marimo._server.scratchpad.asyncio", wraps=asyncio
        ) as clock:
            assert await listener.wait(timeout=0)
            clock.sleep.assert_not_called()

    @pytest.mark.asyncio
    async def test_completion_at_deadline_still_flushes_console(self) -> None:
        session = _FakeSession(auto_complete=False)
        async with execute_scratchpad(
            session.as_session(), code="pass", caller="sidebar"
        ) as listener:
            asyncio.get_running_loop().call_soon(
                session.notify, _completed_run(session.run_id)
            )
            with patch(
                "marimo._server.scratchpad.asyncio", wraps=asyncio
            ) as clock:
                assert await listener.wait(timeout=0)
                clock.sleep.assert_called_once_with(0.05)

    @pytest.mark.asyncio
    async def test_timeout_interrupts_only_the_running_sidebar_call(
        self,
    ) -> None:
        session = _FakeSession(auto_complete=False)
        session.emit(
            ExecutionNotification("exec", SCRATCH_CELL_ID, None, "running")
        )
        result = await run_scratchpad_code(
            session.as_session(),
            _build_request(),
            code="pass",
            server_url="u",
            auth_token="t",
            timeout=0,
        )
        await asyncio.sleep(0)
        assert not result.success
        assert session.interrupt_count == 1
        assert len(session.control_requests) == 1

    @pytest.mark.asyncio
    async def test_timeout_withdraws_queued_code(self) -> None:
        session = _FakeSession(auto_complete=False)
        result = await run_scratchpad_code(
            session.as_session(),
            _build_request(),
            code="pass",
            server_url="u",
            auth_token="t",
            timeout=0.01,
        )
        assert not result.success
        assert result.errors == [
            "Execution timed out after 0.01s. The code may have run. Check before retrying."
        ]
        assert session.control_requests[1:] == [
            CancelRunCommand(run_id=session.run_id)
        ]
        assert session.interrupt_count == 0
        assert session.run_id in session.scratchpad_runs._runs
        session.bus.emit_notification_sent(
            session.as_session(),
            serialize_kernel_message(_completed_run(session.run_id)),
        )
        assert not session.attached
        assert not session.scratchpad_runs._runs

    @pytest.mark.asyncio
    @pytest.mark.parametrize("running", [True, False])
    async def test_cancelled_wait_interrupts_running_code(
        self, running: bool
    ) -> None:
        session = _FakeSession(auto_complete=False)
        task = asyncio.create_task(
            run_scratchpad_code(
                session.as_session(),
                _build_request(),
                code="pass",
                server_url="u",
                auth_token="t",
            )
        )
        await session.submitted.wait()
        if running:
            session.start(session.run_id)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0)
        assert session.interrupt_count == int(running)
        assert session.control_requests[1:] == (
            [] if running else [CancelRunCommand(run_id=session.run_id)]
        )
        session.notify(_completed_run(session.run_id))
        assert not session.attached
        assert not session.scratchpad_runs._runs

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("caller", "interrupts"), [("pair", 1), ("sidebar", 1), ("mcp", 0)]
    )
    @pytest.mark.parametrize("late", [True, False])
    async def test_cancel_racing_start(
        self, caller: Caller, interrupts: int, late: bool
    ) -> None:
        session = _FakeSession(auto_complete=False)
        async with execute_scratchpad(
            session.as_session(), code="pass", caller=caller
        ):
            session.start("other")
            session.notify(_completed_run("other"))
            if not late:
                session.start(session.run_id)
        assert session.control_requests[1:] == (
            [CancelRunCommand(run_id=session.run_id)] if late else []
        )
        assert not session.attached
        if caller == "mcp":
            assert not session.scratchpad_runs._runs
        if late:
            session.start(session.run_id)
        session.start(session.run_id)
        assert session.interrupt_count == 0
        await asyncio.sleep(0)
        assert session.interrupt_count == interrupts
        session.notify(_completed_run(session.run_id))
        assert not session.attached
        assert not session.scratchpad_runs._runs

    @pytest.mark.asyncio
    @pytest.mark.parametrize("replacement", [True, False])
    async def test_recheck_spares_successor(self, replacement: bool) -> None:
        session = _FakeSession(auto_complete=False)
        with pytest.raises(GeneratorExit):
            async with execute_scratchpad(
                session.as_session(), code="pass", caller="pair"
            ):
                raise GeneratorExit
        session.start(session.run_id)
        if replacement:
            session.pid += 1
        else:
            session.notify(_completed_run(session.run_id))
            session.start("next")
        await asyncio.sleep(0)
        assert session.interrupt_count == 0
        assert not session.attached
        assert not session.scratchpad_runs._runs

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("message", "expected_error"),
        [
            (
                "division by zero",
                "cell 'child-cell' raised ZeroDivisionError: division by zero",
            ),
            (
                "ZeroDivisionError: division by zero",
                "cell 'child-cell' raised ZeroDivisionError: division by zero",
            ),
            (
                "ZeroDivisionError",
                "cell 'child-cell' raised ZeroDivisionError",
            ),
            ("", "cell 'child-cell' raised ZeroDivisionError"),
            (
                "This cell raised an exception: ZeroDivisionError",
                "cell 'child-cell' raised ZeroDivisionError",
            ),
        ],
    )
    async def test_child_cell_diagnostics_flow_into_result(
        self, message: str, expected_error: str
    ) -> None:
        """End-to-end: child-cell errors captured by the listener during
        execution must surface in the result with their message and traceback.
        Otherwise the AI learns only the exception type, not what failed or
        where. This also pins down the `extract_result(session, listener)`
        plumbing; dropping the listener silently loses every child-cell error.
        """
        from marimo._types.ids import CellId_t

        session = _FakeSession()
        # Real scratch cell runs emit an idle notification even when
        # their own output is empty; without one, extract_result
        # short-circuits before consulting the listener.
        session.session_view.cell_notifications[SCRATCH_CELL_ID] = (
            CellNotification(
                cell_id=SCRATCH_CELL_ID,
                output=CellOutput(
                    channel=CellChannel.OUTPUT,
                    mimetype="text/plain",
                    data="",
                ),
                console=None,
                status="idle",
            )
        )
        session.emit(
            CellNotification(cell_id=SCRATCH_CELL_ID, status="running")
        )
        session.emit(
            CellNotification(
                cell_id=CellId_t("child-cell"),
                console=CellOutput.stderr(
                    "Traceback (most recent call last):\n"
                    '  File "<cell-child-cell>", line 2, in <module>\n'
                    "    return 1 / 0\n"
                    "           ~~^~~\n"
                    "ZeroDivisionError: division by zero\n"
                ),
            )
        )
        session.emit(
            CellNotification(
                cell_id=CellId_t("child-cell"),
                output=CellOutput.errors(
                    [
                        MarimoExceptionRaisedError(
                            msg=message,
                            exception_type="ZeroDivisionError",
                            raising_cell=None,
                        )
                    ]
                ),
                console=None,
                status="idle",
            )
        )

        result = await run_scratchpad_code(
            session.as_session(),
            _build_request(),
            code="run_cell('child-cell')",
            server_url="u",
            auth_token="t",
        )

        assert result.success is False
        assert result.errors == [expected_error]
        assert result.stderr == [
            (
                "Traceback (most recent call last):\n"
                '  File "<cell-child-cell>", line 2, in <module>\n'
                "    return 1 / 0\n"
                "           ~~^~~\n"
                "ZeroDivisionError: division by zero\n"
            )
        ]

    @pytest.mark.asyncio
    async def test_listener_registered_only_while_lock_held(self) -> None:
        """The listener must be scoped only while `scratchpad_lock` is held.
        Scoping before the lock lets a concurrent execute waiting on the lock
        accumulate this run's console output (see #10035)."""
        session = _FakeSession()
        locked_when_scoped: list[bool] = []
        original_scoped = session.scoped

        @contextmanager
        def recording_scoped(
            listener: EventAwareExtension,
        ) -> Iterator[EventAwareExtension]:
            locked_when_scoped.append(session.scratchpad_lock.locked())
            with original_scoped(listener) as scoped_listener:
                yield scoped_listener

        session.scoped = recording_scoped  # type: ignore[method-assign]

        await run_scratchpad_code(
            session.as_session(),
            _build_request(),
            code="x = 1",
            server_url="u",
            auth_token="t",
        )

        assert locked_when_scoped == [True]
