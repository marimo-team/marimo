# Copyright 2026 Marimo. All rights reserved.
"""Notebook commands and state updates from backend messages."""

from __future__ import annotations

from copy import deepcopy

import msgspec
import pytest
from dirty_equals import IsDatetime
from inline_snapshot import snapshot
from msgspec import UNSET
from msgspec.structs import replace

from marimo._core import backend as be, protocol
from marimo._core.document import Document, DocumentCell
from marimo._core.errors import (
    Conflict,
    Invalid,
    NoRuntime,
    NotFound,
    PreconditionFailed,
)
from marimo._core.executions import CellExecution, Executions
from marimo._core.host import Host
from marimo._core.notebook import Notebook
from marimo._core.protocol import (
    AttachmentMessage,
    CancelledOutcome,
    CellId,
    Console,
    ConsoleMedia,
    ConsoleMessage,
    ConsoleText,
    Custom,
    CustomMessage,
    Error,
    Execution,
    ExecutionFailedOutcome,
    ExecutionId,
    ExecutionMessage,
    ItemId,
    Media,
    NotebookId,
    Run,
    RunId,
    RunMessage,
    Runtime,
    RuntimeId,
    RuntimeMessage,
    SucceededOutcome,
)
from marimo._core.stream import RoutedEvent, Stream, event_name
from tests._core.conftest import (
    Clock,
    ScriptedBackend,
    finish,
    fold,
    host_at,
    names,
    plan,
    project,
    record,
    request_ids,
    retained_execution,
    runtime_id_of,
)


def published(
    notebook: Notebook,
) -> tuple[protocol.Document, list[protocol.Cell]]:
    """The document and cell records the notebook publishes."""
    events = notebook._snapshot()
    (document,) = [
        e.event.data.document
        for e in events
        if isinstance(e.event, protocol.DocumentEvent)
    ]
    cells = [
        e.event.data.cell
        for e in events
        if isinstance(e.event, protocol.CellEvent)
    ]
    return document, cells


def ended(outcome: protocol.RuntimeOutcome) -> protocol.RuntimeEnded:
    return protocol.RuntimeEnded(ended_at=IsDatetime(), outcome=outcome)


def running(notebook: Notebook, backend: ScriptedBackend) -> Runtime:
    notebook.start(request_id="req-start")
    notebook.observe(
        be.Running(runtime_id_of(notebook), marimo_version="0.25.0")
    )
    backend.calls.clear()
    assert notebook.runtime is not None
    return notebook.runtime


def scratch(notebook: Notebook, run_id: str = "run-1") -> Run:
    run = notebook.run("3 * 3", request_id=run_id, request=None).unwrap()
    notebook.observe(
        be.Planned(
            run.id,
            (be.PlannedExecution(ExecutionId("e1"), None, "9f"),),
        )
    )
    notebook.observe(be.Started(ExecutionId("e1")))
    return run


class TestStart:
    def test_runtime_cannot_change_without_an_event(
        self, notebook: Notebook, host: Host, backend: ScriptedBackend
    ) -> None:
        runtime, _ = notebook.start()
        with pytest.raises(AttributeError):
            runtime.state = protocol.RuntimeReady()
        with pytest.raises(AttributeError):
            notebook.runtime = replace(runtime, state=protocol.RuntimeReady())
        with pytest.raises(Conflict, match="starting"):
            notebook.run("1", request_id="too-early", request=None).unwrap()

        for events in (
            host.events(notebook_id=notebook.id),
            host.events(host._stream.cursor_at(0), notebook_id=notebook.id),
        ):
            assert [
                event.event.data.runtime
                for event in events
                if isinstance(event.event.data, RuntimeMessage)
            ] == [runtime]
        assert backend.calls == [("start", runtime.id)]

    def test_starts_a_runtime_and_asks_the_backend(
        self,
        notebook: Notebook,
        backend: ScriptedBackend,
        log: list[RoutedEvent],
    ) -> None:
        runtime, created = notebook.start(request_id="req-1")

        assert created
        assert runtime.state == protocol.RuntimeStarting(message=None)
        assert backend.calls == [("start", runtime.id)]
        assert names(log) == ["runtime"]
        assert request_ids(log) == ["req-1"]

    def test_returns_an_existing_runtime_without_starting(
        self,
        notebook: Notebook,
        backend: ScriptedBackend,
        log: list[RoutedEvent],
    ) -> None:
        first, _ = notebook.start()
        again, created = notebook.start()

        assert not created
        assert again == first
        assert backend.calls == [("start", first.id)]
        assert names(log) == ["runtime"]

    def test_request_follows_the_runtime_until_it_settles(
        self, notebook: Notebook, log: list[RoutedEvent]
    ) -> None:
        notebook.start(request_id="req-1")
        notebook.observe(
            be.Starting(runtime_id_of(notebook), "Preparing the environment")
        )
        notebook.observe(
            be.Running(runtime_id_of(notebook), marimo_version="0.25.0")
        )
        notebook.attach()

        assert names(log) == ["runtime", "runtime", "runtime", "attachment"]
        assert request_ids(log) == ["req-1", "req-1", "req-1", UNSET]
        assert notebook.runtime is not None
        assert notebook.runtime.state == protocol.RuntimeReady()
        assert notebook.runtime.marimo_version == "0.25.0"

    def test_a_kernel_that_never_comes_up_fails(
        self, notebook: Notebook, log: list[RoutedEvent]
    ) -> None:
        notebook.start(request_id="req-1")
        notebook.observe(
            be.Exited(runtime_id_of(notebook), "No such environment")
        )

        assert notebook.runtime is not None
        assert notebook.runtime.state == ended(
            protocol.RuntimeFailedOutcome(message="No such environment")
        )
        assert request_ids(log) == ["req-1", "req-1"]

    def test_replaces_a_runtime_that_ended(
        self,
        notebook: Notebook,
        backend: ScriptedBackend,
        log: list[RoutedEvent],
    ) -> None:
        before, _ = notebook.start()
        notebook.observe(be.Exited(before.id, "boom"))
        log.clear()

        runtime, created = notebook.start(request_id="again")

        assert created
        assert runtime.id != before.id
        assert backend.calls == [("start", before.id), ("start", runtime.id)]
        assert names(log) == ["runtime.removed", "runtime"]
        assert request_ids(log) == ["again", "again"]


class TestStop:
    def test_stop_cancels_a_pending_restart(
        self,
        notebook: Notebook,
        backend: ScriptedBackend,
        log: list[RoutedEvent],
    ) -> None:
        runtime = running(notebook, backend)
        notebook.restart(request_id="restart").unwrap()
        notebook.stop(request_id="stop").unwrap()
        log.clear()

        notebook.observe(be.Exited(runtime.id))

        assert notebook.runtime is not None
        assert notebook.runtime.id == runtime.id
        assert notebook.runtime.state == ended(
            protocol.RuntimeStoppedOutcome()
        )
        assert backend.calls == [("stop", runtime.id)]
        assert names(log) == ["runtime"]
        assert request_ids(log) == ["stop"]

    def test_needs_a_runtime(self, notebook: Notebook) -> None:
        with pytest.raises(NoRuntime):
            notebook.stop().unwrap()

    def test_stops_then_ends_once_the_kernel_is_gone(
        self,
        notebook: Notebook,
        backend: ScriptedBackend,
        log: list[RoutedEvent],
    ) -> None:
        running(notebook, backend)
        log.clear()

        runtime = notebook.stop(request_id="req-stop").unwrap()
        assert runtime.state == protocol.RuntimeStopping()
        assert backend.calls == [("stop", runtime.id)]

        notebook.observe(be.Exited(runtime_id_of(notebook), "Stopped"))
        assert notebook.runtime is not None
        assert notebook.runtime.state == ended(
            protocol.RuntimeStoppedOutcome()
        )
        assert notebook.live_runtime is None
        assert names(log) == ["runtime", "runtime"]
        assert request_ids(log) == ["req-stop", "req-stop"]

    def test_ends_runs_in_flight_and_retains_results(
        self,
        host: Host,
        notebook: Notebook,
        backend: ScriptedBackend,
        log: list[RoutedEvent],
    ) -> None:
        running(notebook, backend)
        run = scratch(notebook)
        notebook.observe(be.Produced(console("o1", "e1", "hi\n")))
        log.clear()

        notebook.stop().unwrap()
        notebook.observe(be.Exited(runtime_id_of(notebook)))

        assert names(log) == [
            "runtime",
            "execution",
            "run",
            "runtime",
        ]
        interrupted = log[1].event.data
        assert isinstance(interrupted, ExecutionMessage)
        assert isinstance(
            interrupted.execution.state, protocol.ExecutionCompleted
        )
        assert isinstance(
            interrupted.execution.state.outcome, CancelledOutcome
        )
        assert names(host.events(notebook_id=notebook.id)) == [
            "notebook",
            "document",
            "runtime",
            "run",
            "execution",
            "console",
            "ready",
        ]

    def test_a_runtime_that_ended_cannot_be_stopped(
        self,
        notebook: Notebook,
        backend: ScriptedBackend,
        log: list[RoutedEvent],
    ) -> None:
        notebook.start()
        notebook.observe(be.Exited(runtime_id_of(notebook), "boom"))
        backend.calls.clear()
        log.clear()

        with pytest.raises(NoRuntime):
            notebook.stop().unwrap()

        assert backend.calls == []
        assert log == []

    def test_keeps_completed_results_when_stopped(
        self,
        host: Host,
        notebook: Notebook,
        backend: ScriptedBackend,
        log: list[RoutedEvent],
    ) -> None:
        running(notebook, backend)
        run = scratch(notebook)
        notebook.observe(be.Produced(console("o1", "e1", "x")))
        notebook.observe(be.Completed(ExecutionId("e1"), SucceededOutcome()))
        notebook.observe(be.Done(run.id, "succeeded"))
        log.clear()

        notebook.stop(request_id="stop").unwrap()
        notebook.observe(be.Exited(runtime_id_of(notebook)))

        assert names(log) == ["runtime", "runtime"]
        assert request_ids(log) == ["stop", "stop"]
        assert names(host.events(notebook_id=notebook.id)) == [
            "notebook",
            "document",
            "runtime",
            "run",
            "execution",
            "console",
            "ready",
        ]


class TestRestart:
    def test_only_a_ready_runtime_restarts(self, notebook: Notebook) -> None:
        with pytest.raises(NoRuntime):
            notebook.restart().unwrap()
        notebook.start()
        with pytest.raises(Conflict):
            notebook.restart().unwrap()

    def test_replaces_the_runtime_and_keeps_old_results(
        self,
        notebook: Notebook,
        backend: ScriptedBackend,
        log: list[RoutedEvent],
    ) -> None:
        before = running(notebook, backend)
        run = scratch(notebook)
        backend.calls.clear()
        log.clear()

        response = notebook.restart(request_id="req-restart").unwrap()
        assert response.id != before.id
        assert response.state == protocol.RuntimeStarting(message=None)
        assert notebook.runtime is not None
        assert notebook.runtime.id == before.id
        assert notebook.runtime.state == protocol.RuntimeStopping()
        assert backend.calls == [("stop", before.id)]
        notebook.observe(be.Exited(before.id))
        assert notebook.runtime is not None
        assert notebook.runtime.id == response.id
        assert backend.calls == [
            ("stop", before.id),
            ("forget", run.id),
            ("start", notebook.runtime.id),
        ]
        notebook.observe(
            be.Running(runtime_id_of(notebook), marimo_version="0.25.0")
        )

        after = notebook.runtime
        assert after is not None
        assert after.id != before.id
        assert after.state == protocol.RuntimeReady()
        assert after.created_at >= before.created_at
        assert names(log) == [
            "runtime",
            "execution",
            "run",
            "runtime",
            "runtime.removed",
            "runtime",
            "runtime",
        ]
        execution = log[1].event.data
        assert isinstance(execution, ExecutionMessage)
        assert execution.execution.runtime_id == before.id
        assert request_ids(log)[0] == "req-restart"
        assert request_ids(log)[-1] == "req-restart"

    def test_a_late_exit_from_the_old_kernel_leaves_the_replacement(
        self, notebook: Notebook, backend: ScriptedBackend
    ) -> None:
        before = running(notebook, backend)
        replacement = notebook.restart().unwrap()
        notebook.observe(be.Exited(before.id))

        notebook.observe(be.Exited(before.id))

        assert notebook.runtime is not None
        assert notebook.runtime.id == replacement.id
        assert notebook.runtime.state == protocol.RuntimeStarting(message=None)
        assert backend.calls == [
            ("stop", before.id),
            ("start", replacement.id),
        ]


class TestAdoption:
    def test_a_kernel_someone_else_started_is_published(
        self,
        notebook: Notebook,
        backend: ScriptedBackend,
        log: list[RoutedEvent],
    ) -> None:
        adopted = notebook.adopt(lambda _: None)
        notebook.observe(
            be.Starting(runtime_id_of(notebook), "Starting the kernel")
        )
        notebook.observe(
            be.Running(runtime_id_of(notebook), marimo_version="0.25.0")
        )

        assert adopted.state == protocol.RuntimeStarting(message=None)
        assert backend.calls == []
        assert notebook.runtime is not None
        assert notebook.runtime.id == adopted.id
        assert notebook.runtime.state == protocol.RuntimeReady()
        assert names(log) == ["runtime", "runtime", "runtime"]
        assert request_ids(log) == [UNSET, UNSET, UNSET]

    def test_reports_about_other_kernels_change_nothing(
        self,
        notebook: Notebook,
        backend: ScriptedBackend,
        log: list[RoutedEvent],
    ) -> None:
        stranger = RuntimeId("rt-stranger")
        notebook.observe(be.Running(stranger, marimo_version="0.25.0"))
        assert notebook.runtime is None

        runtime = running(notebook, backend)
        log.clear()
        notebook.observe(be.Starting(stranger, "Starting the kernel"))
        notebook.observe(be.Exited(stranger, "gone"))

        assert notebook.runtime == runtime
        assert log == []

    def test_only_a_runtime_that_ended_can_be_replaced(
        self, notebook: Notebook
    ) -> None:
        notebook.start()
        with pytest.raises(Conflict, match="starting"):
            notebook.adopt(lambda _: None)
        notebook.observe(be.Running(runtime_id_of(notebook)))
        with pytest.raises(Conflict, match="ready"):
            notebook.adopt(lambda _: None)

    def test_external_relaunch_recovers_a_failed_runtime(
        self, notebook: Notebook, backend: ScriptedBackend, host: Host
    ) -> None:
        before = running(notebook, backend)
        scratch(notebook)
        notebook.observe(be.Exited(runtime_id_of(notebook), "Kernel exited"))
        backend.calls.clear()

        notebook.adopt(lambda _: None)
        notebook.observe(be.Running(runtime_id_of(notebook), "0.26.0"))

        assert notebook.runtime is not None
        assert notebook.runtime.id != before.id
        assert notebook.runtime.marimo_version == "0.26.0"
        assert names(host.events(notebook_id=notebook.id)) == [
            "notebook",
            "document",
            "runtime",
            "run",
            "execution",
            "ready",
        ]
        assert backend.calls == []
        run = notebook.run(
            "1", request_id="after-relaunch", request=None
        ).unwrap()
        assert backend.calls == [("run", run.id, "1")]

    def test_a_kernel_that_dies_on_its_own_fails_and_keeps_results(
        self,
        host: Host,
        notebook: Notebook,
        backend: ScriptedBackend,
        log: list[RoutedEvent],
    ) -> None:
        running(notebook, backend)
        run = scratch(notebook)
        log.clear()

        notebook.observe(be.Exited(runtime_id_of(notebook), "killed"))

        assert notebook.runtime is not None
        assert notebook.runtime.state == ended(
            protocol.RuntimeFailedOutcome(message="killed")
        )
        assert names(log) == ["execution", "run", "runtime"]
        [run] = [
            event.event.data.run
            for event in host.events(notebook_id=notebook.id)
            if isinstance(event.event.data, RunMessage)
        ]
        assert isinstance(run.state, protocol.RunCompleted)
        assert run.state.outcome == protocol.RunFailedOutcome(message="killed")

    def test_subscriber_sees_the_ended_runtime_when_a_scratch_run_fails(
        self, host: Host, notebook: Notebook, backend: ScriptedBackend
    ) -> None:
        runtime = running(notebook, backend)
        run = notebook.run("1", request_id="queued", request=None).unwrap()
        observed: list[tuple[protocol.RunOutcome, Runtime | None]] = []

        def on_run(event: RoutedEvent) -> None:
            if isinstance(event.event, protocol.RunEvent):
                state = event.event.data.run.state
                if isinstance(state, protocol.RunCompleted):
                    observed.append((state.outcome, notebook.live_runtime))

        host.subscribe(on_run, notebook_id=notebook.id, run_id=run.id)
        notebook.observe(be.Exited(runtime.id))

        assert observed == [
            (protocol.RunFailedOutcome(message="The kernel exited."), None)
        ]


def console(
    item_id: str, execution_id: str, text: str, seq: int = 0
) -> Console:
    return Console(
        id=ItemId(item_id),
        execution_id=ExecutionId(execution_id),
        seq=seq,
        content=ConsoleText(stream="stdout", text=text),
    )


def value(data: str) -> Media:
    return Media(mimetype="text/html", data=data)


class TestRun:
    def test_run_filter_preserves_output_ownership_and_replay(
        self, host: Host, notebook: Notebook, backend: ScriptedBackend
    ) -> None:
        running(notebook, backend)
        run = scratch(notebook)
        notebook.observe(be.Completed(ExecutionId("e1"), SucceededOutcome()))
        notebook.observe(be.Done(run.id, "succeeded"))
        cursor = host.events()[-1].event.id
        live: list[RoutedEvent] = []
        unsubscribe = host.subscribe(
            live.append, notebook_id=notebook.id, run_id=run.id
        )

        notebook.run("2", request_id="next", request=None).unwrap()
        notebook.attach()
        # Completed scratch outputs live in the host history; late reports
        # cannot recreate notebook state.
        notebook.observe(be.Produced(console("late", "e1", "background")))
        assert live == []
        assert names(
            host.events(cursor, notebook_id=notebook.id, run_id=run.id)
        ) == ["ready"]
        assert names(host.events(notebook_id=notebook.id, run_id=run.id)) == [
            "run",
            "execution",
            "ready",
        ]
        host.remove_notebook(notebook.id)
        assert names(live) == ["execution.removed", "run.removed"]
        unsubscribe()

    def test_needs_a_running_runtime(self, notebook: Notebook) -> None:
        with pytest.raises(NoRuntime):
            notebook.run("1", request_id="r", request=None).unwrap()
        notebook.start()
        with pytest.raises(Conflict, match="starting"):
            notebook.run("1", request_id="r", request=None).unwrap()

    def test_a_scratch_run_from_queued_to_completed(
        self,
        host: Host,
        notebook: Notebook,
        backend: ScriptedBackend,
        log: list[RoutedEvent],
    ) -> None:
        running(notebook, backend)
        log.clear()
        key = "7c1e9a3f"

        run = notebook.run("3 * 3", request_id=key, request=None).unwrap()
        assert run.state == protocol.RunQueued()

        notebook.observe(
            be.Planned(
                run.id,
                (be.PlannedExecution(ExecutionId("e7"), None, "9f"),),
            )
        )
        notebook.observe(be.Started(ExecutionId("e7")))
        notebook.observe(be.Displayed(ExecutionId("e7"), value("working")))
        notebook.observe(be.Produced(console("o3", "e7", "2\n")))
        notebook.observe(
            be.Displayed(ExecutionId("e7"), value("working<pre>9</pre>"))
        )
        notebook.observe(be.Completed(ExecutionId("e7"), SucceededOutcome()))
        notebook.observe(be.Done(run.id, "succeeded"))

        assert notebook.runtime is not None
        assert backend.calls == [("run", run.id, "3 * 3"), ("forget", run.id)]
        assert names(log) == [
            "run",
            "execution",
            "run",
            "execution",
            "output",
            "console",
            "output",
            "execution",
            "run",
        ]
        assert set(request_ids(log)) == {key}
        runs = [
            data.run
            for event in log
            if isinstance(data := event.event.data, RunMessage)
        ]
        executions = [
            data.execution
            for event in log
            if isinstance(data := event.event.data, ExecutionMessage)
        ]
        consoles = [
            data.console
            for event in log
            if isinstance(data := event.event.data, ConsoleMessage)
        ]
        assert [type(run.state) for run in runs] == [
            protocol.RunQueued,
            protocol.RunRunning,
            protocol.RunCompleted,
        ]
        assert [e.state for e in executions] == [
            protocol.ExecutionQueued(),
            protocol.ExecutionRunning(started_at=IsDatetime()),
            protocol.ExecutionCompleted(
                started_at=IsDatetime(),
                completed_at=IsDatetime(),
                outcome=SucceededOutcome(),
                depends_on={},
            ),
        ]
        # The output changes on its own item, so the execution is not resent.
        outputs = [
            data.output.media
            for event in log
            if isinstance(data := event.event.data, protocol.OutputMessage)
        ]
        assert outputs == [value("working"), value("working<pre>9</pre>")]
        retained = [
            event.event.data
            for event in host.events(notebook_id=notebook.id)
            if isinstance(
                event.event,
                (
                    protocol.RunEvent,
                    protocol.ExecutionEvent,
                    protocol.ConsoleEvent,
                ),
            )
        ]
        assert retained == [
            RunMessage(run=runs[-1]),
            ExecutionMessage(execution=executions[-1]),
            *(ConsoleMessage(console=item) for item in consoles),
        ]
        assert [runs[-1], executions[-1], *consoles] == snapshot(
            [
                Run(
                    origin=protocol.RunCodeOrigin(code="3 * 3"),
                    created_at=IsDatetime(),
                    id=run.id,
                    notebook_id=NotebookId("n1"),
                    runtime_id=runtime_id_of(notebook),
                    state=protocol.RunCompleted(
                        started_at=IsDatetime(),
                        completed_at=IsDatetime(),
                        outcome=protocol.SucceededOutcome(),
                    ),
                ),
                Execution(
                    caused_by_id=None,
                    cell_id=None,
                    code_fingerprint="9f",
                    id=ExecutionId("e7"),
                    run_id=run.id,
                    runtime_id=notebook.runtime.id,
                    created_at=IsDatetime(),
                    state=protocol.ExecutionCompleted(
                        started_at=IsDatetime(),
                        completed_at=IsDatetime(),
                        outcome=SucceededOutcome(),
                        depends_on={},
                    ),
                ),
                Console(
                    execution_id=ExecutionId("e7"),
                    id=ItemId("o3"),
                    seq=0,
                    content=ConsoleText(stream="stdout", text="2\n"),
                ),
            ]
        )

    def test_request_keys_do_not_identify_runs(
        self, notebook: Notebook, backend: ScriptedBackend
    ) -> None:
        running(notebook, backend)
        first = notebook.run("1", request_id="same", request=None).unwrap()
        second = notebook.run("1", request_id="same", request=None).unwrap()
        assert second.id != first.id
        notebook.observe(be.Done(first.id, "succeeded"))
        third = notebook.run("2", request_id="same", request=None).unwrap()
        assert third.id not in (first.id, second.id)
        # A completed run with no executions is released at once.
        assert backend.calls == [
            ("run", first.id, "1"),
            ("run", second.id, "1"),
            ("forget", first.id),
            ("run", third.id, "2"),
        ]

    def test_runs_queue_in_acceptance_order(
        self,
        notebook: Notebook,
        backend: ScriptedBackend,
        log: list[RoutedEvent],
    ) -> None:
        running(notebook, backend)
        log.clear()
        first = notebook.run("1", request_id="first", request=None).unwrap()
        second = notebook.run("2", request_id="second", request=None).unwrap()

        assert second.id != first.id
        assert first.state == second.state == protocol.RunQueued()
        assert backend.calls == [
            ("run", first.id, "1"),
            ("run", second.id, "2"),
        ]

        notebook.observe(be.Done(first.id, "succeeded"))
        assert notebook.executions.run(second.id) == second
        notebook.observe(be.Done(second.id, "succeeded"))

        runs = [
            event.event.data.run
            for event in log
            if isinstance(event.event.data, RunMessage)
        ]
        assert [(run.id, type(run.state)) for run in runs] == [
            (first.id, protocol.RunQueued),
            (second.id, protocol.RunQueued),
            (first.id, protocol.RunCompleted),
            (second.id, protocol.RunCompleted),
        ]
        assert runs[2].state == protocol.RunCompleted(
            started_at=None,
            completed_at=IsDatetime(),
            outcome=protocol.SucceededOutcome(),
        )
        assert request_ids(log) == ["first", "second", "first", "second"]

    def test_an_item_replaces_itself_by_id(
        self, host: Host, notebook: Notebook, backend: ScriptedBackend
    ) -> None:
        running(notebook, backend)
        run = scratch(notebook)
        notebook.observe(be.Produced(console("o1", "e1", "0\n")))
        notebook.observe(be.Produced(console("o1", "e1", "0\n1\n")))
        items = [
            event.event.data.console
            for event in host.events(notebook_id=notebook.id)
            if isinstance(event.event.data, ConsoleMessage)
        ]
        assert len(items) == 1
        assert isinstance(items[0], Console)
        assert items[0].content == ConsoleText(stream="stdout", text="0\n1\n")

    def test_messages_about_unknown_runs_are_ignored(
        self,
        notebook: Notebook,
        backend: ScriptedBackend,
        log: list[RoutedEvent],
    ) -> None:
        running(notebook, backend)
        log.clear()
        notebook.observe(
            be.Planned(
                RunId("ghost"),
                (be.PlannedExecution(ExecutionId("e9"), None, "x"),),
            )
        )
        notebook.observe(be.Started(ExecutionId("e9")))
        notebook.observe(be.Produced(console("o9", "e9", "boo")))
        notebook.observe(be.Done(RunId("ghost"), "succeeded"))
        assert log == []


class TestRunCompletion:
    def test_later_work_gets_its_own_run(
        self,
        notebook: Notebook,
        backend: ScriptedBackend,
        log: list[RoutedEvent],
    ) -> None:
        running(notebook, backend)
        original = scratch(notebook)
        notebook.observe(be.Completed(ExecutionId("e1"), SucceededOutcome()))
        notebook.observe(be.Done(original.id, "succeeded"))
        log.clear()
        notebook.observe(
            be.Scheduled(RunId("later"), protocol.RunRuntimeOrigin())
        )
        notebook.observe(be.Done(RunId("later"), "succeeded"))
        assert request_ids(log) == [UNSET, UNSET]
        assert all(event.run_id == "later" for event in log)
        final = next(
            event.event.data
            for event in reversed(log)
            if isinstance(event.event.data, RunMessage)
        )
        assert isinstance(final, RunMessage)
        assert notebook.executions.run(original.id) is None

    @pytest.mark.parametrize(
        ("ending", "outcome"),
        [
            ("failed", protocol.RunFailedOutcome(message=None)),
            ("cancelled", protocol.CancelledOutcome()),
        ],
    )
    def test_can_end_before_any_execution(
        self,
        notebook: Notebook,
        backend: ScriptedBackend,
        log: list[RoutedEvent],
        ending: be.RunEnding,
        outcome: protocol.RunOutcome,
    ) -> None:
        running(notebook, backend)
        run = notebook.run(
            "pass", request_id="never-started", request=None
        ).unwrap()
        assert run.state == protocol.RunQueued()
        notebook.observe(be.Done(run.id, ending))
        final = next(
            event.event.data
            for event in reversed(log)
            if isinstance(event.event.data, RunMessage)
        )
        assert isinstance(final, RunMessage)
        assert final.run.state == protocol.RunCompleted(
            started_at=None, completed_at=IsDatetime(), outcome=outcome
        )

    @pytest.mark.parametrize(
        ("ending", "outcome"),
        [
            ("failed", protocol.RunFailedOutcome(message=None)),
            ("cancelled", protocol.CancelledOutcome()),
        ],
    )
    def test_downstream_work_outlives_the_root_execution(
        self,
        notebook: Notebook,
        backend: ScriptedBackend,
        log: list[RoutedEvent],
        ending: be.RunEnding,
        outcome: protocol.RunOutcome,
    ) -> None:
        running(notebook, backend)
        run = scratch(notebook)
        with pytest.raises(ValueError, match="unfinished"):
            notebook.observe(be.Done(run.id, "succeeded"))
        notebook.observe(be.Completed(ExecutionId("e1"), SucceededOutcome()))
        notebook.observe(
            be.Planned(
                run.id,
                (
                    be.PlannedExecution(
                        ExecutionId("child"),
                        "cell",
                        "hash",
                        ExecutionId("e1"),
                    ),
                ),
            )
        )
        notebook.observe(be.Started(ExecutionId("child")))
        notebook.observe(
            be.Completed(
                ExecutionId("child"),
                ExecutionFailedOutcome(
                    Error(
                        kind="exception",
                        message="boom",
                        name="RuntimeError",
                        traceback=None,
                        source="marimo",
                        severity="error",
                        range=None,
                        related=(),
                    )
                ),
            )
        )
        # Even an empty execution queue is not an authoritative end to scheduling.
        current = notebook.executions.run(run.id)
        assert current is not None
        assert isinstance(current.state, protocol.RunRunning)
        with pytest.raises(ValueError, match="successful"):
            notebook.observe(be.Done(run.id, "succeeded"))
        notebook.observe(be.Done(run.id, ending))
        final = next(
            event.event.data
            for event in reversed(log)
            if isinstance(event.event.data, RunMessage)
        )
        assert isinstance(final, RunMessage)
        assert isinstance(final.run.state, protocol.RunCompleted)
        assert final.run.state.outcome == outcome
        log.clear()
        # Released scratch records cannot reopen or acquire more output.
        notebook.observe(be.Started(ExecutionId("e1")))
        notebook.observe(be.Displayed(ExecutionId("e1"), value("changed")))
        notebook.observe(be.Done(run.id, "succeeded"))
        notebook.observe(
            be.Planned(
                run.id,
                (
                    be.PlannedExecution(
                        ExecutionId("late"), "late-cell", "hash"
                    ),
                ),
            )
        )
        assert log == []
        notebook.observe(
            be.Produced(console("late-output", "e1", "still owned"))
        )
        assert log == []


class TestInterrupt:
    def test_asks_the_backend_and_returns_the_runtime(
        self, notebook: Notebook, backend: ScriptedBackend
    ) -> None:
        runtime = running(notebook, backend)
        scratch(notebook)
        backend.calls.clear()

        assert notebook.interrupt().unwrap() == runtime

        assert backend.calls == [("interrupt",)]
        assert notebook.runtime == runtime

    def test_an_idle_runtime_accepts_it(
        self, notebook: Notebook, backend: ScriptedBackend
    ) -> None:
        runtime = running(notebook, backend)

        assert notebook.interrupt().unwrap() == runtime

        assert backend.calls == [("interrupt",)]

    def test_needs_a_running_runtime(
        self, notebook: Notebook, backend: ScriptedBackend
    ) -> None:
        with pytest.raises(NoRuntime):
            notebook.interrupt().unwrap()
        notebook.start()
        with pytest.raises(Conflict, match="starting"):
            notebook.interrupt().unwrap()
        assert ("interrupt",) not in backend.calls


class TestCancel:
    def test_asks_the_backend_while_in_progress(
        self, notebook: Notebook, backend: ScriptedBackend
    ) -> None:
        running(notebook, backend)
        run = scratch(notebook)
        backend.calls.clear()

        notebook.cancel(run.id)

        assert backend.calls == [("cancel", run.id)]

    def test_refuses_unknown_and_finished_runs(
        self, notebook: Notebook, backend: ScriptedBackend
    ) -> None:
        running(notebook, backend)
        with pytest.raises(NotFound):
            notebook.cancel("nope")
        run = scratch(notebook)
        notebook.observe(be.Completed(ExecutionId("e1"), SucceededOutcome()))
        notebook.observe(be.Done(run.id, "succeeded"))
        with pytest.raises(NotFound):
            notebook.cancel(run.id)


class TestCellResults:
    @pytest.mark.parametrize("same_run", [False, True])
    def test_the_previous_cell_execution_retires_at_completion(
        self,
        notebook: Notebook,
        backend: ScriptedBackend,
        log: list[RoutedEvent],
        same_run: bool,
    ) -> None:
        running(notebook, backend)
        first = notebook.run("pass", request_id="first", request=None).unwrap()
        old, new = ExecutionId("old"), ExecutionId("new")
        notebook.observe(
            be.Planned(first.id, (be.PlannedExecution(old, "cell", "h1"),))
        )
        notebook.observe(be.Started(old))
        failed = ExecutionFailedOutcome(
            Error(
                kind="exception",
                name="ValueError",
                message="first attempt",
                traceback=None,
                source="marimo",
                severity="error",
                range=None,
                related=(),
            )
        )
        notebook.observe(be.Completed(old, failed))
        item = Console(
            id=ItemId("o1"),
            execution_id=old,
            seq=0,
            content=ConsoleText(stream="stdout", text="old output"),
        )
        notebook.observe(be.Produced(item))
        if same_run:
            second = first
        else:
            notebook.observe(be.Done(first.id, "failed"))
            second = notebook.run(
                "pass", request_id="second", request=None
            ).unwrap()
        log.clear()
        notebook.observe(
            be.Planned(second.id, (be.PlannedExecution(new, "cell", "h2"),))
        )
        assert names(log) == ["execution"]
        visible = [
            event.event.data.execution.id
            for event in notebook._snapshot()
            if isinstance(event.event.data, ExecutionMessage)
        ]
        assert visible == [old, new]
        log.clear()
        notebook.observe(be.Completed(new, SucceededOutcome()))
        assert names(log) == [
            "execution",
            "execution.removed",
            *([] if same_run else ["run.removed"]),
        ]
        if same_run:
            with pytest.raises(ValueError, match="successful run"):
                notebook.observe(be.Done(second.id, "succeeded"))
        notebook.observe(
            be.Done(second.id, "failed" if same_run else "succeeded")
        )
        assert not any(r.retired for r in notebook.executions._runs.values())
        log.clear()
        notebook.observe(be.Produced(item))
        assert not log

    def test_a_new_attempt_cannot_replace_unfinished_work(
        self, notebook: Notebook, backend: ScriptedBackend
    ) -> None:
        running(notebook, backend)
        run = notebook.run("pass", request_id="first", request=None).unwrap()
        notebook.observe(
            be.Planned(
                run.id,
                (be.PlannedExecution(ExecutionId("old"), "cell", "h1"),),
            )
        )
        with pytest.raises(ValueError, match="unfinished cell execution"):
            notebook.observe(
                be.Planned(
                    run.id,
                    (be.PlannedExecution(ExecutionId("new"), "cell", "h2"),),
                )
            )


class TestAttachments:
    def test_api_clients_attach_and_detach(
        self, notebook: Notebook, log: list[RoutedEvent]
    ) -> None:
        att = notebook.attach()
        notebook.detach(att.id)
        notebook.detach(att.id)

        assert att.kind == "client"
        assert att.notebook_id == "n1"
        assert names(log) == ["attachment", "attachment.removed"]

    def test_one_identity_attaches_separately(
        self, notebook: Notebook, log: list[RoutedEvent]
    ) -> None:
        first = notebook.attach(identity="k1", kind="agent", name="Codex")
        second = notebook.attach(identity="k1", kind="agent", name="Codex")

        assert first.id != second.id
        assert first.identity == second.identity == "k1"
        assert names(log) == ["attachment", "attachment"]
        assert _attachment_ids(notebook) == {first.id, second.id}

    def test_detach_leaves_other_attachments_with_the_identity(
        self, notebook: Notebook, log: list[RoutedEvent]
    ) -> None:
        first = notebook.attach(identity="k1")
        second = notebook.attach(identity="k1")
        log.clear()

        notebook.detach(first.id)

        assert names(log) == ["attachment.removed"]
        assert _attachment_ids(notebook) == {second.id}

    def test_attach_without_an_identity_sends_it_as_null(
        self, notebook: Notebook, log: list[RoutedEvent]
    ) -> None:
        att = notebook.attach()

        assert att.identity is None
        wire = msgspec.json.decode(msgspec.json.encode(log[0].event.data))
        assert wire["attachment"]["identity"] is None


class TestEmit:
    def test_emit_publishes_a_custom_event_on_the_notebook_stream(
        self, notebook: Notebook, log: list[RoutedEvent]
    ) -> None:
        custom = notebook.emit("marimo.test", {"hello": 1}, request_id="req-1")

        assert custom == Custom(type="marimo.test", data={"hello": 1})
        assert names(log) == ["custom"]
        assert log[0].notebook_id == notebook.id
        published = log[0].event.data
        assert isinstance(published, CustomMessage)
        assert published.custom == custom
        assert published.request_id == "req-1"
        assert published.time is not UNSET

    def test_emit_rejects_data_that_is_not_json(
        self, notebook: Notebook, log: list[RoutedEvent]
    ) -> None:
        with pytest.raises(TypeError):
            notebook.emit("marimo.test", object())  # type: ignore[arg-type]
        assert "custom" not in names(log)

    def test_emit_rejects_an_empty_type(
        self, notebook: Notebook, log: list[RoutedEvent]
    ) -> None:
        with pytest.raises(ValueError):
            notebook.emit("", 1)
        assert "custom" not in names(log)

    def test_emit_on_a_closed_notebook_raises(
        self, host: Host, notebook: Notebook
    ) -> None:
        host.remove_notebook(notebook.id)
        with pytest.raises(NotFound):
            notebook.emit("marimo.test", {"hello": 1})


def _attachment_ids(notebook: Notebook) -> set[str]:
    return {
        event.event.data.attachment.id
        for event in notebook._snapshot()
        if isinstance(event.event.data, AttachmentMessage)
    }


@pytest.mark.parametrize("cleanup", ["expire", "replace", "clear"])
async def test_outputs_follow_their_execution_through_updates_and_removal(
    cleanup: str,
) -> None:
    clock = Clock()
    host, notebook = await host_at(clock)
    run = notebook.run("code", request_id="request", request=None).unwrap()
    first = plan(notebook, run, "first", "a" if cleanup != "expire" else None)
    second = plan(
        notebook, run, "second", "b" if cleanup != "expire" else None
    )
    first_console = Console(
        id=ItemId("first-console"),
        execution_id=first,
        seq=0,
        content=ConsoleText(stream="stdout", text="a"),
    )
    first_display = Console(
        execution_id=first,
        id=ItemId("first-display"),
        seq=1,
        content=ConsoleMedia(Media(mimetype="text/plain", data="b")),
    )
    second_console = Console(
        id=ItemId("second-console"),
        execution_id=second,
        seq=0,
        content=ConsoleText(stream="stdout", text="c"),
    )
    second_display = Console(
        execution_id=second,
        id=ItemId("second-display"),
        seq=1,
        content=ConsoleMedia(Media(mimetype="text/plain", data="d")),
    )
    for item in (second_console, first_console, second_display, first_display):
        notebook.observe(be.Produced(item))
    first_console = replace(
        first_console, content=ConsoleText(stream="stdout", text="updated")
    )
    notebook.observe(be.Produced(first_console))
    finish(notebook, first)
    finish(notebook, second)
    notebook.observe(be.Done(run.id, "succeeded"))
    initial = host.events(notebook_id=notebook.id)
    assert [
        event.event.record
        for event in initial
        if isinstance(event.event, protocol.ConsoleEvent)
    ] == [first_console, first_display, second_console, second_display]

    live: list[RoutedEvent] = []
    snapshots: list[dict] = []

    def updated(event: RoutedEvent) -> None:
        live.append(event)
        snapshots.append(fold(notebook._snapshot()))

    host.subscribe(
        updated,
        notebook_id=notebook.id,
        kinds={"run", "execution", "console"},
    )
    if cleanup == "expire":
        clock.now = 10
        host.expire()
    elif cleanup == "replace":
        replacement = notebook.run(
            "code", request_id="replacement", request=None
        ).unwrap()
        finish(notebook, plan(notebook, replacement, "new", "a"))
    else:
        host.remove_notebook(notebook.id)

    assert [
        (event_name(event.event), event.event.data.id)
        for event in live
        if isinstance(event.event, protocol.events.RemovalEvent)
    ] == [
        ("execution.removed", first),
        *(
            []
            if cleanup == "replace"
            else [
                ("execution.removed", second),
                ("run.removed", run.id),
            ]
        ),
    ]
    assert fold(live, fold(initial)) == fold(notebook._snapshot())
    # A transition updates state before notifying observers.
    assert all(
        ("execution", first) not in state
        for event, state in zip(live, snapshots, strict=True)
        if isinstance(event.event, protocol.events.RemovalEvent)
    )


@pytest.mark.parametrize("run_id", [None, "previous-run"])
async def test_initial_results_are_published_and_replaced_by_live_execution(
    run_id: str | None,
) -> None:
    retained = retained_execution(run_id=run_id)
    document = Document([DocumentCell(CellId("c1"), "42")], {})
    host = Host(operations=[])
    host.update_project(project())
    host.add_notebook(
        record(),
        lambda _, sink: Notebook(
            record().id,
            document,
            Executions.restore({CellId("c1"): retained}, cells=document),
            ScriptedBackend(),
            sink,
            saved_etag=document.etag,
        ),
    )
    live: list[RoutedEvent] = []
    host.subscribe(live.append, notebook_id=record().id)
    notebook = await host.notebook(record().id)
    assert notebook.runtime is None
    expected = {
        ("execution", retained.execution.id): retained.execution,
        ("console", retained.outputs[0].id): retained.outputs[0],
    }
    assert fold(live) == fold(host.events(notebook_id=notebook.id)) == expected
    assert names(live) == ["cell", "document", "execution", "console"]

    notebook.start()
    notebook.observe(be.Running(runtime_id_of(notebook)))
    run = notebook.run("42", request_id="run", request=None).unwrap()
    execution_id = plan(notebook, run, "new", cell="c1")
    state = fold(host.events(notebook_id=notebook.id))
    assert set(state) == {
        *expected,
        ("run", run.id),
        ("execution", execution_id),
    }
    assert fold(live) == state
    finish(notebook, execution_id)
    assert set(fold(live)) == {("run", run.id), ("execution", execution_id)}
    assert fold(live) == fold(host.events(notebook_id=notebook.id))


async def test_current_cell_results_can_seed_another_notebook() -> None:
    _, notebook = await host_at(Clock())
    notebook.replace([DocumentCell(CellId("c1"), "code")], {})
    run = notebook.run("code", request_id="request", request=None).unwrap()
    execution = plan(notebook, run, "cell", "c1")
    notebook.observe(
        be.Produced(
            Console(
                id=ItemId("out"),
                execution_id=execution,
                seq=0,
                content=ConsoleText(stream="stdout", text="x"),
            )
        )
    )
    finish(notebook, execution)
    notebook.observe(be.Done(run.id, "succeeded"))
    document = Document.restore(*published(notebook))
    retained = notebook.executions.current(CellId("c1"))
    assert retained is not None
    restored = Notebook(
        NotebookId("restored"),
        document,
        Executions.restore({CellId("c1"): retained}, cells=document),
        ScriptedBackend(),
        Stream(history=0),
        saved_etag=notebook.saved_etag,
    )
    source_record, source_cells = published(notebook)
    # A new notebook starts its own version history.
    assert published(restored) == (
        replace(source_record, notebook_id=restored.id, version=1),
        [
            replace(cell, notebook_id=restored.id, version=1)
            for cell in source_cells
        ],
    )
    assert list(restored.document) == list(notebook.document)
    assert restored.executions.current(CellId("c1")) == retained
    assert fold(restored._snapshot()) == {
        key: value
        for key, value in fold(notebook._snapshot()).items()
        if key[0] != "run"
    }


@pytest.mark.parametrize("saved", [False, True])
def test_restoration_preserves_revisions_and_outputs(
    saved: bool,
) -> None:
    document = Document(
        [DocumentCell(CellId("c2"), "pass"), DocumentCell(CellId("c1"), "42")],
        {"width": "full"},
    )
    saved_etag = document.etag if saved else None
    # The output belongs to the previous source, and the saved revision can
    # precede the current one. Neither is rewritten during restoration.
    document, _ = document.replace(
        [DocumentCell(CellId("c2"), "pass"), DocumentCell(CellId("c1"), "43")],
        {"width": "full"},
    )
    seed = retained_execution(run_id="historical-run")
    retained = CellExecution(
        seed.execution,
        (
            *seed.outputs,
            Console(
                execution_id=seed.execution.id,
                id=ItemId("display"),
                seq=1,
                content=ConsoleMedia(
                    Media(
                        mimetype="application/json", data='{"values": [1, 2]}'
                    )
                ),
            ),
            replace(seed.outputs[0], id=ItemId("last"), seq=2),
        ),
    )
    original = Notebook(
        record().id,
        document,
        Executions(),
        ScriptedBackend(),
        Stream(history=0),
        saved_etag=saved_etag,
    )
    document_record, cells = deepcopy(published(original))
    restored = Document.restore(document_record, cells[::-1])
    backend = ScriptedBackend()
    notebook = Notebook(
        document_record.notebook_id,
        restored,
        Executions.restore({CellId("c1"): retained}, cells=restored),
        backend,
        Stream(history=0),
        saved_etag=document_record.saved_etag,
    )
    assert published(notebook) == published(original)
    assert list(notebook.document) == list(document)
    assert notebook.executions.current(CellId("c1")) == retained
    assert backend.calls == []
    outputs = [
        e.event.record
        for e in notebook._snapshot()
        if isinstance(e.event, protocol.ConsoleEvent)
    ]
    assert [output.seq for output in outputs] == [0, 1, 2]
    # Restoration copies the supplied records.
    document_record.app_config["width"] = "medium"
    assert published(notebook) == published(original)


async def test_edits_preserve_results_and_deletion_removes_them() -> None:
    retained = retained_execution()
    document = Document([DocumentCell(CellId("c1"), "42")], {})
    host = Host(operations=[])
    host.update_project(project())
    host.add_notebook(
        record(),
        lambda _, sink: Notebook(
            record().id,
            document,
            Executions.restore({CellId("c1"): retained}, cells=document),
            ScriptedBackend(),
            sink,
            saved_etag=document.etag,
        ),
    )
    notebook = await host.notebook(record().id)
    notebook.replace([DocumentCell(CellId("c1"), "43")], {})
    assert notebook.executions.current(CellId("c1")) == retained
    assert (
        next(iter(notebook.document)).code_fingerprint
        != retained.execution.code_fingerprint
    )
    live: list[RoutedEvent] = []
    host.subscribe(live.append, notebook_id=notebook.id)
    notebook.replace([], {})
    assert list(notebook.document) == []
    assert notebook.executions.current(CellId("c1")) is None
    assert fold(host.events(notebook_id=notebook.id)) == {}
    assert names(live) == [
        "execution.removed",
        "cell.removed",
        "document",
    ]


async def test_restoration_excludes_live_work_and_cleans_up_deleted_active_cells() -> (
    None
):
    _, notebook = await host_at(Clock())
    notebook.replace([DocumentCell(CellId("c1"), "code")], {})
    notebook.attach()
    run = notebook.run("code", request_id="request", request=None).unwrap()
    execution = plan(notebook, run, "active", "c1")
    notebook.observe(
        be.Produced(
            Console(
                id=ItemId("out"),
                execution_id=execution,
                seq=0,
                content=ConsoleText(stream="stdout", text="x"),
            )
        )
    )
    assert notebook.executions.current(CellId("c1")) is None
    document = Document.restore(*published(notebook))
    executions = Executions.restore(
        {
            cell.id: result
            for cell in notebook.document
            if (result := notebook.executions.current(cell.id)) is not None
        },
        cells=document,
    )
    restored = Notebook(
        notebook.id,
        document,
        executions,
        ScriptedBackend(),
        Stream(history=0),
        saved_etag=notebook.saved_etag,
    )
    assert names(restored._snapshot()) == ["cell", "document"]
    notebook.replace([], {})
    finish(notebook, execution)
    notebook.observe(be.Done(run.id, "succeeded"))
    assert list(notebook.document) == []
    assert fold(notebook._snapshot()) == {}


async def test_source_edits_keep_live_results_until_the_cell_is_deleted() -> (
    None
):
    host, notebook = await host_at(Clock())
    notebook.replace([DocumentCell("c1", "42")], {})
    run = notebook.run("42", request_id="run", request=None).unwrap()
    execution = plan(notebook, run, "result", "c1")
    notebook.observe(
        be.Produced(
            Console(
                id=ItemId("out"),
                execution_id=execution,
                seq=0,
                content=ConsoleText(stream="stdout", text="hello"),
            )
        )
    )
    finish(notebook, execution)
    notebook.observe(be.Done(run.id, "succeeded"))
    retained = notebook.executions._records()

    notebook.replace([DocumentCell("c1", "43")], {})
    assert notebook.executions._records() == retained

    live: list[RoutedEvent] = []
    host.subscribe(live.append, notebook_id=notebook.id)
    notebook.replace([], {})
    assert list(notebook.document) == []
    assert fold(host.events(notebook_id=notebook.id)) == {}
    assert names(live) == [
        "execution.removed",
        "run.removed",
        "cell.removed",
        "document",
    ]


async def test_deleting_an_active_cell_releases_its_result_when_the_run_ends() -> (
    None
):
    host, notebook = await host_at(Clock())
    notebook.replace([DocumentCell("c1", "42")], {})
    run = notebook.run("42", request_id="run", request=None).unwrap()
    execution = plan(notebook, run, "result", "c1")
    notebook.replace([], {})
    notebook.observe(
        be.Produced(
            Console(
                id=ItemId("out"),
                execution_id=execution,
                seq=0,
                content=ConsoleText(stream="stdout", text="hello"),
            )
        )
    )
    finish(notebook, execution)
    notebook.observe(be.Done(run.id, "succeeded"))
    assert list(notebook.document) == []
    assert fold(notebook._snapshot()) == {}
    assert fold(host.events(notebook_id=notebook.id)) == {}


async def test_running_cells_hands_the_backend_the_document() -> None:
    _, notebook = await host_at(Clock())
    notebook.replace(
        [DocumentCell(CellId("c1"), "x = 1"), DocumentCell(CellId("c2"), "x")],
        {},
    )
    c1 = notebook.document.cell(CellId("c1"))
    assert c1 is not None

    run = notebook.run(
        cells=[protocol.RequestedCell(id=CellId("c1"), etag=c1.etag)],
        request_id="run-1",
        request=None,
    ).unwrap()

    assert run.state == protocol.RunQueued()
    assert notebook.backend.calls[-1] == (  # type: ignore[attr-defined]
        "run_cells",
        run.id,
        notebook.document.etag,
        ("c1",),
    )


@pytest.mark.parametrize(
    "replacement",
    [
        DocumentCell(CellId("c1"), "x=1"),
        DocumentCell(CellId("c1"), "x = 1", name="renamed"),
        DocumentCell(
            CellId("c1"),
            "x = 1",
            config=protocol.CellConfig(
                column=None,
                disabled=True,
                hide_code=False,
                expand_output=False,
            ),
        ),
    ],
)
async def test_running_a_cell_whose_content_changed_is_a_conflict(
    replacement: DocumentCell,
) -> None:
    _, notebook = await host_at(Clock())
    original = DocumentCell(CellId("c1"), "x = 1")
    notebook.replace([original], {})
    notebook.replace([replacement], {})
    calls = len(notebook.backend.calls)  # type: ignore[attr-defined]

    with pytest.raises(PreconditionFailed, match="changed") as stale:
        notebook.run(
            cells=[
                protocol.RequestedCell(id=CellId("c1"), etag=original.etag)
            ],
            request_id="run-1",
            request=None,
        ).unwrap()
    assert stale.value.index == 0
    assert stale.value.cell is not None
    assert stale.value.cell.etag == replacement.etag
    assert stale.value.document.etag == notebook.document.etag
    with pytest.raises(
        PreconditionFailed, match="not in the document"
    ) as missing:
        notebook.run(
            cells=[
                protocol.RequestedCell(id=CellId("c1")),
                protocol.RequestedCell(id=CellId("ghost")),
            ],
            request_id="run-2",
            request=None,
        ).unwrap()
    assert missing.value.index == 1
    assert missing.value.cell is None
    assert missing.value.document.etag == notebook.document.etag

    assert len(notebook.backend.calls) == calls  # type: ignore[attr-defined]
    assert notebook.executions.active() is None


async def test_a_run_names_code_or_cells() -> None:
    _, notebook = await host_at(Clock())
    with pytest.raises(Invalid):
        notebook.run(request_id="run-1", request=None).unwrap()  # type: ignore[call-overload]
    with pytest.raises(Invalid):
        notebook.run("1", cells=[], request_id="run-2", request=None).unwrap()  # type: ignore[call-overload]


@pytest.mark.parametrize("cells", [[], ()])
async def test_a_cell_run_needs_at_least_one_target(
    cells: list[protocol.RequestedCell] | tuple[protocol.RequestedCell, ...],
) -> None:
    _, notebook = await host_at(Clock())
    calls = list(notebook.backend.calls)  # type: ignore[attr-defined]

    with pytest.raises(Invalid, match="at least one cell"):
        notebook.run(cells=cells, request_id="empty", request=None).unwrap()

    assert notebook.backend.calls == calls  # type: ignore[attr-defined]
    assert notebook.executions.active() is None


def test_an_accepted_cell_run_records_its_cells(
    notebook: Notebook, backend: ScriptedBackend
) -> None:
    running(notebook, backend)
    notebook.replace([DocumentCell(CellId("c1"), "x = 1")], {})
    run = notebook.run(
        cells=[protocol.RequestedCell(id=CellId("c1"))],
        request_id="cells",
        request=None,
    ).unwrap()
    assert run.origin == protocol.RunCellsOrigin(cell_ids=(CellId("c1"),))
    scratch = notebook.run("1", request_id="scratch", request=None).unwrap()
    assert scratch.origin == protocol.RunCodeOrigin(code="1")
