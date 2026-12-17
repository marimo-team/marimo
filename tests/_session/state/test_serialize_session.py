from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

import msgspec
import pytest

from marimo import __version__
from marimo._ast.cell import CellConfig, RuntimeStateType
from marimo._ast.cell_manager import CellManager
from marimo._messaging.cell_output import CellChannel, CellOutput
from marimo._messaging.errors import MarimoExceptionRaisedError, UnknownError
from marimo._messaging.msgspec_encoder import asdict
from marimo._messaging.notebook.document import NotebookCell, NotebookDocument
from marimo._messaging.notification import (
    CallbackOutputNotification,
    CellNotification,
    ExecutionNotification,
    PdbOutputNotification,
    StartupProgressNotification,
)
from marimo._output.hypertext import Html
from marimo._runtime import execution as kernel_execution
from marimo._runtime.commands import (
    ExecuteCellCommand,
    ExecuteCellsCommand,
    SyncGraphCommand,
)
from marimo._schemas.session import NotebookSessionV1
from marimo._session.state.serialize import (
    SessionCacheKey,
    SessionCacheManager,
    SessionCacheWriter,
    _hash_code,
    _references_virtual_file,
    deserialize_session,
    get_session_cache_file,
    serialize_notebook,
    serialize_session_view,
)
from marimo._session.state.session_view import ExportType, SessionView
from marimo._types.ids import CellId_t
from tests.mocks import snapshotter

snapshot = snapshotter(__file__)

CELL1 = CellId_t("cell1")
CELL2 = CellId_t("cell2")


def _make_document(*cell_ids: CellId_t) -> NotebookDocument:
    """Create a NotebookDocument with the given cell IDs."""
    return NotebookDocument(
        [
            NotebookCell(id=cid, code="", name="__", config=CellConfig())
            for cid in cell_ids
        ]
    )


def _make_cell_notification(
    cell_id: CellId_t,
    *,
    output: CellOutput | None = None,
    status: RuntimeStateType = "idle",
    console: list[CellOutput] | None = None,
) -> CellNotification:
    """Create a CellNotification with sensible defaults."""
    return CellNotification(
        cell_id=cell_id,
        status=status,
        output=output,
        console=console or [],
        timestamp=0,
    )


def _build_code_hash_to_cell_id_mapping(
    session: NotebookSessionV1,
) -> dict[str, CellId_t]:
    """Helper to build code_hash to cell_id mapping for tests."""
    mapping: dict[str, CellId_t] = {}
    for cell in session["cells"]:
        if cell["code_hash"] is not None:
            mapping[cell["code_hash"]] = CellId_t(cell["id"])
    return mapping


def test_serialize_basic_session(session_view: SessionView):
    """Test serialization of a basic session with a single cell with data output"""
    view = session_view
    view.cell_notifications[CELL1] = _make_cell_notification(
        CELL1,
        output=CellOutput(
            channel=CellChannel.OUTPUT,
            mimetype="text/plain",
            data="Hello, world!",
        ),
    )
    view.last_executed_code[CELL1] = "print('Hello, world!')"

    result = serialize_session_view(
        view, cell_ids=[CELL1], drop_virtual_file_outputs=False
    )
    snapshot("basic_session.json", json.dumps(result, indent=2))


def test_serialize_session_with_error(session_view: SessionView):
    """Test serialization of a session with an error output"""
    view = session_view
    view.cell_notifications[CELL1] = _make_cell_notification(
        CELL1,
        output=CellOutput(
            channel=CellChannel.MARIMO_ERROR,
            mimetype="application/vnd.marimo+error",
            data=[UnknownError(msg="Something went wrong")],
        ),
    )
    view.last_executed_code[CELL1] = (
        "raise RuntimeError('Something went wrong')"
    )

    result = serialize_session_view(
        view, cell_ids=[CELL1], drop_virtual_file_outputs=False
    )
    snapshot("error_session.json", json.dumps(result, indent=2))


@pytest.mark.parametrize("dictionary", [False, True])
def test_exception_type_survives_cache_round_trip(
    session_view: SessionView, *, dictionary: bool
) -> None:
    error = MarimoExceptionRaisedError(
        msg="bad value",
        exception_type="ValueError",
        raising_cell=None,
    )
    session_view.cell_notifications[CELL1] = _make_cell_notification(
        CELL1,
        output=CellOutput.errors(
            [asdict(error) if dictionary else error],  # type: ignore[list-item]
        ),
    )
    session_view.last_executed_code[CELL1] = "raise ValueError('bad value')"
    saved = serialize_session_view(
        session_view, [CELL1], drop_virtual_file_outputs=False
    )
    assert saved["cells"][0]["outputs"] == [
        {
            "type": "error",
            "ename": "ValueError",
            "evalue": "bad value",
            "traceback": [],
        }
    ]
    restored = deserialize_session(
        saved, _build_code_hash_to_cell_id_mapping(saved)
    )
    output = restored.cell_notifications[CELL1].output
    assert output is not None
    assert output.data == [error]


@pytest.mark.parametrize("dictionary", [False, True])
@pytest.mark.parametrize("traceback_format", ["text", "html"])
def test_error_evidence_survives_cache_round_trip(
    session_view: SessionView, *, dictionary: bool, traceback_format: str
) -> None:
    code = "raise ValueError('failed code')"
    traceback = (
        '<span class="codehilite"><pre>ValueError: failed code\n</pre></span>'
    )
    error = MarimoExceptionRaisedError(
        msg="failed code",
        exception_type="ValueError",
        raising_cell=None,
        traceback=traceback,
    )
    output = CellOutput.errors(
        [asdict(error) if dictionary else error],  # type: ignore[list-item]
        code=code,
    )
    session_view.add_notification(
        _make_cell_notification(
            CELL1,
            output=output,
            console=[
                CellOutput(
                    channel=CellChannel.STDERR,
                    mimetype="application/vnd.marimo+traceback",
                    data=traceback,
                    code=code,
                    traceback_format=traceback_format,  # type: ignore[arg-type]
                )
            ],
        )
    )
    session_view.add_notification(
        CellNotification(cell_id=CELL1, status="queued")
    )
    session_view.last_executed_code[CELL1] = "newer code"
    saved = serialize_session_view(
        session_view, [CELL1], drop_virtual_file_outputs=False
    )
    saved_error = saved["cells"][0]["outputs"][0]
    assert saved_error["type"] == "error"
    assert saved_error["code"] == code
    assert saved_error["traceback"] == [traceback]
    restored = deserialize_session(
        saved, _build_code_hash_to_cell_id_mapping(saved)
    )
    notification = restored.cell_notifications[CELL1]
    assert notification.output is not None
    assert notification.output.code == code
    assert notification.output.data == [error]
    assert isinstance(notification.console, list)
    assert notification.console[0].code == code
    assert notification.console[0].data == traceback
    assert notification.console[0].traceback_format == traceback_format


@pytest.mark.parametrize(
    ("entries", "expected"),
    [
        ([], None),
        (["Traceback", "ValueError: bad"], "Traceback\nValueError: bad"),
        (["Traceback\n", "ValueError: bad"], "Traceback\nValueError: bad"),
        (["<pre>ValueError: bad\n</pre>"], "<pre>ValueError: bad\n</pre>"),
        ("<pre>ValueError: bad\n</pre>", "<pre>ValueError: bad\n</pre>"),
    ],
)
def test_restored_legacy_traceback_preserves_boundaries(
    session_view: SessionView,
    entries: list[str] | str,
    expected: str | None,
) -> None:
    session_view.cell_notifications[CELL1] = _make_cell_notification(
        CELL1, output=CellOutput.errors([UnknownError(msg="bad")])
    )
    session_view.last_executed_code[CELL1] = "legacy code"
    saved = serialize_session_view(
        session_view, [CELL1], drop_virtual_file_outputs=False
    )
    error = saved["cells"][0]["outputs"][0]
    assert error["type"] == "error"
    error["ename"] = "exception"
    error["traceback"] = entries  # type: ignore[typeddict-item]
    restored = deserialize_session(
        saved, _build_code_hash_to_cell_id_mapping(saved)
    )
    output = restored.cell_notifications[CELL1].output
    assert output is not None
    assert output.code is msgspec.UNSET
    assert isinstance(output.data, list)
    assert isinstance(output.data[0], MarimoExceptionRaisedError)
    assert output.data[0].exception_type == "exception"
    assert output.data[0].traceback == expected


def test_serialize_session_with_console(session_view: SessionView):
    """Test serialization of a session with console output"""
    view = session_view
    view.cell_notifications[CELL1] = _make_cell_notification(
        CELL1,
        console=[
            CellOutput(
                channel=CellChannel.STDOUT,
                mimetype="text/plain",
                data="stdout message",
            ),
            CellOutput(
                channel=CellChannel.STDERR,
                mimetype="text/plain",
                data="stderr message",
            ),
        ],
    )
    view.last_executed_code[CELL1] = "print('test')"

    result = serialize_session_view(
        view, cell_ids=[CELL1], drop_virtual_file_outputs=False
    )
    snapshot("console_session.json", json.dumps(result, indent=2))


def test_export_orders_execution_and_callback_writes_before_merging(
    session_view: SessionView,
) -> None:
    def write(data: str, timestamp: float) -> CellOutput:
        return CellOutput(CellChannel.STDOUT, "text/plain", data, timestamp)

    session_view.add_notification(
        CellNotification(CELL1, console=[write("A", 1), write("C", 3)])
    )
    session_view.add_notification(
        CallbackOutputNotification(CELL1, [write("B", 2)])
    )
    for include_callbacks, expected in [(True, "ABC"), (False, "AC")]:
        saved = serialize_session_view(
            session_view,
            [CELL1],
            for_display=include_callbacks,
            drop_virtual_file_outputs=False,
        )
        assert [row["text"] for row in saved["cells"][0]["console"]] == [
            expected
        ]


def test_export_keeps_callback_between_writes_with_the_same_timestamp(
    session_view: SessionView,
) -> None:
    def write(data: str) -> CellOutput:
        return CellOutput(CellChannel.STDOUT, "text/plain", data, 1)

    session_view.add_notification(CellNotification(CELL1, console=write("A")))
    session_view.add_notification(
        CallbackOutputNotification(CELL1, [write("B")])
    )
    session_view.add_notification(CellNotification(CELL1, console=write("C")))

    assert [
        entry.data
        for entry in session_view.cell_console(CELL1, include_callbacks=True)
    ] == ["ABC"]


@pytest.mark.parametrize(
    ("producing_source", "next_source", "errored", "export_previous"),
    [
        ("1+1", "1+1", False, True),
        ("1+1", "3+3", False, False),
        (None, "3+3", False, False),
        ("raise ValueError", "3+3", True, False),
    ],
)
def test_pending_export_reopens_only_results_of_its_source(
    session_view: SessionView,
    tmp_path: Path,
    producing_source: str | None,
    next_source: str,
    errored: bool,
    export_previous: bool,
) -> None:
    output = (
        CellOutput.errors([UnknownError("old error")], code="raise ValueError")
        if errored
        else CellOutput(CellChannel.OUTPUT, "text/plain", "2")
    )
    if producing_source is not None:
        session_view.add_control_request(
            ExecuteCellsCommand([ExecuteCellCommand(CELL1, producing_source)])
        )
    session_view.add_notification(
        ExecutionNotification(
            "first", CELL1, "run", "planned", code=producing_source
        )
    )
    session_view.add_notification(
        CellNotification(
            CELL1,
            execution_id="first",
            output=output,
            console=CellOutput.stdout("first run"),
        )
    )
    session_view.add_control_request(
        ExecuteCellsCommand([ExecuteCellCommand(CELL1, next_source)])
    )
    before_planning = serialize_session_view(
        session_view, [CELL1], drop_virtual_file_outputs=True
    )["cells"][0]
    assert (before_planning["outputs"], before_planning["console"]) == ([], [])
    session_view.add_notification(
        ExecutionNotification(
            "second", CELL1, "run", "planned", code=next_source
        )
    )
    session_view.add_notification(
        CellNotification(
            CELL1, execution_id="second", console=CellOutput.stdout("running")
        )
    )
    assert session_view.get_cell_outputs([CELL1]) == {CELL1: output}
    for for_display in (True, False):
        saved = serialize_session_view(
            session_view,
            [CELL1],
            for_display=for_display,
            drop_virtual_file_outputs=False,
        )
        [cell] = saved["cells"]
        assert cell["code_hash"] == _hash_code(next_source)
        assert [entry["text"] for entry in cell["console"]] == ["running"]
        path = tmp_path / "notebook.py"
        cache = get_session_cache_file(path)
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(saved))
        restored = SessionCacheManager(
            SessionView(), _make_document(CELL1), path, 1
        ).read_session_view(
            SessionCacheKey(
                codes=(next_source,),
                marimo_version=__version__,
                cell_ids=(CELL1,),
            )
        )
        assert [
            entry.data
            for entry in restored.cell_console(CELL1, include_callbacks=False)
        ] == ["running"]
        result = restored.current_execution_output(CELL1)
        if for_display and export_previous:
            assert result is not None
            assert result.data == "2"
        else:
            assert result is None

    # Submitting another version before its first plan must not relabel restored stdout.
    restored.add_control_request(
        ExecuteCellsCommand([ExecuteCellCommand(CELL1, "edited")])
    )
    resaved = serialize_session_view(
        restored, [CELL1], drop_virtual_file_outputs=True
    )
    assert resaved["cells"] == [
        {
            "id": CELL1,
            "code_hash": _hash_code("edited"),
            "outputs": [],
            "console": [],
        }
    ]


@pytest.mark.parametrize("with_source", [True, False])
@pytest.mark.parametrize("submit_before_first_plan", [True, False])
def test_late_result_after_file_save_cannot_be_exported_as_the_saved_code(
    session_view: SessionView,
    monkeypatch: pytest.MonkeyPatch,
    *,
    with_source: bool,
    submit_before_first_plan: bool,
) -> None:
    # Same AST, different line numbers and exact source hashes.
    before = "import sys\nprint(sys._getframe().f_lineno)"
    after = "import sys\n\nprint(sys._getframe().f_lineno)"
    monkeypatch.setattr(
        kernel_execution, "get_mode", lambda: "edit" if with_source else "run"
    )
    monkeypatch.setattr(
        kernel_execution,
        "broadcast_notification",
        session_view.add_notification,
    )

    def plan(code: str) -> str:
        return kernel_execution.ExecutionAttempt.plan(CELL1, code).id

    def publish(execution: str, value: str) -> None:
        session_view.add_notification(
            CellNotification(
                CELL1,
                execution_id=execution,
                output=CellOutput(CellChannel.OUTPUT, "text/plain", value),
                console=CellOutput.stdout(value),
            )
        )

    def reopened(for_display: bool) -> tuple[object, list[str]]:
        stored = serialize_session_view(
            session_view,
            [CELL1],
            for_display=for_display,
            drop_virtual_file_outputs=False,
        )
        document_hash = _hash_code(after)
        assert document_hash is not None
        restored = deserialize_session(stored, {document_hash: CELL1})
        cell = restored.cell_notifications[CELL1]
        return (
            cell.output.data if cell.output else None,
            [
                str(entry.data)
                for entry in restored.cell_console(
                    CELL1, include_callbacks=for_display
                )
            ],
        )

    session_view.add_control_request(
        ExecuteCellsCommand([ExecuteCellCommand(CELL1, before)])
    )
    if not submit_before_first_plan:
        first = plan(before)
    session_view.add_control_request(
        SyncGraphCommand(cells={CELL1: after}, run_ids=[CELL1], delete_ids=[])
    )
    if submit_before_first_plan:
        first = plan(before)
    publish(first, "2")
    for mode in (True, False):
        assert reopened(mode) == (None, [])

    publish(plan(after), "3")
    for mode in (True, False):
        assert reopened(mode) == ("3", ["3"])

    # A dependent can rerun without a fresh user submission for this cell.
    publish(plan(after), "3 again")
    for mode in (True, False):
        assert reopened(mode) == ("3 again", ["3 again"])


def test_export_retains_callbacks_and_excludes_debugger_output(
    session_view: SessionView,
) -> None:
    callback = CellOutput.stdout("callback")
    session_view.add_notification(
        PdbOutputNotification(CELL1, [CellOutput.stdout("debugger")])
    )
    assert session_view.is_empty()
    session_view.add_notification(
        CallbackOutputNotification(CELL1, [callback])
    )
    assert not session_view.is_empty()
    assert session_view.get_cell_console_outputs([CELL1]) == {
        CELL1: [callback]
    }

    export = serialize_session_view(
        session_view,
        [CELL1],
        for_display=True,
        drop_virtual_file_outputs=False,
    )
    assert export["cells"] == [
        {
            "id": CELL1,
            "code_hash": None,
            "outputs": [],
            "console": [
                {
                    "type": "stream",
                    "name": "stdout",
                    "text": "callback",
                    "mimetype": "text/plain",
                }
            ],
        }
    ]
    cache = serialize_session_view(
        session_view, [CELL1], drop_virtual_file_outputs=True
    )
    assert cache["cells"] == [
        {"id": CELL1, "code_hash": None, "outputs": [], "console": []}
    ]


def test_serialize_session_with_mime_bundle(session_view: SessionView):
    """Test serialization of a session with a mime bundle output"""
    view = session_view
    view.cell_notifications[CELL1] = _make_cell_notification(
        CELL1,
        output=CellOutput(
            channel=CellChannel.OUTPUT,
            mimetype="application/vnd.marimo+mimebundle",
            data={
                "text/plain": "Hello",
                "text/html": "<b>Hello</b>",
            },
        ),
    )
    view.last_executed_code[CELL1] = "HTML('Hello')"

    result = serialize_session_view(
        view, cell_ids=[CELL1], drop_virtual_file_outputs=False
    )
    snapshot("mime_bundle_session.json", json.dumps(result, indent=2))


def test_serialize_notebook_basic(session_view: SessionView):
    """Test serialization of a SessionView to a Notebook with basic cell"""
    view = session_view
    cell_manager = CellManager()

    cell_manager.register_cell(
        cell_id=CELL1,
        code="print('Hello, world!')",
        name="my_cell",
        config=CellConfig(column=1, disabled=False, hide_code=True),
    )

    view.cell_notifications[CELL1] = _make_cell_notification(
        CELL1,
        output=CellOutput(
            channel=CellChannel.OUTPUT,
            mimetype="text/plain",
            data="Hello, world!",
        ),
    )
    view.last_executed_code[CELL1] = "print('Hello, world!')"

    result = serialize_notebook(view, cell_manager)

    assert result["version"] == "1"
    assert result["metadata"]["marimo_version"] == __version__
    assert len(result["cells"]) == 1

    cell = result["cells"][0]
    assert cell["id"] == "cell1"
    assert cell["code"] == "print('Hello, world!')"
    assert cell["name"] == "my_cell"
    assert cell["config"]["column"] == 1
    assert cell["config"]["disabled"] is False
    assert cell["config"]["hide_code"] is True


def test_serialize_notebook_multiple_cells(session_view: SessionView):
    """Test serialization of a SessionView to a Notebook with multiple cells"""
    view = session_view
    cell_manager = CellManager()

    cell_manager.register_cell(
        cell_id=CELL1,
        code="x = 1",
        name="setup",
        config=CellConfig(column=0, disabled=False),
    )

    cell_manager.register_cell(
        cell_id=CELL2,
        code="print(x + 1)",
        name="output",
        config=CellConfig(column=1, hide_code=True),
    )

    view.cell_notifications[CELL1] = _make_cell_notification(CELL1)
    view.last_executed_code[CELL1] = "x = 1"

    view.cell_notifications[CELL2] = _make_cell_notification(
        CELL2,
        output=CellOutput(
            channel=CellChannel.OUTPUT,
            mimetype="text/plain",
            data="2",
        ),
    )
    view.last_executed_code[CELL2] = "print(x + 1)"

    result = serialize_notebook(view, cell_manager)

    assert len(result["cells"]) == 2

    cell1 = result["cells"][0]
    assert cell1["id"] == "cell1"
    assert cell1["code"] == "x = 1"
    assert cell1["name"] == "setup"
    assert cell1["config"]["column"] == 0
    assert cell1["config"]["disabled"] is False

    cell2 = result["cells"][1]
    assert cell2["id"] == "cell2"
    assert cell2["code"] == "print(x + 1)"
    assert cell2["name"] == "output"
    assert cell2["config"]["column"] == 1
    assert cell2["config"]["hide_code"] is True


def test_serialize_notebook_multiple_cells_not_top_down(
    session_view: SessionView,
):
    """Test serializing an "out-of-order" notebook.

    Serialize a notebook in which the topological sort
    is different from the notebook order. Make sure
    the serialized notebook is in notebook order.
    """

    view = session_view
    cell_manager = CellManager()

    cell_manager.register_cell(
        cell_id=CELL1,
        code="print(x + 1)",
        name="output",
        config=CellConfig(column=1, hide_code=True),
    )

    cell_manager.register_cell(
        cell_id=CELL2,
        code="x = 2",
        name="setup",
        config=CellConfig(column=0, disabled=False),
    )

    view.cell_notifications[CELL2] = _make_cell_notification(CELL2)
    view.last_executed_code[CELL2] = "x = 1"

    view.cell_notifications[CELL1] = _make_cell_notification(
        CELL1,
        output=CellOutput(
            channel=CellChannel.OUTPUT,
            mimetype="text/plain",
            data="2",
        ),
    )
    view.last_executed_code[CELL1] = "print(x + 1)"

    result = serialize_notebook(view, cell_manager)

    assert len(result["cells"]) == 2

    cell1 = result["cells"][0]
    assert cell1["id"] == "cell1"
    assert cell1["code"] == "print(x + 1)"
    assert cell1["name"] == "output"
    assert cell1["config"]["column"] == 1
    assert cell1["config"]["hide_code"] is True

    cell2 = result["cells"][1]
    assert cell2["id"] == "cell2"
    assert cell2["code"] == "x = 1"
    assert cell2["name"] == "setup"
    assert cell2["config"]["column"] == 0
    assert cell2["config"]["disabled"] is False


def test_serialize_notebook_empty_code(session_view: SessionView):
    """Test serialization when cells have no executed code"""
    view = session_view
    cell_manager = CellManager()

    cell_manager.register_cell(
        cell_id=CELL1,
        code="# Original code",
        name="empty_cell",
        config=CellConfig(),
    )

    # Add to session view but without executed code
    view.cell_notifications[CELL1] = _make_cell_notification(CELL1)
    # No entry in last_executed_code

    result = serialize_notebook(view, cell_manager)

    assert len(result["cells"]) == 1
    cell = result["cells"][0]
    assert cell["id"] == "cell1"
    assert (
        cell["code"] == ""
    )  # Should default to empty string from last_executed_code
    assert cell["name"] == "empty_cell"
    assert cell["config"]["column"] is None
    assert cell["config"]["disabled"] is False  # Default value
    assert cell["config"]["hide_code"] is False  # Default value


def test_serialize_notebook_no_cells(session_view: SessionView):
    """Test serialization of an empty SessionView"""
    view = session_view
    cell_manager = CellManager()

    result = serialize_notebook(view, cell_manager)

    assert result["version"] == "1"
    assert result["metadata"]["marimo_version"] == __version__
    assert len(result["cells"]) == 0


# TODO(akshayka): Reconcile this test with
# https://github.com/marimo-team/marimo/pull/5377. It appears we
# need to serialize notebook based on the cell manager not
# session view in order to get correct ordering of cells.
@pytest.mark.xfail(
    reason="Unclear how to serialize a notebook when "
    "the cell manager's view of cells differs from the session view. "
    "The session view doesn't know the order of cells in the notebook."
)
def test_serialize_notebook_missing_cell_data(session_view: SessionView):
    """Test serialization when cell exists in SessionView but not in CellManager"""
    view = session_view
    cell_manager = CellManager()

    # Add cell to session view but don't register it with cell manager
    cell_id = CellId_t("orphan_cell")
    view.cell_notifications[cell_id] = _make_cell_notification(
        cell_id,
        output=CellOutput(
            channel=CellChannel.OUTPUT,
            mimetype="text/plain",
            data="orphan output",
        ),
    )
    view.last_executed_code[cell_id] = "print('orphan')"

    result = serialize_notebook(view, cell_manager)

    assert len(result["cells"]) == 1
    cell = result["cells"][0]
    assert cell["id"] == "orphan_cell"
    assert cell["code"] == "print('orphan')"
    assert cell["name"] is None  # Should be None due to missing cell data
    assert cell["config"]["column"] is None
    assert cell["config"]["disabled"] is None
    assert cell["config"]["hide_code"] is None


def test_session_round_trip_drops_dangling_virtual_file_urls(
    session_view: SessionView,
):
    # Regression: https://github.com/marimo-team/marimo/issues/9273.
    # A `./@file/...` URL in cached HTML output points at a per-process
    # buffer that won't exist on the next kernel; the URL must not
    # survive the on-disk cache round-trip.
    html = (
        '<marimo-anywidget data-name="Counter">'
        '<img src="./@file/4-abcd1234.png">'
        "</marimo-anywidget>"
    )
    view = session_view
    view.cell_notifications[CELL1] = _make_cell_notification(
        CELL1,
        output=CellOutput(
            channel=CellChannel.OUTPUT,
            mimetype="text/html",
            data=html,
        ),
    )
    view.last_executed_code[CELL1] = "widget"

    serialized = serialize_session_view(
        view, cell_ids=[CELL1], drop_virtual_file_outputs=True
    )
    code_hash_to_cell_id = _build_code_hash_to_cell_id_mapping(serialized)
    restored = deserialize_session(serialized, code_hash_to_cell_id)

    assert restored.cell_notifications[CELL1].output is None


def test_session_round_trip_drops_nested_virtual_file_urls(
    session_view: SessionView,
):
    # `_references_virtual_file` recurses through dicts and lists — a mime
    # bundle where only one alternative carries the `./@file/` URL must
    # still trigger the drop.
    view = session_view
    view.cell_notifications[CELL1] = _make_cell_notification(
        CELL1,
        output=CellOutput(
            channel=CellChannel.OUTPUT,
            mimetype="application/vnd.marimo+mimebundle",
            data={
                "text/plain": "widget",
                "text/html": '<img src="./@file/4-abcd1234.png">',
            },
        ),
    )
    view.last_executed_code[CELL1] = "widget"

    serialized = serialize_session_view(
        view, cell_ids=[CELL1], drop_virtual_file_outputs=True
    )
    code_hash_to_cell_id = _build_code_hash_to_cell_id_mapping(serialized)
    restored = deserialize_session(serialized, code_hash_to_cell_id)

    assert restored.cell_notifications[CELL1].output is None


_WIDGET_HTML = (
    "<marimo-ui-element object-id='Hbol-0' random-id='r'>"
    "<marimo-anywidget "
    "data-initial-value='{&quot;model_id&quot;:&quot;abc123&quot;}' "
    "data-label='null' data-model-id='&quot;abc123&quot;'>"
    "</marimo-anywidget></marimo-ui-element>"
)
_VSTACK_WIDGET_HTML = (
    "<div style='display: flex;flex-direction: column'>"
    f'<span class="markdown">hello</span>{_WIDGET_HTML}</div>'
)


def _widget_output_view(view: SessionView, html: str) -> SessionView:
    view.cell_notifications[CELL1] = _make_cell_notification(
        CELL1,
        output=CellOutput(
            channel=CellChannel.OUTPUT,
            mimetype="text/html",
            data=html,
        ),
    )
    view.last_executed_code[CELL1] = "widget"
    return view


@pytest.mark.parametrize(
    "html",
    [
        _VSTACK_WIDGET_HTML,
        # `callout` escapes its child into an attribute value.
        Html(_WIDGET_HTML).callout().text,
        Html(_WIDGET_HTML).callout().callout().text,
    ],
    ids=["vstack", "callout", "nested-callout"],
)
def test_session_round_trip_drops_widget_model_outputs(
    session_view: SessionView, html: str
):
    # The output only names the widget's model id. A new kernel never
    # opens that model, so the replayed widget would show
    # "Model not found" instead of rendering.
    view = _widget_output_view(session_view, html)

    serialized = serialize_session_view(
        view, cell_ids=[CELL1], drop_virtual_file_outputs=True
    )
    code_hash_to_cell_id = _build_code_hash_to_cell_id_mapping(serialized)
    restored = deserialize_session(serialized, code_hash_to_cell_id)

    assert restored.cell_notifications[CELL1].output is None


def test_export_keeps_widget_model_outputs(session_view: SessionView):
    # Same-process exports embed the live model state next to the output.
    view = _widget_output_view(session_view, _VSTACK_WIDGET_HTML)

    serialized = serialize_session_view(
        view, cell_ids=[CELL1], drop_virtual_file_outputs=False
    )

    assert serialized["cells"][0]["outputs"] == [
        {"type": "data", "data": {"text/html": _VSTACK_WIDGET_HTML}}
    ]


def test_drop_virtual_file_outputs_ignores_literal_prefix_in_text(
    session_view: SessionView,
):
    # The check is anchored to the full URL shape (`./@file/<digits>-`),
    # so plain text that happens to mention the prefix must not trigger
    # the drop.
    view = session_view
    view.cell_notifications[CELL1] = _make_cell_notification(
        CELL1,
        output=CellOutput(
            channel=CellChannel.OUTPUT,
            mimetype="text/plain",
            data="marimo stores virtual files under ./@file/ on the server",
        ),
    )
    view.last_executed_code[CELL1] = "print('docs')"

    serialized = serialize_session_view(
        view, cell_ids=[CELL1], drop_virtual_file_outputs=True
    )
    code_hash_to_cell_id = _build_code_hash_to_cell_id_mapping(serialized)
    restored = deserialize_session(serialized, code_hash_to_cell_id)

    restored_output = restored.cell_notifications[CELL1].output
    assert restored_output is not None
    assert restored_output.data == (
        "marimo stores virtual files under ./@file/ on the server"
    )


def test_references_virtual_file_handles_cyclic_data():
    # A self-referencing dict or list must return False cleanly rather
    # than raising RecursionError — the check is purely defensive, but
    # a serializer that blows the stack is a poor failure mode for code
    # that just decides whether to drop URLs.
    cyclic_dict: dict[str, object] = {}
    cyclic_dict["self"] = cyclic_dict
    assert _references_virtual_file(cyclic_dict) is False

    cyclic_list: list[object] = []
    cyclic_list.append(cyclic_list)
    assert _references_virtual_file(cyclic_list) is False

    # Cycle through a nested structure still detects the URL when present.
    leaf: dict[str, object] = {"html": '<img src="./@file/4-abcd1234.png">'}
    leaf["self"] = leaf
    assert _references_virtual_file(leaf) is True


def test_drop_virtual_file_outputs_preserves_unrelated_outputs(
    session_view: SessionView,
):
    # The drop is targeted: outputs without a virtual-file URL must pass
    # through even when `drop_virtual_file_outputs=True`.
    view = session_view
    view.cell_notifications[CELL1] = _make_cell_notification(
        CELL1,
        output=CellOutput(
            channel=CellChannel.OUTPUT,
            mimetype="text/html",
            data="<b>Hello</b>",
        ),
    )
    view.last_executed_code[CELL1] = "HTML('Hello')"

    serialized = serialize_session_view(
        view, cell_ids=[CELL1], drop_virtual_file_outputs=True
    )
    code_hash_to_cell_id = _build_code_hash_to_cell_id_mapping(serialized)
    restored = deserialize_session(serialized, code_hash_to_cell_id)

    restored_output = restored.cell_notifications[CELL1].output
    assert restored_output is not None
    assert restored_output.data == "<b>Hello</b>"


def test_deserialize_basic_session():
    """Test deserialization of a basic session"""
    session = NotebookSessionV1(
        version="1",
        metadata={"marimo_version": "1.0.0"},
        cells=[
            {
                "id": "cell1",
                "code_hash": "123",
                "outputs": [
                    {
                        "type": "data",
                        "data": {"text/plain": "Hello, world!"},
                    }
                ],
                "console": [],
            }
        ],
    )

    code_hash_to_cell_id = _build_code_hash_to_cell_id_mapping(session)
    view = deserialize_session(session, code_hash_to_cell_id)
    assert CellId_t("cell1") in view.cell_notifications
    cell = view.cell_notifications[CellId_t("cell1")]
    assert cell.output is not None
    assert cell.output.channel == CellChannel.OUTPUT
    assert cell.output.mimetype == "text/plain"
    assert cell.output.data == "Hello, world!"


def test_deserialize_session_with_error():
    """Test deserialization of a session with an error"""
    session = NotebookSessionV1(
        version=1,
        metadata={"marimo_version": "1.0.0"},
        cells=[
            {
                "id": "cell1",
                "code_hash": "123",
                "outputs": [
                    {
                        "type": "error",
                        "ename": "RuntimeError",
                        "evalue": "Something went wrong",
                        "traceback": [],
                    }
                ],
                "console": [],
            }
        ],
    )

    code_hash_to_cell_id = _build_code_hash_to_cell_id_mapping(session)
    view = deserialize_session(session, code_hash_to_cell_id)
    assert "cell1" in view.cell_notifications
    cell = view.cell_notifications["cell1"]
    assert cell.output is not None
    assert cell.output.channel == CellChannel.MARIMO_ERROR
    assert cell.output.mimetype == "application/vnd.marimo+error"
    assert isinstance(cell.output.data, list)
    error = cell.output.data[0]
    assert isinstance(error, MarimoExceptionRaisedError)
    assert error.msg == "Something went wrong"


def test_deserialize_session_with_console():
    """Test deserialization of a session with console output"""
    session = NotebookSessionV1(
        version=1,
        metadata={"marimo_version": "1.0.0"},
        cells=[
            {
                "id": "cell1",
                "code_hash": "123",
                "outputs": [],
                "console": [
                    {
                        "type": "stream",
                        "name": "stdout",
                        "text": "stdout message",
                    },
                    {
                        "type": "stream",
                        "name": "stderr",
                        "text": "stderr message",
                    },
                ],
            }
        ],
    )

    code_hash_to_cell_id = _build_code_hash_to_cell_id_mapping(session)
    view = deserialize_session(session, code_hash_to_cell_id)
    assert "cell1" in view.cell_notifications
    cell = view.cell_notifications["cell1"]
    assert isinstance(cell.console, list)
    assert len(cell.console) == 2
    console_outputs = cell.console
    assert console_outputs[0].channel == CellChannel.STDOUT
    assert console_outputs[0].data == "stdout message"
    assert console_outputs[0].mimetype == "text/plain"
    assert console_outputs[1].channel == CellChannel.STDERR
    assert console_outputs[1].data == "stderr message"
    assert console_outputs[1].mimetype == "text/plain"


def test_deserialize_session_discards_cached_password_response():
    session = NotebookSessionV1(
        version="1",
        metadata={"marimo_version": "0.23.0"},
        cells=[
            {
                "id": "cell1",
                "code_hash": "123",
                "outputs": [],
                "console": [
                    {
                        "type": "stream",
                        "name": "stdout",
                        "text": "Password: cached-secret\n",
                        "mimetype": "text/password",
                    },
                    {
                        "type": "stream",
                        "name": "stdout",
                        "text": "Name: marimo\n",
                        "mimetype": "text/plain",
                    },
                ],
            }
        ],
    )

    view = deserialize_session(session, {"123": CELL1})
    restored = serialize_session_view(
        view, [CELL1], drop_virtual_file_outputs=True
    )
    assert restored["cells"][0]["console"] == [
        {
            "type": "stream",
            "name": "stdout",
            "text": "Name: marimo\n",
            "mimetype": "text/plain",
        }
    ]


async def _wait_for_cache_cycle(view: SessionView) -> None:
    checked = asyncio.Event()
    needs_export = view.needs_export

    def observe_check(export_type: ExportType) -> bool:
        result = needs_export(export_type)
        if export_type == "session":
            checked.set()
        return result

    with patch.object(view, "needs_export", observe_check):
        async with asyncio.timeout(5):
            await checked.wait()
            checked.clear()
            # The next check starts only after any pending write finishes.
            await checked.wait()


async def test_session_cache_writer(session_view: SessionView, tmp_path: Path):
    view = session_view
    doc = _make_document(CELL1)
    view.cell_notifications[CELL1] = _make_cell_notification(
        CELL1,
        output=CellOutput(
            channel=CellChannel.OUTPUT,
            mimetype="text/plain",
            data="test data",
        ),
    )

    path = tmp_path / "session.json"
    writer = SessionCacheWriter(view, doc, path, interval=0.01)
    writer.start()
    try:
        await _wait_for_cache_cycle(view)
        assert path.exists()
        data = json.loads(path.read_text())
        assert len(data["cells"]) == 1
        assert data["cells"][0]["id"] == "cell1"
    finally:
        await writer.stop(timeout=5)


async def test_session_cache_writer_no_writes(
    session_view: SessionView, tmp_path: Path
):
    view = session_view
    doc = _make_document()
    view.mark_auto_export_session()
    path = tmp_path / "session.json"
    writer = SessionCacheWriter(view, doc, path, interval=0.01)
    writer.start()
    try:
        await _wait_for_cache_cycle(view)
        assert not path.exists()

        view._touch()
        await _wait_for_cache_cycle(view)
        assert path.exists()
        assert json.loads(path.read_text())["cells"] == []
    finally:
        await writer.stop(timeout=5)


def test_get_session_cache_file():
    is_windows = sys.platform == "win32"
    # Linux path
    if not is_windows:
        path = Path("/path/to/notebook.py")
        cache_file = get_session_cache_file(path)
        assert cache_file == Path(
            "/path/to/__marimo__/session/notebook.py.json"
        )
    else:
        # Windows path
        path = Path("C:\\path\\to\\notebook.py")
        cache_file = get_session_cache_file(path)
        assert cache_file == Path(
            "C:\\path\\to\\__marimo__\\session\\notebook.py.json"
        )


def test_get_session_cache_file_with_pycache_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    prefix = tmp_path / "prefix"
    monkeypatch.setattr("sys.pycache_prefix", str(prefix))

    path = tmp_path / "app" / "notebooks" / "notebook.py"
    cache_file = get_session_cache_file(path)
    relative_parent = Path(*path.parent.parts[1:])  # strip root
    assert cache_file == (
        prefix
        / relative_parent
        / "__marimo__"
        / "session"
        / "notebook.py.json"
    )


def test_hash_code():
    """Test _hash_code function"""
    assert _hash_code(None) is None
    assert _hash_code("print('hello')") == "e73b48e8e00d36304ea7204a0683c814"
    assert _hash_code("") is None


def test_deserialize_mime_bundle():
    """Test deserialization of a session with mime bundle output"""
    session = NotebookSessionV1(
        version=1,
        metadata={"marimo_version": "1.0.0"},
        cells=[
            {
                "id": "cell1",
                "code_hash": "123",
                "outputs": [
                    {
                        "type": "data",
                        "data": {
                            "text/plain": "Hello",
                            "text/html": "<b>Hello</b>",
                        },
                    }
                ],
                "console": [],
            }
        ],
    )

    code_hash_to_cell_id = _build_code_hash_to_cell_id_mapping(session)
    view = deserialize_session(session, code_hash_to_cell_id)
    assert "cell1" in view.cell_notifications
    cell = view.cell_notifications["cell1"]
    assert cell.output is not None
    assert cell.output.channel == CellChannel.OUTPUT
    assert cell.output.mimetype == "application/vnd.marimo+mimebundle"
    assert cell.output.data == {
        "text/plain": "Hello",
        "text/html": "<b>Hello</b>",
    }


def test_deserialize_empty_data():
    """Test deserialization of a session with empty data output"""
    session = NotebookSessionV1(
        version=1,
        metadata={"marimo_version": "1.0.0"},
        cells=[
            {
                "id": "cell1",
                "code_hash": "123",
                "outputs": [{"type": "data", "data": {}}],
                "console": [],
            }
        ],
    )

    code_hash_to_cell_id = _build_code_hash_to_cell_id_mapping(session)
    view = deserialize_session(session, code_hash_to_cell_id)
    assert "cell1" in view.cell_notifications
    cell = view.cell_notifications["cell1"]
    assert cell.output is None


def test_deserialize_error_with_traceback():
    """Test deserialization of a session with an error with a traceback"""
    tb = (
        '<span class="codehilite"><div class="highlight"><pre><span></span>'
        '<span class="gt">Traceback (most recent call last):</span>\n'
        '  File <span class="nb">&quot;/usr/local/lib/python3.12/site-packages/marimo/_runtime/executor.py&quot;</span>, line <span class="m">139</span>, in <span class="n">execute_cell</span>\n'
        '<span class="w">    </span><span class="k">return</span> <span class="nb">eval</span><span class="p">(</span><span class="n">cell</span><span class="o">.</span><span class="n">last_expr</span><span class="p">,</span> <span class="n">glbls</span><span class="p">)</span>\n'
        '<span class="w">           </span><span class="pm">^^^^^^^^^^^^^^^^^^^^^^^^^^^</span>\n'
        '  File <span class="nb">&quot;/tmp/marimo_46/__marimo__cell_eAXK_.py&quot;</span>, line <span class="m">1</span>, in <span class="n">&lt;module&gt;</span>\n'
        '<span class="w">    </span><span class="mi">1</span> <span class="o">/</span> <span class="mi">0</span>\n'
        '<span class="w">    </span><span class="pm">~~^~~</span>\n'
        '<span class="gr">ZeroDivisionError</span>: <span class="n">division by zero</span>\n'
        "</pre></div>\n</span>"
    )

    session = NotebookSessionV1(
        version="1",
        metadata={"marimo_version": "0.14.16"},
        cells=[
            {
                "id": "eAXK",
                "code_hash": "bc650f1a8070e8d0e7c0929302a5d2a6",
                "outputs": [
                    {
                        "type": "error",
                        "ename": "exception",
                        "evalue": "division by zero",
                        "traceback": [],
                    }
                ],
                "console": [
                    {
                        "type": "stream",
                        "name": "stderr",
                        "text": tb,
                    }
                ],
            }
        ],
    )

    code_hash_to_cell_id = _build_code_hash_to_cell_id_mapping(session)
    view = deserialize_session(session, code_hash_to_cell_id)
    assert "eAXK" in view.cell_notifications
    cell = view.cell_notifications["eAXK"]
    assert cell.output is not None
    assert cell.output.channel == CellChannel.MARIMO_ERROR
    assert cell.output.mimetype == "application/vnd.marimo+error"
    assert isinstance(cell.output.data, list)
    assert len(cell.output.data) == 1
    error = cell.output.data[0]
    assert isinstance(error, MarimoExceptionRaisedError)
    assert error.msg == "division by zero"
    assert error.exception_type == "exception"
    assert cell.console is not None
    assert isinstance(cell.console, list)
    assert len(cell.console) == 1
    console_output = cell.console[0]
    assert console_output.channel == CellChannel.STDERR
    assert console_output.mimetype == "application/vnd.marimo+traceback"
    assert console_output.data == tb


def test_deserialize_session_with_console_mimetype():
    """Test deserialization of a session with console output that has mimetype"""
    session = NotebookSessionV1(
        version=1,
        metadata={"marimo_version": "1.0.0"},
        cells=[
            {
                "id": "cell1",
                "code_hash": "123",
                "outputs": [],
                "console": [
                    {
                        "type": "stream",
                        "name": "stdout",
                        "text": "stdout message",
                        "mimetype": "text/html",
                    },
                    {
                        "type": "stream",
                        "name": "stderr",
                        "text": "stderr message",
                        "mimetype": "text/plain",
                    },
                ],
            }
        ],
    )

    code_hash_to_cell_id = _build_code_hash_to_cell_id_mapping(session)
    view = deserialize_session(session, code_hash_to_cell_id)
    assert "cell1" in view.cell_notifications
    cell = view.cell_notifications["cell1"]
    assert isinstance(cell.console, list)
    assert len(cell.console) == 2
    console_outputs = cell.console
    assert console_outputs[0].channel == CellChannel.STDOUT
    assert console_outputs[0].data == "stdout message"
    assert console_outputs[0].mimetype == "text/html"
    assert console_outputs[1].channel == CellChannel.STDERR
    assert console_outputs[1].data == "stderr message"
    assert console_outputs[1].mimetype == "text/plain"


def test_serialize_session_with_dict_error():
    """Test serialization of a session with a dictionary error"""
    view = SessionView()
    view.cell_notifications[CELL1] = _make_cell_notification(
        CELL1,
        output=CellOutput(
            channel=CellChannel.MARIMO_ERROR,
            mimetype="application/vnd.marimo+error",
            data=[
                {"type": "unknown", "msg": "Something went wrong"}
            ],  # Dictionary instead of Error object
        ),
    )
    view.last_executed_code[CELL1] = (
        "raise RuntimeError('Something went wrong')"
    )

    result = serialize_session_view(
        view, cell_ids=[CELL1], drop_virtual_file_outputs=False
    )
    assert len(result["cells"]) == 1
    assert len(result["cells"][0]["outputs"]) == 1
    assert result["cells"][0]["outputs"][0]["type"] == "error"
    assert result["cells"][0]["outputs"][0]["ename"] == "unknown"
    assert result["cells"][0]["outputs"][0]["evalue"] == "Something went wrong"


def test_serialize_session_with_mixed_error_formats(session_view: SessionView):
    """Test serialization of a session with mixed error formats (dict and object)"""
    view = session_view

    # Test with both dictionary and object error formats
    mixed_errors = [
        # Dictionary format error
        {
            "type": "exception",
            "exception_type": "ValueError",
            "msg": "Invalid value",
            "raising_cell": "cell1",
            "traceback": None,
        },
        # Object format error
        UnknownError(msg="Runtime error occurred", error_type="RuntimeError"),
    ]

    view.cell_notifications[CELL1] = _make_cell_notification(
        CELL1,
        output=CellOutput(
            channel=CellChannel.MARIMO_ERROR,
            mimetype="application/vnd.marimo+error",
            data=mixed_errors,
        ),
    )
    view.last_executed_code[CELL1] = "# code that causes mixed errors"

    result = serialize_session_view(
        view, cell_ids=[CELL1], drop_virtual_file_outputs=False
    )

    # Verify the error normalization worked correctly
    assert len(result["cells"]) == 1
    cell = result["cells"][0]
    assert len(cell["outputs"]) == 2

    # Check first error (dictionary with explicit no traceback)
    error1 = cell["outputs"][0]
    assert error1["type"] == "error"
    assert error1["ename"] == "ValueError"
    assert error1["evalue"] == "Invalid value"
    assert error1["traceback"] == []

    # Check second error (object format)
    error2 = cell["outputs"][1]
    assert error2["type"] == "error"
    assert error2["ename"] == "RuntimeError"
    assert error2["evalue"] == "Runtime error occurred"
    assert (
        error2["traceback"] == []
    )  # UnknownError doesn't have traceback by default

    snapshot("mixed_error_session.json", json.dumps(result, indent=2))


class TestSessionCacheManager:
    """Test SessionCacheManager functionality"""

    def test_init_without_path(self, session_view: SessionView):
        """Test initialization without path"""
        view = session_view
        doc = _make_document()
        manager = SessionCacheManager(view, doc, None, 0.1)
        manager.start()
        assert manager.session_cache_writer is None

    async def test_rename_path(self, session_view: SessionView):
        """Test renaming path updates writer"""
        view = session_view
        doc = _make_document()
        with tempfile.TemporaryDirectory() as tmpdir:
            old_path = Path(tmpdir) / "old.py"
            new_path = Path(tmpdir) / "new.py"

            manager = SessionCacheManager(view, doc, old_path, 0.1)
            manager.start()
            assert manager.session_cache_writer is not None
            old_writer = manager.session_cache_writer

            manager.rename_path(new_path)
            assert manager.session_cache_writer is not None
            assert manager.session_cache_writer != old_writer
            assert manager.path == new_path

    def test_read_session_view_no_path(self, session_view: SessionView):
        """Test reading session view without path"""
        view = session_view
        doc = _make_document()
        manager = SessionCacheManager(view, doc, None, 0.1)
        assert (
            manager.read_session_view(
                SessionCacheKey(codes=(), marimo_version="-1", cell_ids=())
            )
            == view
        )

    def test_read_session_view_no_cache(self, session_view: SessionView):
        """Test reading session view with no cache file"""
        view = session_view
        doc = _make_document()
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "notebook.py"
            manager = SessionCacheManager(view, doc, path, 0.1)
            assert (
                manager.read_session_view(
                    SessionCacheKey(codes=(), marimo_version="-1", cell_ids=())
                )
                == view
            )

    async def test_read_session_view_with_cache(
        self, session_view: SessionView
    ):
        """Test reading session view from cache file"""
        view = session_view
        doc = _make_document(CELL1)
        view.cell_notifications[CELL1] = _make_cell_notification(
            CELL1,
            output=CellOutput(
                channel=CellChannel.OUTPUT,
                mimetype="text/plain",
                data="test data",
            ),
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "notebook.py"
            cache_file = get_session_cache_file(path)
            cache_file.parent.mkdir(parents=True)

            # Write cache file
            data = serialize_session_view(
                view, cell_ids=[CELL1], drop_virtual_file_outputs=False
            )
            cache_file.write_text(json.dumps(data))

            # Read back
            manager = SessionCacheManager(SessionView(), doc, path, 0.1)
            loaded_view = manager.read_session_view(
                SessionCacheKey(
                    codes=(None,),
                    marimo_version=__version__,
                    cell_ids=(CELL1,),
                )
            )
            assert loaded_view.cell_notifications is not None

    @pytest.mark.parametrize(
        ("code", "rewrites"), [("a", False), ("edited", True)]
    )
    async def test_a_cache_that_was_read_is_not_written_back_unchanged(
        self, session_view: SessionView, code: str, rewrites: bool
    ):
        # The writer takes each cell's code hash from the code the session
        # ran, and a session that has just read its cache has run nothing.
        view = session_view
        doc = _make_document(CELL1)
        view.cell_notifications[CELL1] = _make_cell_notification(
            CELL1,
            output=CellOutput(
                channel=CellChannel.OUTPUT,
                mimetype="text/plain",
                data="test data",
            ),
        )
        view.add_control_request(
            ExecuteCellsCommand(
                execution_requests=[
                    ExecuteCellCommand(cell_id=CELL1, code="a")
                ]
            )
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "notebook.py"
            cache_file = get_session_cache_file(path)
            cache_file.parent.mkdir(parents=True)
            cache_file.write_text(
                json.dumps(
                    serialize_session_view(
                        view, cell_ids=[CELL1], drop_virtual_file_outputs=False
                    )
                )
            )

            manager = SessionCacheManager(SessionView(), doc, path, 0.1)
            loaded_view = manager.read_session_view(
                SessionCacheKey(
                    codes=(code,),
                    marimo_version=__version__,
                    cell_ids=(CELL1,),
                )
            )

            assert loaded_view.needs_export("session") is rewrites

    async def test_read_session_view_cache_miss_code(
        self, session_view: SessionView
    ):
        """Test reading session view from cache file"""
        view = session_view
        doc = _make_document(CELL1)
        view.cell_notifications[CELL1] = _make_cell_notification(
            CELL1,
            output=CellOutput(
                channel=CellChannel.OUTPUT,
                mimetype="text/plain",
                data="test data",
            ),
        )
        view.add_control_request(
            ExecuteCellsCommand(
                execution_requests=[
                    ExecuteCellCommand(cell_id=CELL1, code="a")
                ]
            )
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "notebook.py"
            cache_file = get_session_cache_file(path)
            cache_file.parent.mkdir(parents=True)

            # Write cache file
            data = serialize_session_view(
                view, cell_ids=[CELL1], drop_virtual_file_outputs=False
            )
            cache_file.write_text(json.dumps(data))

            # Read back
            manager = SessionCacheManager(SessionView(), doc, path, 0.1)
            loaded_view = manager.read_session_view(
                # foo != a, cache miss
                SessionCacheKey(
                    codes=("foo",),
                    marimo_version=__version__,
                    cell_ids=(CELL1,),
                )
            )
            assert not loaded_view.cell_notifications

    async def test_read_session_view_cache_miss_version(
        self, session_view: SessionView
    ):
        """Test reading session view from cache file"""
        view = session_view
        id1, id2 = CellId_t("1"), CellId_t("2")
        doc = _make_document(id1, id2)
        view.add_control_request(
            ExecuteCellsCommand(
                execution_requests=[
                    ExecuteCellCommand(cell_id=id1, code="a"),
                    ExecuteCellCommand(cell_id=id2, code="b"),
                ]
            )
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "notebook.py"
            cache_file = get_session_cache_file(path)
            cache_file.parent.mkdir(parents=True)

            # Write cache file
            data = serialize_session_view(
                view, cell_ids=[id1, id2], drop_virtual_file_outputs=False
            )
            cache_file.write_text(json.dumps(data))

            # Read back
            manager = SessionCacheManager(SessionView(), doc, path, 0.1)
            loaded_view = manager.read_session_view(
                SessionCacheKey(
                    codes=(
                        "a",
                        "b",
                    ),
                    marimo_version="-1",
                    cell_ids=(id1, id2),
                )
            )
            assert not loaded_view.cell_notifications

    async def test_read_session_view_cache_miss_script_metadata_hash(
        self, session_view: SessionView
    ):
        """Test reading session view from cache file."""
        view = session_view
        id1, id2 = CellId_t("1"), CellId_t("2")
        doc = _make_document(id1, id2)
        view.add_control_request(
            ExecuteCellsCommand(
                execution_requests=[
                    ExecuteCellCommand(cell_id=id1, code="a"),
                    ExecuteCellCommand(cell_id=id2, code="b"),
                ]
            )
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "notebook.py"
            cache_file = get_session_cache_file(path)
            cache_file.parent.mkdir(parents=True)

            data = serialize_session_view(
                view,
                cell_ids=[id1, id2],
                script_metadata_hash="old",
                drop_virtual_file_outputs=False,
            )
            cache_file.write_text(json.dumps(data))

            manager = SessionCacheManager(SessionView(), doc, path, 0.1)
            loaded_view = manager.read_session_view(
                SessionCacheKey(
                    codes=(
                        "a",
                        "b",
                    ),
                    marimo_version=__version__,
                    cell_ids=(id1, id2),
                    script_metadata_hash="new",
                )
            )
            assert not loaded_view.cell_notifications

    async def test_read_session_view_cache_hit(
        self, session_view: SessionView
    ):
        """Test reading session view from cache file"""
        view = session_view
        doc = _make_document(CELL1, CELL2)
        test_output = CellOutput(
            channel=CellChannel.OUTPUT,
            mimetype="text/plain",
            data="test data",
        )
        view.cell_notifications[CELL1] = _make_cell_notification(
            CELL1, output=test_output
        )
        view.cell_notifications[CELL2] = _make_cell_notification(
            CELL2, output=test_output
        )

        view.add_control_request(
            ExecuteCellsCommand(
                execution_requests=[
                    ExecuteCellCommand(cell_id=CELL1, code="a"),
                    ExecuteCellCommand(cell_id=CELL2, code="b"),
                ]
            )
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "notebook.py"
            cache_file = get_session_cache_file(path)
            cache_file.parent.mkdir(parents=True)

            # Write cache file
            data = serialize_session_view(
                view, cell_ids=[CELL1, CELL2], drop_virtual_file_outputs=False
            )
            cache_file.write_text(json.dumps(data))

            # Read back
            current = SessionView()
            progress = StartupProgressNotification(
                phase="starting-kernel", logs="", log_mode="replace"
            )
            current.add_notification(progress)
            manager = SessionCacheManager(current, doc, path, 0.1)
            loaded_view = manager.read_session_view(
                SessionCacheKey(
                    codes=(
                        "a",
                        "b",
                    ),
                    marimo_version=__version__,
                    cell_ids=(CELL1, CELL2),
                )
            )
            assert loaded_view is current
            assert loaded_view.startup_progress == progress
            # cache hit: codes and version match
            assert len(loaded_view.cell_notifications) == 2
            assert (
                serialize_session_view(
                    loaded_view,
                    [CELL1, CELL2],
                    drop_virtual_file_outputs=False,
                )["cells"]
                == data["cells"]
            )


@pytest.mark.parametrize("restored_id", [CELL1, CELL2])
def test_cached_outputs_survive_repeated_serialization(restored_id: CellId_t):
    view = SessionView()
    view.last_executed_code[CELL1] = "print(42)"
    view.cell_notifications[CELL1] = _make_cell_notification(
        CELL1,
        output=CellOutput(
            channel=CellChannel.OUTPUT, mimetype="text/plain", data="42"
        ),
        console=[
            CellOutput(
                channel=CellChannel.STDOUT, mimetype="text/plain", data="42\n"
            )
        ],
    )
    serialized = serialize_session_view(
        view, [CELL1], drop_virtual_file_outputs=True
    )
    code_hash = serialized["cells"][0]["code_hash"]
    assert code_hash is not None
    expected = [{**serialized["cells"][0], "id": restored_id}]
    for _ in range(3):
        view = deserialize_session(serialized, {code_hash: restored_id})
        assert view.last_executed_code == {}
        serialized = serialize_session_view(
            view, [restored_id], drop_virtual_file_outputs=True
        )
        assert serialized["cells"] == expected
    # Changed source must not inherit the old output, even at the same cell ID.
    changed_hash = _hash_code("print(43)")
    assert changed_hash is not None
    assert not deserialize_session(
        serialized, {changed_hash: restored_id}
    ).cell_notifications
    assert not deserialize_session(serialized, {}).cell_notifications


@pytest.mark.parametrize("code", ["print(43)", ""])
def test_execution_replaces_cached_output_hash(code: str):
    view = SessionView()
    view.last_executed_code[CELL1] = "print(42)"
    view.cell_notifications[CELL1] = _make_cell_notification(CELL1)
    view.last_executed_code[CELL2] = "other"
    view.cell_notifications[CELL2] = _make_cell_notification(CELL2)
    serialized = serialize_session_view(
        view, [CELL1, CELL2], drop_virtual_file_outputs=True
    )
    restored = deserialize_session(
        serialized, _build_code_hash_to_cell_id_mapping(serialized)
    )
    restored.add_control_request(
        ExecuteCellsCommand(
            execution_requests=[ExecuteCellCommand(cell_id=CELL1, code=code)]
        )
    )
    result = serialize_session_view(
        restored, [CELL1, CELL2], drop_virtual_file_outputs=True
    )
    assert result["cells"] == [
        {**serialized["cells"][0], "code_hash": _hash_code(code)},
        serialized["cells"][1],
    ]
