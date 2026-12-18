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
from marimo._messaging.errors import (
    MarimoAncestorStoppedError,
    MarimoExceptionRaisedError,
    MarimoInterruptionError,
    MarimoSyntaxError,
)
from marimo._messaging.notification import (
    CellNotification,
    CompletedRunNotification,
    ExecutionNotification,
    InterruptedNotification,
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
from marimo._types.ids import CellId_t

if TYPE_CHECKING:
    from collections.abc import Iterator

    from starlette.types import Scope

    from marimo._session.session import Session

_TEST_RUN_ID = "test-run-id"


def _completed_run(run_id: str = _TEST_RUN_ID) -> CompletedRunNotification:
    return CompletedRunNotification(run_id=run_id)


def _send(
    listener: ScratchCellListener, *notifications: NotificationMessage
) -> None:
    session = MagicMock()
    for notification in notifications:
        listener.on_notification_sent(
            session, serialize_kernel_message(notification)
        )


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
        require_queue: bool = False,
    ) -> None:
        del require_queue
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


async def test_stream_preserves_console_chunks_and_escapes_newlines() -> None:
    listener = ScratchCellListener(run_id=_TEST_RUN_ID, streaming=True)
    _send(
        listener,
        ExecutionNotification(
            "root", SCRATCH_CELL_ID, _TEST_RUN_ID, "planned"
        ),
        CellNotification(
            cell_id=SCRATCH_CELL_ID,
            run_id=_TEST_RUN_ID,
            console=[
                CellOutput.stdout("a\nb\n"),
                CellOutput.stderr("warning\n"),
            ],
        ),
        _completed_run(),
    )
    events = [event async for event in listener.stream()]
    assert all(event.count("\ndata: ") == 1 for event in events)
    assert [_parse_sse(event) for event in events] == [
        ("stdout", {"data": "a\nb\n"}),
        ("stderr", {"data": "warning\n"}),
    ]


class TestScratchCellListener:
    _EMPTY = {"mimetype": "text/plain", "data": ""}

    @pytest.mark.parametrize(
        ("data", "display"),
        [
            ("hello", "hello"),
            ({"text/plain": "plain", "text/html": "<b>html</b>"}, "plain"),
            ({"text/html": "<b>html</b>"}, "<b>html</b>"),
        ],
    )
    def test_returns_output_in_both_wire_formats(
        self, data: str | dict[str, str], display: str
    ) -> None:
        listener = ScratchCellListener(run_id=_TEST_RUN_ID)
        _send(
            listener,
            ExecutionNotification(
                "scratch", SCRATCH_CELL_ID, _TEST_RUN_ID, "planned"
            ),
            CellNotification(
                cell_id=SCRATCH_CELL_ID,
                output=CellOutput(CellChannel.OUTPUT, "text/html", data),
                run_id=_TEST_RUN_ID,
                execution_id="scratch",
            ),
            _completed_run(),
        )

        assert extract_result(listener) == CodeExecutionResult(
            success=True, output=display, output_mimetype="text/html"
        )
        assert _parse_sse(build_done_event(listener)) == (
            "done",
            {
                "success": True,
                "output": {"mimetype": "text/html", "data": display},
            },
        )

    def test_new_attempt_clears_previous_scratch_output_and_stdout(
        self,
    ) -> None:
        listener = ScratchCellListener(run_id=_TEST_RUN_ID)
        _send(
            listener,
            ExecutionNotification(
                "first", SCRATCH_CELL_ID, _TEST_RUN_ID, "planned"
            ),
            CellNotification(
                cell_id=SCRATCH_CELL_ID,
                output=CellOutput(
                    CellChannel.OUTPUT, "text/plain", "previous"
                ),
                console=CellOutput.stdout("first stdout"),
                run_id=_TEST_RUN_ID,
                execution_id="first",
            ),
            ExecutionNotification(
                "second", SCRATCH_CELL_ID, _TEST_RUN_ID, "planned"
            ),
            CellNotification(
                cell_id=SCRATCH_CELL_ID,
                output=CellOutput(
                    CellChannel.OUTPUT, "text/plain", "late previous"
                ),
                console=CellOutput.stdout("late first stdout"),
                run_id=_TEST_RUN_ID,
                execution_id="first",
            ),
            _completed_run(),
        )

        assert extract_result(listener) == CodeExecutionResult(success=True)
        assert _parse_sse(build_done_event(listener)) == (
            "done",
            {"success": True, "output": self._EMPTY},
        )

    def test_successful_retry_keeps_the_first_scratch_error(self) -> None:
        listener = ScratchCellListener(run_id=_TEST_RUN_ID)
        _send(
            listener,
            ExecutionNotification(
                "one", SCRATCH_CELL_ID, _TEST_RUN_ID, "planned"
            ),
            CellNotification(
                cell_id=SCRATCH_CELL_ID,
                execution_id="one",
                run_id=_TEST_RUN_ID,
                output=CellOutput.errors(
                    [MarimoSyntaxError("Invalid syntax")]
                ),
            ),
            ExecutionNotification(
                "two", SCRATCH_CELL_ID, _TEST_RUN_ID, "planned"
            ),
            CellNotification(
                cell_id=SCRATCH_CELL_ID,
                execution_id="two",
                run_id=_TEST_RUN_ID,
                output=CellOutput(CellChannel.OUTPUT, "text/plain", "latest"),
            ),
            _completed_run(),
        )
        result = extract_result(listener)
        assert not result.success
        assert result.errors == ["Invalid syntax"]
        assert result.output == "latest"

    def test_nested_scratch_execution_preserves_root_output_and_stdout(
        self,
    ) -> None:
        listener = ScratchCellListener(run_id=_TEST_RUN_ID)
        _send(
            listener,
            ExecutionNotification(
                "root", SCRATCH_CELL_ID, _TEST_RUN_ID, "planned"
            ),
            CellNotification(
                cell_id=SCRATCH_CELL_ID,
                output=CellOutput(CellChannel.OUTPUT, "text/plain", "root"),
                console=CellOutput.stdout("before nested run"),
                run_id=_TEST_RUN_ID,
                execution_id="root",
            ),
            ExecutionNotification(
                "nested",
                SCRATCH_CELL_ID,
                _TEST_RUN_ID,
                "planned",
                caused_by="root",
            ),
            CellNotification(
                cell_id=SCRATCH_CELL_ID,
                output=CellOutput(CellChannel.OUTPUT, "text/plain", "nested"),
                console=CellOutput.stdout("nested stdout"),
                run_id=_TEST_RUN_ID,
                execution_id="nested",
            ),
            CellNotification(
                cell_id=SCRATCH_CELL_ID,
                console=CellOutput.stdout("after nested run"),
                run_id=_TEST_RUN_ID,
                execution_id="root",
            ),
            _completed_run(),
        )

        assert extract_result(listener) == CodeExecutionResult(
            success=True,
            output="root",
            output_mimetype="text/plain",
            stdout=["before nested run", "after nested run"],
        )

    def test_child_error_survives_nested_rerun_of_same_cell(self) -> None:
        listener = ScratchCellListener(run_id=_TEST_RUN_ID)
        child = CellId_t("child")
        _send(
            listener,
            ExecutionNotification(
                "root", SCRATCH_CELL_ID, _TEST_RUN_ID, "planned"
            ),
            ExecutionNotification("outer", child, _TEST_RUN_ID, "planned"),
            ExecutionNotification(
                "nested", child, _TEST_RUN_ID, "planned", caused_by="outer"
            ),
            ExecutionNotification("nested", child, _TEST_RUN_ID, "completed"),
            CellNotification(
                cell_id=child,
                output=CellOutput.errors(
                    [
                        MarimoExceptionRaisedError(
                            "Bad value", "ValueError", None
                        )
                    ]
                ),
                run_id=_TEST_RUN_ID,
                execution_id="outer",
            ),
            _completed_run(),
        )

        assert extract_result(listener) == CodeExecutionResult(
            success=False, errors=["cell 'child' raised ValueError: Bad value"]
        )
        assert _parse_sse(build_done_event(listener)) == (
            "done",
            {"success": False, "output": self._EMPTY},
        )

    @pytest.mark.parametrize(
        ("completion", "interruption", "error"),
        [
            (_completed_run(), None, None),
            (
                CompletedRunNotification(
                    run_id=_TEST_RUN_ID,
                    outcome="failed",
                    error="Kernel rejected command",
                ),
                None,
                "Kernel rejected command",
            ),
            (
                CompletedRunNotification(
                    run_id=_TEST_RUN_ID, outcome="failed"
                ),
                None,
                "Execution failed",
            ),
            (
                CompletedRunNotification(
                    run_id=_TEST_RUN_ID, outcome="interrupted"
                ),
                None,
                "Execution was interrupted",
            ),
            (
                _completed_run(),
                InterruptedNotification(run_id=_TEST_RUN_ID),
                "Execution was interrupted",
            ),
            (_completed_run(), InterruptedNotification(run_id="other"), None),
            (_completed_run(), InterruptedNotification(run_id=None), None),
        ],
    )
    async def test_command_outcomes(
        self,
        completion: CompletedRunNotification,
        interruption: InterruptedNotification | None,
        error: str | None,
    ) -> None:
        structured = ScratchCellListener(run_id=_TEST_RUN_ID)
        streaming = ScratchCellListener(run_id=_TEST_RUN_ID, streaming=True)
        for listener in (structured, streaming):
            _send(
                listener,
                ExecutionNotification(
                    "root", SCRATCH_CELL_ID, _TEST_RUN_ID, "planned"
                ),
            )
            if interruption is not None:
                _send(listener, interruption)
            _send(listener, completion)

        errors = [error] if error else []
        assert extract_result(structured) == CodeExecutionResult(
            success=not errors, errors=errors
        )
        awaitable = streaming.stream()
        assert [_parse_sse(event) async for event in awaitable] == [
            ("stderr", {"data": error + "\n"}) for error in errors
        ]
        assert _parse_sse(build_done_event(streaming)) == (
            "done",
            {"success": not errors, "output": self._EMPTY},
        )

    async def test_command_failure_preserves_earlier_cell_error(self) -> None:
        for streaming in (False, True):
            listener = ScratchCellListener(
                run_id=_TEST_RUN_ID, streaming=streaming
            )
            _send(
                listener,
                CellNotification(
                    cell_id=SCRATCH_CELL_ID,
                    output=CellOutput.errors(
                        [MarimoSyntaxError("Cell failed")]
                    ),
                    run_id=_TEST_RUN_ID,
                ),
                CompletedRunNotification(
                    run_id=_TEST_RUN_ID,
                    outcome="failed",
                    error="Command failed",
                ),
            )
            assert extract_result(listener).errors == [
                "Cell failed",
                "Command failed",
            ]
            if streaming:
                assert [
                    _parse_sse(event) async for event in listener.stream()
                ] == [("stderr", {"data": "Command failed\n"})]

    async def test_interrupt_after_cell_error_explains_failure_to_pair(
        self,
    ) -> None:
        for streaming in (True, False):
            listener = ScratchCellListener(
                run_id=_TEST_RUN_ID, streaming=streaming
            )
            _send(
                listener,
                ExecutionNotification(
                    "root", SCRATCH_CELL_ID, _TEST_RUN_ID, "planned"
                ),
                CellNotification(
                    cell_id=SCRATCH_CELL_ID,
                    execution_id="root",
                    run_id=_TEST_RUN_ID,
                    output=CellOutput.errors([MarimoInterruptionError()]),
                ),
                InterruptedNotification(run_id=_TEST_RUN_ID),
                _completed_run(),
            )
            if streaming:
                assert [
                    _parse_sse(event) async for event in listener.stream()
                ] == [("stderr", {"data": "Execution was interrupted\n"})]
            assert extract_result(listener).errors == [
                "This cell was interrupted and needs to be re-run"
            ]

    def test_interruption_after_child_error_preserves_both(self) -> None:
        listener = ScratchCellListener(run_id=_TEST_RUN_ID)
        _send(
            listener,
            CellNotification(
                cell_id=CellId_t("child"),
                output=CellOutput.errors(
                    [MarimoSyntaxError("Invalid syntax")]
                ),
                run_id=_TEST_RUN_ID,
            ),
            CompletedRunNotification(
                run_id=_TEST_RUN_ID, outcome="interrupted"
            ),
        )
        assert extract_result(listener).errors == [
            "cell 'child' raised MarimoSyntaxError: Invalid syntax",
            "Execution was interrupted",
        ]

    async def test_successful_command_requires_root_scratch_attempt(
        self,
    ) -> None:
        listener = ScratchCellListener(run_id=_TEST_RUN_ID, streaming=True)
        _send(
            listener,
            ExecutionNotification(
                "nested",
                SCRATCH_CELL_ID,
                _TEST_RUN_ID,
                "planned",
                caused_by="child",
            ),
            _completed_run(),
        )

        error = (
            "Scratchpad execution completed without reporting a scratch "
            "cell attempt. Check before retrying."
        )
        assert extract_result(listener) == CodeExecutionResult(
            success=False, errors=[error]
        )
        assert [_parse_sse(event) async for event in listener.stream()] == [
            ("stderr", {"data": error + "\n"})
        ]

    async def test_failure_before_submission_finishes_stream(self) -> None:
        listener = ScratchCellListener(run_id=_TEST_RUN_ID, streaming=True)
        listener.fail("Failed to submit execution")
        _send(listener, _completed_run())
        listener.fail("Later failure")

        assert extract_result(listener) == CodeExecutionResult(
            success=False, errors=["Failed to submit execution"]
        )
        with patch(
            "marimo._server.scratchpad.asyncio", wraps=asyncio
        ) as clock:
            assert [
                _parse_sse(event) async for event in listener.stream()
            ] == [("stderr", {"data": "Failed to submit execution\n"})]
            clock.sleep.assert_not_called()

    @pytest.mark.parametrize("streaming", [False, True])
    async def test_session_close_preserves_prior_diagnostics(
        self, streaming: bool
    ) -> None:
        listener = ScratchCellListener(
            run_id=_TEST_RUN_ID, streaming=streaming
        )
        session = MagicMock()
        session.connection_state.return_value = ConnectionState.CLOSED
        listener.on_attach(session, SessionEventBus())
        _send(
            listener,
            CellNotification(
                cell_id=CellId_t("child"),
                output=CellOutput.errors(
                    [MarimoSyntaxError("Invalid syntax")]
                ),
                console=CellOutput.stderr("Earlier stderr"),
                run_id=_TEST_RUN_ID,
            ),
        )
        listener.on_detach()

        warning = (
            "Session closed before execution finished. Check before retrying."
        )
        await listener.wait(timeout=0.01)
        assert extract_result(listener) == CodeExecutionResult(
            success=False,
            stderr=[] if streaming else ["Earlier stderr"],
            errors=[
                "cell 'child' raised MarimoSyntaxError: Invalid syntax",
                warning,
            ],
        )
        if streaming:
            assert [
                _parse_sse(event) async for event in listener.stream()
            ] == [
                ("stderr", {"data": "Earlier stderr"}),
                ("stderr", {"data": "\n" + warning + "\n"}),
            ]

    @pytest.mark.parametrize(
        ("error", "expected"),
        [
            (
                MarimoExceptionRaisedError("Bad value", "ValueError", None),
                "Bad value",
            ),
            (MarimoSyntaxError("Invalid syntax"), "Invalid syntax"),
            (
                MarimoInterruptionError(),
                "This cell was interrupted and needs to be re-run",
            ),
        ],
    )
    def test_scratch_error_survives_successful_command_outcome(
        self,
        error: MarimoExceptionRaisedError
        | MarimoSyntaxError
        | MarimoInterruptionError,
        expected: str,
    ) -> None:
        listener = ScratchCellListener(run_id=_TEST_RUN_ID)
        _send(
            listener,
            ExecutionNotification(
                "scratch", SCRATCH_CELL_ID, _TEST_RUN_ID, "planned"
            ),
            CellNotification(
                cell_id=SCRATCH_CELL_ID,
                output=CellOutput.errors([error]),
                run_id=_TEST_RUN_ID,
                execution_id="scratch",
            ),
            ExecutionNotification(
                "scratch", SCRATCH_CELL_ID, _TEST_RUN_ID, "completed"
            ),
            _completed_run(),
            CellNotification(
                cell_id=SCRATCH_CELL_ID,
                output=CellOutput(CellChannel.OUTPUT, "text/plain", "222"),
                run_id="editor-run",
                execution_id="editor",
            ),
        )

        assert extract_result(listener) == CodeExecutionResult(
            success=False,
            errors=[expected],
            output_mimetype="application/vnd.marimo+error",
        )
        assert _parse_sse(build_done_event(listener)) == (
            "done",
            {"success": False, "output": self._EMPTY},
        )

    async def test_ignores_other_run_completion(self) -> None:
        listener = ScratchCellListener(run_id=_TEST_RUN_ID)
        _send(listener, _completed_run("other-run-id"))

        await listener.wait(timeout=0.001)
        assert listener.timed_out
        assert listener.result is None

    async def test_structured_console_and_diagnostics_freeze_on_completion(
        self,
    ) -> None:
        listener = ScratchCellListener(run_id=_TEST_RUN_ID)
        child = CellId_t("child")
        _send(
            listener,
            ExecutionNotification(
                "scratch", SCRATCH_CELL_ID, _TEST_RUN_ID, "planned"
            ),
            CellNotification(
                cell_id=SCRATCH_CELL_ID,
                console=[
                    CellOutput.stdout("cleared stdout"),
                    CellOutput.stderr("scratch before"),
                ],
                run_id=_TEST_RUN_ID,
                execution_id="scratch",
            ),
            CellNotification(
                cell_id=SCRATCH_CELL_ID,
                console=[],
                run_id=_TEST_RUN_ID,
                execution_id="scratch",
            ),
            ExecutionNotification("child", child, _TEST_RUN_ID, "planned"),
            CellNotification(
                cell_id=child,
                output=CellOutput.errors(
                    [
                        MarimoAncestorStoppedError(
                            "Intentional mo.stop", SCRATCH_CELL_ID
                        ),
                    ]
                ),
                console=[
                    CellOutput.stderr("child stderr"),
                    CellOutput.stdout("child stdout"),
                ],
                run_id=_TEST_RUN_ID,
                execution_id="child",
            ),
            CellNotification(
                cell_id=SCRATCH_CELL_ID,
                console=CellOutput.stderr("unrelated scratch stderr"),
                run_id="editor-run",
                execution_id="editor",
            ),
            CellNotification(
                cell_id=child,
                console=CellOutput.stderr("unattributed child stderr"),
            ),
            CellNotification(
                cell_id=SCRATCH_CELL_ID,
                console=[
                    CellOutput.stdout("kept stdout"),
                    CellOutput.stderr("scratch after"),
                ],
                run_id=_TEST_RUN_ID,
                execution_id="scratch",
            ),
            _completed_run(),
            CellNotification(
                cell_id=SCRATCH_CELL_ID,
                output=CellOutput.errors([MarimoInterruptionError()]),
                console=[
                    CellOutput.stdout("late stdout"),
                    CellOutput.stderr("late stderr"),
                ],
                run_id=_TEST_RUN_ID,
                execution_id="scratch",
            ),
        )

        await listener.wait()
        assert extract_result(listener) == CodeExecutionResult(
            success=True,
            stdout=["kept stdout"],
            stderr=["scratch before", "child stderr", "scratch after"],
        )

    async def test_streams_only_owned_console_including_trailing_output(
        self,
    ) -> None:
        listener = ScratchCellListener(run_id=_TEST_RUN_ID, streaming=True)
        child = CellId_t("child")
        _send(
            listener,
            ExecutionNotification(
                "scratch", SCRATCH_CELL_ID, _TEST_RUN_ID, "planned"
            ),
            CellNotification(
                cell_id=SCRATCH_CELL_ID,
                console=CellOutput.stdout("scratch"),
                run_id=_TEST_RUN_ID,
                execution_id="scratch",
            ),
            ExecutionNotification("child", child, _TEST_RUN_ID, "planned"),
            CellNotification(
                cell_id=child,
                console=CellOutput.stderr("child stderr"),
                run_id=_TEST_RUN_ID,
                execution_id="child",
            ),
            CellNotification(
                cell_id=child,
                console=CellOutput.stderr("other run during execution"),
                run_id="other",
            ),
            _completed_run(),
            CellNotification(
                cell_id=SCRATCH_CELL_ID,
                console=CellOutput.stderr("editor's scratchpad"),
                run_id="editor-run",
                execution_id="editor",
            ),
            CellNotification(
                cell_id=SCRATCH_CELL_ID,
                console=CellOutput.stderr("unattributed scratch stderr"),
            ),
            CellNotification(
                cell_id=child,
                console=CellOutput.stdout("late child stdout"),
                run_id=_TEST_RUN_ID,
                execution_id="child",
            ),
        )

        assert [_parse_sse(event) async for event in listener.stream()] == [
            ("stdout", {"data": "scratch"}),
            ("stderr", {"data": "child stderr"}),
            ("stdout", {"data": "late child stdout"}),
        ]
        assert extract_result(listener) == CodeExecutionResult(success=True)

    async def test_stream_can_be_cancelled_before_completion(self) -> None:
        listener = ScratchCellListener(run_id=_TEST_RUN_ID, streaming=True)
        _send(
            listener,
            CellNotification(
                cell_id=SCRATCH_CELL_ID,
                console=CellOutput.stdout("partial"),
                run_id=_TEST_RUN_ID,
            ),
        )

        stream = listener.stream()
        assert _parse_sse(await anext(stream)) == (
            "stdout",
            {"data": "partial"},
        )
        pending = asyncio.create_task(anext(stream))
        await asyncio.sleep(0)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending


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
    @pytest.mark.parametrize("closed", [True, False])
    async def test_failure_before_submission_finishes_stream(
        self, closed: bool
    ) -> None:
        session = _FakeSession()
        session.supports_scratchpad_cancellation = closed
        state = ConnectionState.CLOSED if closed else ConnectionState.OPEN
        async with session.scratchpad_lock:

            async def collect() -> list[str]:
                async with execute_scratchpad(
                    session.as_session(), code="pass", caller="pair"
                ) as listener:
                    return [event async for event in listener.stream()] + [
                        build_done_event(listener)
                    ]

            task = asyncio.create_task(collect())
            await asyncio.sleep(0)
        with patch.object(session, "connection_state", return_value=state):
            events = await asyncio.wait_for(task, timeout=2)
        assert len(events) == 2
        assert ("Session closed" if closed else "Update marimo") in events[0]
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
    async def test_failed_submission_detaches_before_streaming(self) -> None:
        session = _FakeSession()
        with patch.object(session, "put_control_request", side_effect=OSError):
            async with execute_scratchpad(
                session.as_session(), code="pass", caller="pair"
            ) as listener:
                assert not session.attached
                assert not session.scratchpad_runs._runs
                assert "Could not submit" in await anext(listener.stream())

    @pytest.mark.asyncio
    async def test_waiting_cancellations_share_one_subscription(self) -> None:
        session = _FakeSession(auto_complete=False)
        for _ in range(5):
            async with execute_scratchpad(
                session.as_session(), code="pass", caller="sidebar"
            ) as listener:
                listener.timed_out = True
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
        ) as listener:
            session.start(session.run_id)
            listener.timed_out = True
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
            await listener.wait(timeout=0)
            clock.sleep.assert_not_called()
        assert not listener.timed_out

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
    async def test_cancelled_wait_interrupts_running_code(self) -> None:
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
        session.start(session.run_id)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0)
        assert session.interrupt_count == 1
        assert len(session.control_requests) == 1
        session.notify(_completed_run(session.run_id))
        assert not session.attached
        assert not session.scratchpad_runs._runs

    @pytest.mark.asyncio
    @pytest.mark.parametrize("caller", ["pair", "sidebar", "mcp"])
    @pytest.mark.parametrize("late", [True, False])
    async def test_cancel_racing_start(
        self, caller: Caller, late: bool
    ) -> None:
        session = _FakeSession(auto_complete=False)
        async with execute_scratchpad(
            session.as_session(), code="pass", caller=caller
        ) as listener:
            session.start("other")
            session.notify(_completed_run("other"))
            if not late:
                session.start(session.run_id)
            listener.timed_out = True
        assert session.control_requests[1:] == (
            [CancelRunCommand(run_id=session.run_id)] if late else []
        )
        assert not session.attached
        if caller == "mcp" and not late:
            assert not session.scratchpad_runs._runs
        if late:
            session.start(session.run_id)
        session.start(session.run_id)
        assert session.interrupt_count == 0
        await asyncio.sleep(0)
        assert session.interrupt_count == (0 if caller == "mcp" else 1)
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
        session = _FakeSession()
        session.emit(
            ExecutionNotification(
                "child-attempt", CellId_t("child-cell"), None, "planned"
            )
        )
        session.emit(
            CellNotification(
                cell_id=CellId_t("child-cell"),
                execution_id="child-attempt",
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
                execution_id="child-attempt",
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
