# Copyright 2026 Marimo. All rights reserved.
"""Translation of kernel notifications into backend messages."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Literal

import msgspec
import pytest
from dirty_equals import IsStr
from inline_snapshot import snapshot

from marimo._core import backend as be, protocol
from marimo._core.backend import (
    Completed,
    Displayed,
    Done,
    Planned,
    PlannedExecution,
    Produced,
    Started,
)
from marimo._core.code import code_fingerprint
from marimo._core.document import Document, DocumentCell
from marimo._core.protocol import (
    CancelledOutcome,
    CellId,
    Console,
    ConsoleMedia,
    ConsoleText,
    Error,
    ExecutionFailedOutcome,
    ExecutionId,
    ExecutionSkippedOutcome,
    Media,
    Position,
    Range,
    Related,
    Revision,
    RunId,
    SucceededOutcome,
)
from marimo._messaging.cell_output import CellChannel, CellOutput
from marimo._messaging.context import run_id_context
from marimo._messaging.errors import (
    CycleError,
    ImportStarError,
    LazyImportError,
    MarimoAncestorPreventedError,
    MarimoAncestorStoppedError,
    MarimoExceptionRaisedError,
    MarimoInternalError,
    MarimoInterruptionError,
    MarimoSQLError,
    MarimoStrictExecutionError,
    MultipleDefinitionError,
    SetupRootError,
)
from marimo._messaging.notification import (
    AttemptOutcome,
    CellNotification,
    CompletedRunNotification,
    ExecutionFailure,
    ExecutionNotification,
    ExecutionSkipped,
)
from marimo._runtime.scratch import SCRATCH_CELL_ID
from marimo._server.host.analysis import CellAnalyzer
from marimo._server.host.translate import RunTranslator
from marimo._types.ids import CellId_t

if TYPE_CHECKING:
    from marimo._messaging.errors import Error as KernelError
    from tests.conftest import MockedKernel


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("1 / 0", ExecutionFailedOutcome),
        ("raise KeyboardInterrupt", CancelledOutcome),
        ("pass", SucceededOutcome),
    ],
)
async def test_completion_survives_missing_cell_output(
    mocked_kernel: MockedKernel, code: str, expected: type
) -> None:
    with run_id_context("r1"):
        await mocked_kernel.k.run_scratchpad(code)

    translator = RunTranslator(RunId("r1"))
    messages = [
        message
        for op in mocked_kernel.stream.operations
        if isinstance(op, ExecutionNotification)
        for message in translator.feed(op)
    ]
    (completed,) = [m for m in messages if isinstance(m, Completed)]
    assert isinstance(completed.outcome, expected)
    if isinstance(completed.outcome, ExecutionFailedOutcome):
        assert completed.outcome.error.name == "ZeroDivisionError"


def scratch(**fields: object) -> CellNotification:
    return CellNotification(
        cell_id=SCRATCH_CELL_ID, run_id="r1", execution_id="scratch", **fields
    )  # type: ignore[arg-type]


def attempt(
    phase: Literal["planned", "running", "completed"],
    *,
    outcome: AttemptOutcome | None = None,
    depends_on: dict[str, Revision | None] | None = None,
) -> ExecutionNotification:
    return ExecutionNotification(
        cell_id=SCRATCH_CELL_ID,
        run_id="r1",
        execution_id="scratch",
        phase=phase,
        outcome=outcome,
        code="3 * 3" if phase == "planned" else None,
        code_fingerprint=code_fingerprint("3 * 3")
        if phase == "planned"
        else None,
        depends_on=depends_on,
    )


def test_a_superseded_attempt_is_skipped_and_its_run_succeeds() -> None:
    t = RunTranslator(RunId("r1"))
    planned = ExecutionNotification(
        cell_id=CellId_t("b"),
        run_id="r1",
        execution_id="b1",
        phase="planned",
        code="print(x)",
        code_fingerprint=code_fingerprint("print(x)"),
    )
    superseded = ExecutionNotification(
        cell_id=CellId_t("b"),
        run_id="r1",
        execution_id="b1",
        phase="completed",
        outcome=ExecutionSkipped("superseded"),
    )
    messages = t.feed(planned)
    messages.extend(t.feed(superseded))
    messages.extend(t.feed(CompletedRunNotification(run_id="r1")))
    messages.extend(t.finish())

    completed = next(m for m in messages if isinstance(m, be.Completed))
    assert completed.outcome == protocol.ExecutionSkippedOutcome(
        reason="superseded",
        message="Replaced by a newer execution of this cell before it started",
        related=(
            protocol.Related(
                cell_id=protocol.CellId("b"),
                range=None,
                message="Changed while queued",
            ),
        ),
    )
    assert messages[-1] == be.Done(RunId("r1"), "succeeded")


def test_a_run_that_prints_and_shows_a_value() -> None:
    t = RunTranslator(RunId("r1"))

    messages = t.feed(attempt("planned"))
    messages.extend(t.feed(attempt("running")))
    messages.extend(t.feed(scratch(console=CellOutput.stdout("2\n"))))
    messages.extend(
        t.feed(
            scratch(
                output=CellOutput(
                    channel=CellChannel.OUTPUT,
                    mimetype="text/html",
                    data="<pre>9</pre>",
                )  # type: ignore[arg-type]
            )
        )
    )
    assert t.feed(CompletedRunNotification(run_id="other")) == []
    assert not t.completed
    inputs = {"x": Revision(ExecutionId("producer"), 2), "print": None}
    messages.extend(
        t.feed(
            attempt("completed", outcome=SucceededOutcome(), depends_on=inputs)
        )
    )
    messages.extend(t.feed(CompletedRunNotification(run_id="r1")))
    assert t.completed
    messages.extend(t.finish())

    assert messages == snapshot(
        [
            Planned(
                run_id=RunId("r1"),
                executions=(
                    PlannedExecution(
                        id=ExecutionId("scratch"),
                        cell_id=None,
                        code_fingerprint=code_fingerprint("3 * 3"),
                        caused_by_id=None,
                    ),
                ),
            ),
            Started(execution_id=ExecutionId("scratch")),
            Produced(
                item=Console(
                    execution_id=ExecutionId("scratch"),
                    id=IsStr(),
                    seq=0,
                    content=ConsoleText(stream="stdout", text="2\n"),
                )
            ),
            Displayed(
                execution_id=ExecutionId("scratch"),
                display=Media(data="<pre>9</pre>", mimetype="text/html"),
            ),
            Completed(
                execution_id=ExecutionId("scratch"),
                outcome=SucceededOutcome(),
                depends_on=inputs,
            ),
            Done(run_id=RunId("r1"), outcome="succeeded"),
        ]
    )


@pytest.mark.parametrize("console", [False, True])
@pytest.mark.parametrize(
    ("data", "expected"),
    [
        pytest.param(
            {"values": [float("nan"), float("inf"), float("-inf")]},
            '{"values":[null,null,null]}',
            id="non-finite",
        ),
        pytest.param(
            {"date": datetime(2026, 1, 1)},
            '{"date":"2026-01-01T00:00:00"}',
            id="datetime",
        ),
        pytest.param(
            {"values": range(3)},
            '{"values":[0,1,2]}',
            id="custom-encoder",
        ),
        pytest.param('{"value": 1}', '{"value": 1}', id="encoded-json"),
    ],
)
def test_structured_displays_preserve_message_encoding(
    data: str | dict[str, object], expected: str, console: bool
) -> None:
    t = RunTranslator(RunId("r1"), "3 * 3")
    t.feed(attempt("planned"))
    t.feed(attempt("running"))
    output = CellOutput(
        channel=CellChannel.MEDIA if console else CellChannel.OUTPUT,
        mimetype="application/json",
        data=data,
    )
    display = Media(mimetype="application/json", data=expected)
    if console:
        assert t.feed(scratch(console=output)) == [
            Produced(
                Console(
                    id=protocol.ItemId("scratch-0"),
                    execution_id=ExecutionId("scratch"),
                    seq=0,
                    content=ConsoleMedia(display),
                )
            )
        ]
    else:
        assert t.feed(scratch(output=output)) == [
            Displayed(ExecutionId("scratch"), display)
        ]
        assert t.feed(attempt("completed", outcome=SucceededOutcome())) == [
            Completed(ExecutionId("scratch"), SucceededOutcome())
        ]


def test_unrelated_output_does_not_belong_to_the_scratch_execution() -> None:
    t = RunTranslator(RunId("r1"))
    other = CellNotification(
        cell_id=CellId_t("c1"), console=CellOutput.stdout("x")
    )
    assert t.feed(other) == []
    t.feed(attempt("planned"))
    t.feed(attempt("running"))
    assert t.feed(other) == []
    assert (
        t.feed(
            CellNotification(
                cell_id=SCRATCH_CELL_ID,
                run_id="other",
                console=CellOutput.stdout("x"),
            )
        )
        == []
    )


def test_an_exception_ends_the_run_in_error() -> None:
    t = RunTranslator(RunId("r1"))
    t.feed(attempt("planned"))
    t.feed(attempt("running"))
    error = MarimoExceptionRaisedError(
        msg="division by zero",
        exception_type="ZeroDivisionError",
        raising_cell=None,
        traceback="Traceback...\nZeroDivisionError: division by zero\n",
    )
    assert t.feed(scratch(output=CellOutput.errors([error]))) == []

    messages = t.feed(attempt("completed", outcome=ExecutionFailure(error)))
    assert messages + t.finish() == snapshot(
        [
            Completed(
                execution_id=ExecutionId("scratch"),
                outcome=ExecutionFailedOutcome(
                    error=Error(
                        source="marimo",
                        severity="error",
                        range=None,
                        related=(),
                        kind="exception",
                        message="division by zero",
                        name="ZeroDivisionError",
                        traceback=Media(
                            data="""\
Traceback...
ZeroDivisionError: division by zero
""",
                            mimetype="text/plain",
                        ),
                    )
                ),
            ),
            Done(run_id=RunId("r1"), outcome="failed"),
        ]
    )


@pytest.mark.parametrize("interrupted_by", ["kernel", "client"])
def test_an_interruption_ends_the_run_interrupted(
    interrupted_by: str,
) -> None:
    t = RunTranslator(RunId("r1"))
    t.feed(attempt("planned"))
    t.feed(attempt("running"))
    messages: list[be.Message] = []
    if interrupted_by == "kernel":
        t.feed(scratch(output=CellOutput.errors([MarimoInterruptionError()])))
        messages = t.feed(attempt("completed", outcome=CancelledOutcome()))
    else:
        t.interrupted = True

    assert messages + t.finish() == snapshot(
        [
            Completed(
                execution_id=ExecutionId("scratch"),
                outcome=CancelledOutcome(),
            ),
            Done(run_id=RunId("r1"), outcome="cancelled"),
        ]
    )


def test_console_items_keep_literal_text_in_order() -> None:
    t = RunTranslator(RunId("r1"))
    t.feed(attempt("planned"))
    t.feed(attempt("running"))
    out = t.feed(
        scratch(
            console=[
                CellOutput.stdout("a"),
                CellOutput.stderr('<span class="codehilite">&lt;b&gt;</span>'),
            ]
        )
    )
    items = [m.item for m in out if isinstance(m, Produced)]
    assert len({i.id for i in items}) == 2
    assert out == snapshot(
        [
            Produced(
                item=Console(
                    execution_id=ExecutionId("scratch"),
                    id=IsStr(),
                    seq=0,
                    content=ConsoleText(stream="stdout", text="a"),
                )
            ),
            Produced(
                item=Console(
                    execution_id=ExecutionId("scratch"),
                    id=IsStr(),
                    seq=1,
                    content=ConsoleText(
                        stream="stderr",
                        text='<span class="codehilite">&lt;b&gt;</span>',
                    ),
                )
            ),
        ]
    )


def test_media_written_to_the_console_is_an_entry_among_the_text() -> None:
    # A figure shown with `plt.show()` arrives on the console, between
    # whatever the cell printed before and after it.
    t = RunTranslator(RunId("r1"))
    t.feed(attempt("planned"))
    t.feed(attempt("running"))
    out = t.feed(
        scratch(
            console=[
                CellOutput.stdout("before"),
                CellOutput(
                    channel=CellChannel.MEDIA,
                    mimetype="image/png",
                    data="data:image/png;base64,AAAA",
                ),
                CellOutput.stdout("after"),
            ]
        )
    )

    items = [m.item for m in out if isinstance(m, Produced)]
    assert [(type(item.content), item.seq) for item in items] == [
        (ConsoleText, 0),
        (ConsoleMedia, 1),
        (ConsoleText, 2),
    ]
    assert len({item.id for item in items}) == 3
    assert items[1].content == ConsoleMedia(
        protocol.Media(mimetype="image/png", data="data:image/png;base64,AAAA")
    )


def test_a_rendered_traceback_is_media_and_a_plain_one_is_text() -> None:
    highlighted = '<span class="codehilite">Traceback</span>'
    t = RunTranslator(RunId("r1"))
    t.feed(attempt("planned"))
    t.feed(attempt("running"))
    out = t.feed(
        scratch(
            console=[
                CellOutput(
                    channel=CellChannel.STDERR,
                    mimetype="application/vnd.marimo+traceback",
                    data=highlighted,
                ),
                # A scratch run's traceback is written as plain text.
                CellOutput(
                    channel=CellChannel.STDERR,
                    mimetype="application/vnd.marimo+traceback",
                    data="Traceback (most recent call last)",
                ),
            ]
        )
    )

    rendered, text = (m.item for m in out if isinstance(m, Produced))
    assert rendered.content == ConsoleMedia(
        protocol.Media(
            mimetype="application/vnd.marimo+traceback", data=highlighted
        )
    )
    assert text.content == ConsoleText(
        stream="stderr", text="Traceback (most recent call last)"
    )
    assert (rendered.seq, text.seq) == (0, 1)


def test_late_output_keeps_its_evaluation_when_a_cell_runs_again() -> None:
    translator = RunTranslator(RunId("r1"))
    ids = []
    for identity in ("first", "second"):
        planned = translator.feed(
            ExecutionNotification(
                cell_id=CellId_t("cell"),
                run_id="r1",
                phase="planned",
                execution_id=identity,
                code="pass",
                code_fingerprint=code_fingerprint("pass"),
            )
        )[0]
        assert isinstance(planned, Planned)
        ids.append(planned.executions[0].id)
        translator.feed(
            ExecutionNotification(
                cell_id=CellId_t("cell"),
                run_id="r1",
                phase="completed",
                execution_id=identity,
                outcome=SucceededOutcome(),
            )
        )
    assert ids == ["first", "second"]
    assert translator.finish() == [Done(RunId("r1"), "succeeded")]
    [output] = translator.feed(
        CellNotification(
            cell_id=CellId_t("cell"),
            run_id="r1",
            execution_id="first",
            console=CellOutput.stdout("late"),
        )
    )
    assert isinstance(output, Produced)
    assert output.item.execution_id == ids[0]


def test_a_scratch_run_that_never_reached_the_kernel_has_no_execution() -> (
    None
):
    cancelled = RunTranslator(RunId("r1"))
    cancelled.interrupted = True
    assert cancelled.finish() == [Done(RunId("r1"), "cancelled")]

    failed = RunTranslator(RunId("r2"))
    error = protocol.Error(
        kind="internal",
        name=None,
        message="Kernel channel closed",
        traceback=None,
        source="marimo",
        severity="error",
        range=None,
        related=(),
    )
    assert failed.finish(error=error) == [
        Done(RunId("r2"), "failed", "Kernel channel closed")
    ]


def test_an_interrupted_run_preserves_completed_results() -> None:
    t = RunTranslator(RunId("r1"))
    t.feed(planned("a", "pass"))
    t.feed(running("a"))
    t.feed(planned("b", "1 / 0"))
    t.feed(running("b"))
    t.feed(planned("c", "pass"))

    success = finish_cell("a", SucceededOutcome())
    assert t.feed(success) == [
        Completed(ExecutionId("a1"), SucceededOutcome())
    ]
    error = MarimoExceptionRaisedError(
        "division by zero", "ZeroDivisionError", None
    )
    [failure] = t.feed(finish_cell("b", ExecutionFailure(error)))
    assert isinstance(failure, Completed)
    assert isinstance(failure.outcome, ExecutionFailedOutcome)

    t.feed(CompletedRunNotification(run_id="r1", outcome="interrupted"))
    assert t.feed(finish_cell("a", CancelledOutcome())) == []
    assert t.finish() == [
        Completed(ExecutionId("c1"), CancelledOutcome()),
        Done(RunId("r1"), "cancelled"),
    ]
    assert t.finish() == []


def test_an_error_display_after_idle_cannot_override_completion() -> None:
    t = RunTranslator(RunId("r1"))
    t.feed(attempt("planned"))
    t.feed(attempt("running"))
    assert t.feed(scratch(status="idle")) == []
    stale = MarimoExceptionRaisedError("earlier error", "TypeError", None)
    assert t.feed(scratch(output=CellOutput.errors([stale]))) == []
    error = MarimoExceptionRaisedError("boom", "ValueError", None)
    [completed] = t.feed(attempt("completed", outcome=ExecutionFailure(error)))
    assert isinstance(completed, Completed)
    assert isinstance(completed.outcome, ExecutionFailedOutcome)
    assert completed.outcome.error.name == "ValueError"
    assert t.finish() == [Done(RunId("r1"), "failed")]


def test_a_missing_execution_result_cannot_imply_success() -> None:
    t = RunTranslator(RunId("r1"))
    t.feed(attempt("planned"))
    t.feed(attempt("running"))
    t.feed(CompletedRunNotification(run_id="r1"))
    completed, done = t.finish()
    assert isinstance(completed, Completed)
    assert isinstance(completed.outcome, ExecutionFailedOutcome)
    assert completed.outcome.error.kind == "internal"
    assert isinstance(done, Done)
    assert done.outcome == "failed"


@pytest.mark.parametrize("code", ["x = 1", None])
def test_planned_fingerprint_is_preserved_without_rehashing(
    code: str | None,
) -> None:
    translator = RunTranslator(RunId("r1"))
    assert translator.feed(
        ExecutionNotification(
            cell_id=CellId_t("a"),
            run_id="r1",
            execution_id="execution",
            phase="planned",
            code=code,
            code_fingerprint="custom:v1:a",
        )
    ) == [
        Planned(
            RunId("r1"),
            (PlannedExecution(ExecutionId("execution"), "a", "custom:v1:a"),),
        )
    ]


@pytest.mark.parametrize(
    ("error", "reason", "related"),
    [
        (
            MarimoAncestorStoppedError(
                msg="This cell wasn't run because an ancestor was stopped with `mo.stop`: ",
                raising_cell=CellId_t("a"),
            ),
            "upstream-stopped",
            [("a", "Stopped with `mo.stop`"), ("c", "Did not run")],
        ),
        (
            MarimoExceptionRaisedError(
                msg="An ancestor raised an exception (RuntimeError): ",
                exception_type="Ancestor raised",
                raising_cell=CellId_t("a"),
            ),
            "upstream-failed",
            [("a", "Raised an exception"), ("c", "Did not run")],
        ),
        (
            MarimoAncestorPreventedError(
                msg="This cell wasn't run because an ancestor failed to resolve the reference `x` : ",
                raising_cell=CellId_t("a"),
                blamed_cell=CellId_t("b"),
            ),
            "upstream-failed",
            [
                ("a", "Could not resolve a reference"),
                ("b", "Expected to define it"),
                ("c", "Did not run"),
            ],
        ),
    ],
)
def test_a_skipped_cell_names_its_reason_and_the_cells_involved(
    error: KernelError, reason: str, related: list[tuple[str, str]]
) -> None:
    translator = RunTranslator(RunId("r1"))
    translator.feed(planned("c", "x"))
    [completed] = translator.feed(
        finish_cell("c", ExecutionSkipped(reason, error))
    )
    assert isinstance(completed, Completed)
    outcome = completed.outcome
    assert isinstance(outcome, ExecutionSkippedOutcome)
    assert outcome.reason == reason
    assert outcome.message.startswith(("This cell wasn't run", "An ancestor"))
    assert not outcome.message.endswith((":", " "))
    assert [(r.cell_id, r.message) for r in outcome.related] == related
    assert translator.finish() == [Done(RunId("r1"), "succeeded")]


def planned(cell_id: str, code: str) -> ExecutionNotification:
    return ExecutionNotification(
        cell_id=CellId_t(cell_id),
        run_id="r1",
        execution_id=f"{cell_id}1",
        phase="planned",
        code=code,
        code_fingerprint=code_fingerprint(code),
    )


def running(cell_id: str) -> ExecutionNotification:
    return ExecutionNotification(
        cell_id=CellId_t(cell_id),
        run_id="r1",
        execution_id=f"{cell_id}1",
        phase="running",
    )


def finish_cell(
    cell_id: str, outcome: AttemptOutcome
) -> ExecutionNotification:
    return ExecutionNotification(
        cell_id=CellId_t(cell_id),
        run_id="r1",
        execution_id=f"{cell_id}1",
        phase="completed",
        outcome=outcome,
    )


def cell_output(cell_id: str, output: CellOutput) -> CellNotification:
    return CellNotification(
        cell_id=CellId_t(cell_id),
        run_id="r1",
        execution_id=f"{cell_id}1",
        output=output,
    )


def _point(line: int, character: int = 0) -> Range:
    position = Position(line=line, character=character)
    return Range(start=position, end=position)


@pytest.mark.parametrize(
    ("error", "kind", "related", "range_"),
    [
        (
            MarimoExceptionRaisedError(
                "Name `x` is not defined. It was expected to be defined in ",
                "NameError",
                CellId_t("a"),
            ),
            "exception",
            (Related(cell_id=CellId("a"), range=None, message="Raised it"),),
            None,
        ),
        (
            MarimoExceptionRaisedError(
                msg="boom", exception_type="ValueError", raising_cell="a"
            ),
            "exception",
            (Related(cell_id=CellId("a"), range=None, message="Raised it"),),
            None,
        ),
        (
            LazyImportError(msg="lazy import of foo", lineno=5),
            "lazy-import",
            (),
            _point(4),
        ),
        (
            CycleError(
                edges_with_vars=(("a", ("x",), "b"), ("b", ("y", "z"), "a"))
            ),
            "cycle-dependencies",
            (
                Related(
                    cell_id=CellId("a"),
                    range=None,
                    message="Depends on b through y, z",
                ),
                Related(
                    cell_id=CellId("b"),
                    range=None,
                    message="Depends on a through x",
                ),
            ),
            None,
        ),
        (
            SetupRootError(edges_with_vars=(("setup", ("x",), "c"),)),
            "setup-refs",
            (
                Related(
                    cell_id=CellId("c"),
                    range=None,
                    message="Depends on setup through x",
                ),
            ),
            None,
        ),
        (
            MultipleDefinitionError(name="x", cells=("b", "a")),
            "multiple-definitions",
            (
                Related(cell_id=CellId("a"), range=None, message="Defines x"),
                Related(cell_id=CellId("b"), range=None, message="Defines x"),
                Related(cell_id=CellId("c"), range=None, message="Defines x"),
            ),
            None,
        ),
        (
            ImportStarError(msg="import * is not allowed", lineno=3),
            "import-star",
            (),
            _point(2),
        ),
        (
            MarimoStrictExecutionError(
                msg="x is not defined", ref="x", blamed_cell="a"
            ),
            "strict-exception",
            (Related(cell_id=CellId("a"), range=None, message="Defines x"),),
            None,
        ),
        (
            MarimoSQLError(
                msg="no such table",
                sql_statement="select * from t",
                node_lineno=2,
                node_col_offset=4,
            ),
            "sql",
            (),
            _point(1, 4),
        ),
    ],
)
def test_each_kernel_error_keeps_its_kind_and_names_the_cells_involved(
    error: KernelError,
    kind: str,
    related: tuple[Related, ...],
    range_: Range | None,
) -> None:
    t = RunTranslator(RunId("r1"))
    t.feed(planned("c", "x = 1\nmo.sql('select * from t')"))
    t.feed(running("c"))
    [completed] = t.feed(finish_cell("c", ExecutionFailure(error)))
    assert isinstance(completed, Completed)
    assert isinstance(completed.outcome, ExecutionFailedOutcome)
    described = completed.outcome.error
    assert described.source == "marimo"
    assert described.kind == kind
    assert described.related == related
    assert described.range == range_


def test_every_cell_in_a_cycle_describes_it_in_the_same_order() -> None:
    edges = (("a", ("x",), "b"), ("b", ("y",), "c"), ("c", ("z",), "a"))
    t = RunTranslator(RunId("r1"))
    related = []
    for cell, start in (("a", 2), ("b", 0), ("c", 1)):
        rotated = CycleError(edges_with_vars=edges[start:] + edges[:start])
        t.feed(planned(cell, "..."))
        t.feed(running(cell))
        [completed] = t.feed(finish_cell(cell, ExecutionFailure(rotated)))
        assert isinstance(completed, Completed)
        assert isinstance(completed.outcome, ExecutionFailedOutcome)
        related.append(completed.outcome.error.related)
    assert related[0] == related[1] == related[2]
    assert [r.cell_id for r in related[0]] == ["a", "b", "c"]


def test_a_sql_error_keeps_its_hint_and_counts_its_column_in_utf16() -> None:
    t = RunTranslator(RunId("r1"))
    code = 'x = "𝄞"; mo.sql("select * from t")'
    t.feed(msgspec.structs.replace(planned("c", code), code=None))
    t.feed(running("c"))
    error = MarimoSQLError(
        msg="no such table: t",
        sql_statement="select * from t",
        hint="Did you mean u?",
        node_lineno=1,
        node_col_offset=len('x = "𝄞"; '.encode()),
    )
    t.feed(cell_output("c", CellOutput.errors([error], code=code)))

    [completed] = t.feed(finish_cell("c", ExecutionFailure(error)))
    assert isinstance(completed, Completed)
    assert isinstance(completed.outcome, ExecutionFailedOutcome)
    assert (
        completed.outcome.error.message == "no such table: t\nDid you mean u?"
    )
    assert completed.outcome.error.range == _point(
        0, len('x = "𝄞"; '.encode("utf-16-le")) // 2
    )
    assert t._executions[completed.execution_id].code is None

    assert t.finish() == [Done(RunId("r1"), "failed")]
    late = CellOutput(
        channel=CellChannel.OUTPUT, mimetype="text/plain", data="late"
    )
    assert t.feed(cell_output("c", late)) == [
        Displayed(
            completed.execution_id, Media(mimetype="text/plain", data="late")
        )
    ]


def test_definers_follow_the_document_when_the_translator_knows_it() -> None:
    t = RunTranslator(RunId("r1"), lambda: ["c", "a", "b"])
    t.feed(planned("a", "x = 1"))
    t.feed(running("a"))
    error = MultipleDefinitionError(name="x", cells=("b", "c"))
    [completed] = t.feed(finish_cell("a", ExecutionFailure(error)))
    assert isinstance(completed, Completed)
    assert isinstance(completed.outcome, ExecutionFailedOutcome)
    assert [r.cell_id for r in completed.outcome.error.related] == [
        "c",
        "a",
        "b",
    ]


def test_a_conflict_reads_the_same_from_analysis_and_from_execution() -> None:
    codes = {"b": "x = 2", "a": "x = 1"}
    document = Document(
        [DocumentCell(CellId(cid), code) for cid, code in codes.items()], {}
    )
    (analyzed,) = CellAnalyzer()(document)[CellId("a")].diagnostics

    t = RunTranslator(RunId("r1"), lambda: list(codes))
    t.feed(planned("a", "x = 1"))
    t.feed(running("a"))
    error = MultipleDefinitionError(name="x", cells=("b",))
    [completed] = t.feed(finish_cell("a", ExecutionFailure(error)))
    assert isinstance(completed, Completed)
    assert isinstance(completed.outcome, ExecutionFailedOutcome)
    executed = completed.outcome.error

    assert executed == Error(
        kind=analyzed.kind,
        source=analyzed.source,
        message=analyzed.message,
        severity=analyzed.severity,
        related=tuple(
            msgspec.structs.replace(r, range=None) for r in analyzed.related
        ),
        range=None,
        name=None,
        traceback=None,
    )
    assert [r.cell_id for r in executed.related] == ["b", "a"]


def test_an_internal_error_is_named_by_its_id() -> None:
    t = RunTranslator(RunId("r1"))
    t.feed(attempt("planned"))
    t.feed(attempt("running"))
    [completed] = t.feed(
        attempt(
            "completed",
            outcome=ExecutionFailure(MarimoInternalError(error_id="abc123")),
        )
    )
    assert isinstance(completed, Completed)
    assert isinstance(completed.outcome, ExecutionFailedOutcome)
    assert completed.outcome.error.kind == "internal"
    assert completed.outcome.error.name == "abc123"
    assert "abc123" in completed.outcome.error.message
