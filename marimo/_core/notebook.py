# Copyright 2026 Marimo. All rights reserved.
"""Notebook state and commands."""

from __future__ import annotations

import asyncio
import logging
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, overload

import msgspec
from msgspec import UNSET
from msgspec.structs import replace

from marimo._core import backend as be, model_requests, protocol
from marimo._core.document import Stale
from marimo._core.errors import (
    Conflict,
    Invalid,
    NoRuntime,
    NotFound,
    PreconditionFailed,
    Unsupported,
)
from marimo._core.executions import Executions, InputChanged, Released, Removed
from marimo._core.ids import mint
from marimo._core.result import Err, Ok, Result
from marimo._core.stream import RoutedEvent, snapshot_event, utcnow

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping, Sequence

    from marimo._core.analysis import Analyzer
    from marimo._core.document import (
        Changed,
        Document,
        DocumentCell,
    )
    from marimo._core.executions import Change
    from marimo._core.protocol.events import Body, RemovableBody, SnapshotBody
    from marimo._core.stream import Sink


LOGGER = logging.getLogger(__name__)


def _status(runtime: protocol.Runtime) -> str:
    match runtime.state:
        case protocol.RuntimeStarting():
            return "starting"
        case protocol.RuntimeReady():
            return "ready"
        case protocol.RuntimeStopping():
            return "stopping"
        case protocol.RuntimeEnded():
            return "ended"


@dataclass
class _RetainedModel:
    execution_id: protocol.ExecutionId
    record: protocol.Model
    # An accepted write still needs an outcome if its runtime or execution ends.
    pending: dict[str, tuple[str, ...]] = field(default_factory=dict)


def _settles_model_request(
    report: be.Message, model_id: protocol.ModelId, request_id: str
) -> bool:
    if isinstance(report, be.ModelOutcome):
        return report.update.id == model_id and report.request_id == request_id
    if isinstance(report, be.ModelMessaged):
        return (
            report.message.id == model_id and report.request_id == request_id
        )
    return False


class Notebook:
    """A document, its execution results, and the runtime that produces them.

    The notebook gives the document its identity and its saved revision,
    and publishes the records clients read. The document
    and cell results remain when the runtime stops. Commands call the
    backend and publish changes through the sink. Change the document
    and executions through the notebook so each change reaches the sink.

    With an analyzer, the notebook requests analysis of each document
    revision and publishes the result when that revision is still
    current. The previous analysis stays until then.
    """

    def __init__(
        self,
        notebook_id: protocol.NotebookId,
        document: Document,
        executions: Executions,
        backend: be.Backend,
        sink: Sink,
        *,
        saved_etag: protocol.Etag | None = None,
        analyzer: Analyzer | None = None,
    ) -> None:
        self._id = notebook_id
        self._document = document
        self._saved_etag = saved_etag
        # Versions order the records clients read. The document's advances
        # with each change to its content; a cell's is the document version
        # at which it was created or last changed.
        self._version = 1
        self._cell_versions = {cell.id: 1 for cell in document}
        # The document record as last published, so a change that leaves
        # it the same publishes nothing.
        self._published: protocol.Document | None = self._document_record
        self._executions = executions
        self._models: dict[protocol.ModelId, _RetainedModel] = {}
        self._dispatch_reports: list[be.Message] | None = None
        self.backend = backend
        self.sink = sink
        self._analyzer = analyzer
        self._closed = False
        self._runtime: protocol.Runtime | None = None
        self._attachments: dict[str, protocol.Attachment] = {}
        self._replacement: protocol.Runtime | None = None
        # Correlate runtime events with the pending start, stop, or restart.
        self._runtime_request: str | None = None
        self._analysis: protocol.Analysis | None = None
        self._analysis_task: asyncio.Task[None] | None = None
        # Whether the document changed during analysis, and that request.
        self._reanalyze = False
        self._reanalyze_request: str | None = None
        self._request_analysis(None)

    @property
    def document(self) -> Document:
        """The current revision. The notebook's commands produce the next."""
        return self._document

    @property
    def executions(self) -> Executions:
        """The execution results owned by this notebook."""
        return self._executions

    @property
    def id(self) -> protocol.NotebookId:
        return self._id

    @property
    def saved_etag(self) -> protocol.Etag | None:
        """The document revision the store holds, if known."""
        return self._saved_etag

    def require_revision(
        self, etags: Sequence[str]
    ) -> Result[None, PreconditionFailed]:
        """Check that the document is at one of `etags`.

        Returns `PreconditionFailed` if it is not, carrying the document as
        it is.
        """
        self._require_open()
        if self.document.etag not in etags:
            return Err(
                PreconditionFailed(
                    "The document has changed since it was read",
                    index=0,
                    cell=None,
                    document=self._document_record,
                )
            )
        return Ok(None)

    @property
    def _document_record(self) -> protocol.Document:
        """The document as clients read it, built from its current state."""
        document = self._document
        return protocol.Document(
            notebook_id=self._id,
            order=tuple(cell.id for cell in document),
            app_config=deepcopy(dict(document.app_config)),
            etag=document.etag,
            saved_etag=self._saved_etag,
            order_etag=document.order_etag,
            app_config_etag=document.app_config_etag,
            version=self._version,
        )

    @property
    def runtime(self) -> protocol.Runtime | None:
        """The notebook's runtime, kept after it ends."""
        return self._runtime

    @property
    def live_runtime(self) -> protocol.Runtime | None:
        """The runtime, unless it has ended."""
        runtime = self._runtime
        if runtime is None or isinstance(runtime.state, protocol.RuntimeEnded):
            return None
        return runtime

    @property
    def analysis(self) -> protocol.Analysis | None:
        """The latest analysis, which may describe an earlier revision."""
        return self._analysis

    def _require_open(self) -> None:
        if self._closed:
            raise NotFound(f"no notebook {self.id}")

    # ---- document ------------------------------------------------------

    def replace(
        self,
        cells: Sequence[DocumentCell],
        app_config: Mapping[str, object],
        *,
        saved: bool = False,
        request_id: str | None = None,
    ) -> protocol.EditResponse:
        """Replace the document and publish its changes.

        With `saved`, the new contents are also the persisted revision.
        The response carries the version of each cell that changed, and
        `None` for each cell that was removed.
        """
        self._require_open()
        self._document, changed = self._document.replace(cells, app_config)
        if saved:
            self._saved_etag = self._document.etag
        with self.sink.deferred():
            self._publish_changed(changed, request_id)
            versions: dict[str, protocol.CellVersion | None] = {
                cell.id: self._cell_version(cell) for cell in changed.cells
            }
            for cell_id in changed.removed:
                versions[cell_id] = None
            return protocol.EditResponse(
                document=self._document_record, cells=versions
            )

    def edit(
        self, changes: Sequence[protocol.Change], *, request_id: str
    ) -> Result[protocol.EditResponse, PreconditionFailed]:
        """Apply an edit as one unit and publish its effects.

        Returns `PreconditionFailed` if a precondition is stale, and applies
        nothing.

        Raises:
            Invalid: If a change could not apply to any state.
        """
        self._require_open()
        result = self._document.apply(changes)
        if isinstance(result, Stale):
            cell = (
                None
                if result.cell_id is None
                else self._document.cell(result.cell_id)
            )
            return Err(
                PreconditionFailed(
                    f"change {result.change} names a state the document no "
                    "longer has",
                    index=result.change,
                    cell=None if cell is None else self._cell_record(cell),
                    document=self._document_record,
                )
            )
        self._document, applied = result
        with self.sink.deferred():
            self._publish_changed(applied.changed, request_id)
            return Ok(
                protocol.EditResponse(
                    document=self._document_record,
                    cells={
                        cell_id: None
                        if cell is None
                        else self._cell_version(cell)
                        for cell_id, cell in applied.cells.items()
                    },
                )
            )

    def mark_saved(
        self, etag: protocol.Etag, *, request_id: str | None = None
    ) -> protocol.Document:
        """Record `etag` as the persisted revision and return the document.

        The revision may precede the current one, when the document
        changed while it was being written.
        """
        self._require_open()
        self._saved_etag = etag
        published = self._refresh()
        if published is not None:
            self._publish(published, request_id)
        return self._document_record

    def _cell_record(self, cell: DocumentCell) -> protocol.Cell:
        return protocol.Cell(
            id=cell.id,
            notebook_id=self._id,
            code=cell.code,
            name=cell.name,
            config=cell.config,
            etag=cell.etag,
            code_fingerprint=protocol.CodeFingerprint(cell.code_fingerprint),
            version=self._cell_versions[cell.id],
        )

    def _cell_version(self, cell: DocumentCell) -> protocol.CellVersion:
        return protocol.CellVersion(
            etag=cell.etag,
            code_fingerprint=protocol.CodeFingerprint(cell.code_fingerprint),
            version=self._cell_versions[cell.id],
        )

    def _refresh(self) -> protocol.Document | None:
        """Return the document record when it differs from the last published."""
        record = self._document_record
        if record == self._published:
            return None
        self._published = record
        return record

    def _publish_changed(
        self, changed: Changed, request_id: str | None
    ) -> None:
        """Publish a document change, then analyze the new revision."""
        if changed:
            self._version += 1
            for cell in changed.cells:
                self._cell_versions[cell.id] = self._version
            for cell_id in changed.removed:
                self._cell_versions.pop(cell_id, None)
        with self.sink.deferred():
            for cell in changed.cells:
                self._publish(self._cell_record(cell), request_id)
            for cell_id in changed.removed:
                self._apply(
                    self.executions.remove_cell(protocol.CellId(cell_id))
                )
                self._remove(protocol.Cell, cell_id, request_id)
            record = self._refresh()
            if record is not None:
                self._publish(record, request_id)
        if changed.etag is not None:
            self._request_analysis(request_id)

    # ---- analysis ------------------------------------------------------

    def _request_analysis(self, request_id: str | None) -> None:
        """Analyze the current revision, or after the one in progress."""
        if self._analyzer is None or self._closed:
            return
        if self._analysis_task is not None:
            self._reanalyze, self._reanalyze_request = True, request_id
            return
        self._analysis_task = asyncio.create_task(
            self._analyze(self._document, request_id)
        )

    async def _analyze(
        self, document: Document, request_id: str | None
    ) -> None:
        assert self._analyzer is not None
        try:
            while not self._closed:
                etag = document.etag
                try:
                    cells = await self._analyzer.analyze(document)
                except Exception:
                    LOGGER.exception("Could not analyze document %s", etag)
                else:
                    if not self._closed and etag == self._document.etag:
                        self._analysis = protocol.Analysis(
                            notebook_id=self.id,
                            document_etag=etag,
                            cells={
                                cid: analysis
                                for cid, analysis in cells.items()
                            },
                        )
                        self._publish(self._analysis, request_id)
                if not self._reanalyze or self._closed:
                    return
                request_id = self._reanalyze_request
                self._reanalyze, self._reanalyze_request = False, None
                document = self._document
        finally:
            self._analysis_task = None

    # ---- runtime -------------------------------------------------------

    def start(
        self, *, request_id: str | None = None
    ) -> tuple[protocol.Runtime, bool]:
        """Return the runtime and whether this call started it."""
        with self.sink.deferred():
            self._require_open()
            if (live := self.live_runtime) is not None:
                return live, False
            self._remove_runtime(request_id)
            runtime = self._new_runtime()
            self._runtime_request = request_id
            self._set_runtime(runtime)
            self.backend.start(runtime.id)
            return runtime, True

    def stop(
        self, *, request_id: str | None = None
    ) -> Result[protocol.Runtime, NoRuntime]:
        """Stop the runtime and retain its results.

        The runtime ends once the backend reports its exit. Returns
        `NoRuntime` if the notebook has none.
        """
        with self.sink.deferred():
            self._require_open()
            live = self._require_runtime()
            if not live.ok:
                return live
            runtime = live.value
            self._runtime_request = request_id
            self._replacement = None
            if isinstance(runtime.state, protocol.RuntimeStopping):
                return Ok(runtime)
            stopping = replace(runtime, state=protocol.RuntimeStopping())
            self._set_runtime(stopping)
            self._apply(self.executions.cancel_inputs(), request_id=request_id)
            self.backend.stop(runtime.id)
            return Ok(stopping)

    def restart(
        self, *, request_id: str | None = None
    ) -> Result[protocol.Runtime, NoRuntime]:
        """Stop a ready runtime and return its replacement.

        The replacement starts after the old runtime exits. Returns
        `NoRuntime` if the notebook has none.
        """
        with self.sink.deferred():
            self._require_open()
            live = self._require_runtime()
            if not live.ok:
                return live
            runtime = live.value
            if not isinstance(runtime.state, protocol.RuntimeReady):
                raise Conflict(
                    f"the runtime is {_status(runtime)}; only a ready one restarts"
                )
            self._runtime_request = request_id
            replacement = self._new_runtime()
            self._replacement = replacement
            self._set_runtime(
                replace(runtime, state=protocol.RuntimeStopping())
            )
            self._apply(self.executions.cancel_inputs(), request_id=request_id)
            self.backend.stop(runtime.id)
            return Ok(replacement)

    # TODO: Remove once sessions start their runtime through `start`.
    # Browser sessions create kernels outside the notebook.
    def adopt(
        self, attach: Callable[[protocol.RuntimeId], None]
    ) -> protocol.Runtime:
        """Attach the backend to an existing kernel.

        Calls `attach` with a new runtime ID before delivering events.
        """
        with self.sink.deferred():
            self._require_open()
            if (live := self.live_runtime) is not None:
                raise Conflict(f"the notebook has a {_status(live)} runtime")
            self._remove_runtime(None)
            runtime = self._new_runtime()
            self._set_runtime(runtime)
            attach(runtime.id)
            return runtime

    def _require_runtime(self) -> Result[protocol.Runtime, NoRuntime]:
        runtime = self.live_runtime
        if runtime is None:
            return Err(
                NoRuntime(
                    f"notebook {self.id} has no runtime; start one first."
                )
            )
        return Ok(runtime)

    def _set_runtime(self, runtime: protocol.Runtime) -> None:
        self._runtime = runtime
        self._publish(runtime, self._runtime_request)
        if isinstance(
            runtime.state, (protocol.RuntimeReady, protocol.RuntimeEnded)
        ):
            self._runtime_request = None

    def _end_runtime(
        self, runtime: protocol.Runtime, outcome: protocol.RuntimeOutcome
    ) -> None:
        """Settle the runtime's work, then publish it as ended."""
        for model_id in list(self._models):
            self._remove_model(model_id, self._runtime_request)
        if isinstance(outcome, protocol.RuntimeFailedOutcome):
            self._apply(
                self.executions.interrupt(
                    failure=outcome.message or "The kernel exited."
                )
            )
        else:
            self._apply(self.executions.interrupt())
        self._set_runtime(
            replace(
                runtime,
                state=protocol.RuntimeEnded(
                    ended_at=utcnow(), outcome=outcome
                ),
            )
        )

    def _remove_runtime(self, request_id: str | None) -> None:
        """Drop the ended runtime so another can take its place."""
        if self._runtime is not None:
            runtime, self._runtime = self._runtime, None
            self._remove(protocol.Runtime, runtime.id, request_id)

    # ---- runs ----------------------------------------------------------

    @overload
    def run(
        self,
        code: str,
        *,
        request_id: str,
        request: be.RequestInfo | None,
        allow_input: bool = False,
    ) -> Result[protocol.Run, NoRuntime]: ...

    @overload
    def run(
        self,
        *,
        cells: Sequence[protocol.RequestedCell],
        request_id: str,
        request: be.RequestInfo | None,
        allow_input: bool = False,
    ) -> Result[protocol.Run, NoRuntime | PreconditionFailed]: ...

    def run(
        self,
        code: str | None = None,
        *,
        cells: Sequence[protocol.RequestedCell] | None = None,
        request_id: str,
        request: be.RequestInfo | None,
        allow_input: bool = False,
    ) -> Result[protocol.Run, NoRuntime | PreconditionFailed]:
        """Queue scratch code, or cells of the document, on the runtime.

        Runs start in acceptance order, one at a time, each with the
        document it was accepted in, recording the requested cells. Each
        requested cell must be in the document. One that names an `etag`
        the cell no longer has is a conflict, and nothing runs. The code
        reads `request`, the request that submitted the run, through
        `mo.app_meta().request`. `allow_input` permits interactive prompts;
        unattended runs raise `EOFError` when code requests input.

        Raises:
            Invalid: If the request does not select exactly one of code
                and cells, or selects an empty cell sequence.
            Conflict: If the runtime is not running.

        Returns `NoRuntime` if the notebook has no runtime, and
        `PreconditionFailed` if a requested cell is missing or has changed.
        """
        if (code is None) == (cells is None):
            raise Invalid("a run names code or cells, not both")
        if cells is not None and not cells:
            raise Invalid("a cell run names at least one cell")
        with self.sink.deferred():
            self._require_open()
            live = self._require_runtime()
            if not live.ok:
                return live
            runtime = live.value
            if not isinstance(runtime.state, protocol.RuntimeReady):
                raise Conflict(f"the runtime is {_status(runtime)}.")
            targets: list[protocol.CellId] = []
            for index, requested in enumerate(cells or ()):
                cell = self._document.cell(requested.id)
                if cell is None:
                    return Err(
                        PreconditionFailed(
                            f"cell {requested.id} is not in the document.",
                            index=index,
                            cell=None,
                            document=self._document_record,
                        )
                    )
                if requested.etag is not UNSET and requested.etag != cell.etag:
                    return Err(
                        PreconditionFailed(
                            f"cell {requested.id} has changed since it was "
                            "read.",
                            index=index,
                            cell=self._cell_record(cell),
                            document=self._document_record,
                        )
                    )
                targets.append(cell.id)
            run = protocol.Run(
                id=mint(protocol.RunId, "run"),
                notebook_id=self.id,
                runtime_id=runtime.id,
                origin=protocol.RunCodeOrigin(code=code)
                if code is not None
                else protocol.RunCellsOrigin(cell_ids=tuple(targets)),
                created_at=utcnow(),
                state=protocol.RunQueued(),
            )
            self._apply(self.executions.begin(run, request_id))
            if code is not None:
                self.backend.run(
                    run.id, code, request=request, allow_input=allow_input
                )
            else:
                self.backend.run_cells(
                    run.id,
                    self._document,
                    targets,
                    request=request,
                    allow_input=allow_input,
                )
            return Ok(run)

    def interrupt(
        self, *, request_id: str | None = None
    ) -> Result[protocol.Runtime, NoRuntime]:
        """Request interruption of the runtime's active work and queued runs.

        The runtime stays alive, and work outside a run is interrupted too.
        Runs and executions report their outcomes once they settle.

        Returns `NoRuntime` if the notebook has none.

        Raises:
            Conflict: If the runtime is not ready.
        """
        self._require_open()
        live = self._require_runtime()
        if not live.ok:
            return live
        runtime = live.value
        if not isinstance(runtime.state, protocol.RuntimeReady):
            raise Conflict(f"the runtime is {_status(runtime)}.")
        with self.sink.deferred():
            self._apply(self.executions.cancel_inputs(), request_id=request_id)
            self.backend.interrupt()
        return Ok(runtime)

    def cancel(
        self, run_id: str, *, request_id: str | None = None
    ) -> protocol.Run:
        """Request cancellation of a run that has not finished."""
        self._require_open()
        run = self.executions.run(protocol.RunId(run_id))
        if run is None:
            raise NotFound(f"notebook {self.id} has no run {run_id}.")
        if isinstance(run.state, protocol.RunCompleted):
            raise Conflict(f"run {run_id} has already ended.")
        with self.sink.deferred():
            self._apply(
                self.executions.cancel_inputs(run.id), request_id=request_id
            )
            self.backend.cancel(run.id)
        return run

    def reply_input(
        self, input_id: protocol.ItemId, value: str, *, request_id: str
    ) -> protocol.Input:
        """Accept one answer and publish its status under the reply's key."""
        self._require_open()
        item = self.executions.pending_input(input_id)
        with self.sink.deferred():
            self.backend.reply_input(input_id, value)
            answered = self.executions.answer(item)
            self.sink.publish(
                answered,
                notebook_id=self.id,
                run_id=self.executions.run_id_of(answered),
                request_id=request_id,
            )
        return answered

    def _require_model_runtime(
        self, model_id: protocol.ModelId
    ) -> Result[protocol.Runtime, NoRuntime]:
        self._require_open()
        runtime = self._require_runtime()
        if runtime.ok and model_id not in self._models:
            raise NotFound(f"model {model_id} does not exist")
        return runtime

    def update_model(
        self,
        model_id: protocol.ModelId,
        state: dict[str, Any],
        *,
        request_id: str,
    ) -> Result[protocol.ModelAccepted, NoRuntime]:
        runtime = self._require_model_runtime(model_id)
        if isinstance(runtime, Err):
            return runtime
        if not isinstance(self.backend, be.ModelBackend):
            raise Unsupported("This runtime does not support model updates")
        requested = model_requests.update_requested(model_id, state)
        with self._dispatch_model(requested, request_id, members=tuple(state)):
            self.backend.update_model(model_id, state, request_id)
        return Ok(protocol.ModelAccepted(id=model_id, request_id=request_id))

    def send_model(
        self,
        model_id: protocol.ModelId,
        body: protocol.SendModelRequest,
        *,
        request_id: str,
    ) -> Result[protocol.ModelAccepted, NoRuntime]:
        runtime = self._require_model_runtime(model_id)
        if isinstance(runtime, Err):
            return runtime
        if not isinstance(self.backend, be.ModelMessageBackend):
            raise Unsupported("This runtime does not support model messages")
        runtime_id = runtime.value.id
        requested = model_requests.send_requested(model_id, body)
        with self._dispatch_model(requested, request_id):
            self.backend.send_model(
                model_id,
                body,
                lambda message: self.observe(
                    be.ModelMessaged(runtime_id, message, request_id)
                ),
            )
        return Ok(protocol.ModelAccepted(id=model_id, request_id=request_id))

    @contextmanager
    def _dispatch_model(
        self,
        request: protocol.ModelUpdateRequested | protocol.ModelSendRequested,
        request_id: str,
        *,
        members: tuple[str, ...] | None = None,
    ) -> Iterator[None]:
        # A backend can report synchronously before dispatch returns. Hold its
        # reports until the request has a place in the stream.
        assert self._dispatch_reports is None
        reports: list[be.Message] = []
        self._dispatch_reports = reports
        accepted = False
        try:
            yield
            accepted = True
        except Exception:
            # A synchronous outcome proves the command ran. A retry must not
            # run it again if the backend raises after the outcome.
            accepted = any(
                _settles_model_request(report, request.id, request_id)
                for report in reports
            )
            if not accepted:
                raise
        finally:
            self._dispatch_reports = None
            with self.sink.deferred():
                if accepted:
                    if members is not None:
                        self._models[request.id].pending[request_id] = members
                    self._publish(request, request_id)
                for report in reports:
                    self.observe(report)

    def _model_outcome(
        self, update: protocol.ModelUpdate, request_id: str | None
    ) -> None:
        retained = self._models.get(update.id)
        if retained is None:
            return
        model = retained.record
        if request_id is not None:
            members = retained.pending.pop(request_id, None)
            if members is None:
                return
            if update.outcome == "failed":
                update = replace(
                    update,
                    state={
                        key: model.state[key]
                        for key in members
                        if key in model.state
                    },
                )
        # Compare wire values because Python treats True and 1 as equal.
        if update.outcome == "applied" and any(
            key not in model.state
            or msgspec.json.encode(model.state[key], order="deterministic")
            != msgspec.json.encode(value, order="deterministic")
            for key, value in update.state.items()
        ):
            retained.record = replace(model, state=model.state | update.state)
            self._publish(retained.record, request_id)
        self._publish(update, request_id)

    def _remove_model(
        self, model_id: protocol.ModelId, request_id: str | None
    ) -> None:
        for key in list(self._models[model_id].pending):
            self._model_outcome(
                protocol.ModelUpdate(id=model_id, outcome="failed", state={}),
                key,
            )
        if isinstance(self.backend, be.ModelMessageBackend):
            self.backend.forget_model(model_id)
        del self._models[model_id]
        self._remove(protocol.Model, model_id, request_id)

    # ---- attachments ---------------------------------------------------

    @property
    def attachments(self) -> list[protocol.Attachment]:
        """Return the current attachments in creation order."""
        return list(self._attachments.values())

    def attach(
        self,
        *,
        identity: str | None = None,
        kind: str | None = None,
        name: str | None = None,
    ) -> protocol.Attachment:
        """Create a client attachment.

        Identity is metadata. Each attachment has its own lifetime.
        """
        self._require_open()
        fields: dict[str, Any] = {
            "id": mint(protocol.AttachmentId, "att"),
            "notebook_id": self.id,
            "kind": kind or "client",
            "name": name or None,
            "created_at": utcnow(),
        }
        fields["identity"] = identity
        attachment = msgspec.convert(fields, protocol.Attachment)
        self._attachments[attachment.id] = attachment
        self._publish(attachment, None)
        return attachment

    def detach(self, attachment_id: str) -> None:
        """Remove an attachment if it exists."""
        attachment = self._attachments.pop(attachment_id, None)
        if attachment is not None:
            self._remove(protocol.Attachment, attachment.id, None)

    # ---- backend updates -----------------------------------------------

    def observe(self, msg: be.Message) -> None:
        """Apply a backend report and publish what changed."""
        if self._dispatch_reports is not None:
            self._dispatch_reports.append(msg)
            return
        if isinstance(msg, be.ModelMessaged) and msg.request_id is not None:
            # A pending call can settle as the notebook disposes its models.
            self._publish(msg.message, msg.request_id)
            return
        if self._closed:
            return
        match msg:
            case be.ModelClosed():
                if (
                    self.live_runtime
                    and self.live_runtime.id == msg.runtime_id
                    and msg.model_id in self._models
                ):
                    self._remove_model(msg.model_id, None)
            case be.ModelReported():
                runtime = self.live_runtime
                execution = self.executions.execution(msg.execution_id)
                if (
                    runtime
                    and runtime.id == msg.runtime_id
                    and execution
                    and execution.runtime_id == runtime.id
                ):
                    retained = self._models.get(msg.model.id)
                    if retained is None:
                        self._models[msg.model.id] = _RetainedModel(
                            msg.execution_id, msg.model
                        )
                    else:
                        retained.execution_id = msg.execution_id
                        retained.record = msg.model
                    self._publish(
                        msg.model, self.executions.request_id(execution.run_id)
                    )
            case be.ModelMessaged():
                if (
                    self.live_runtime
                    and self.live_runtime.id == msg.runtime_id
                    and msg.message.id in self._models
                ):
                    self._publish(msg.message, None)
            case be.ModelOutcome():
                if (
                    self.live_runtime
                    and self.live_runtime.id == msg.runtime_id
                ):
                    self._model_outcome(msg.update, msg.request_id)
            case be.Starting() | be.Running() | be.Stopped() | be.Exited():
                runtime = self._runtime
                if runtime is None or msg.runtime_id != runtime.id:
                    return  # A kernel this notebook no longer tracks.
                self._observe_runtime(runtime, msg)
            case _:
                self._apply(self.executions.observe(msg, self._runtime))

    def _observe_runtime(
        self, runtime: protocol.Runtime, report: be.RuntimeReport
    ) -> None:
        match report:
            case be.Starting(message=text):
                if isinstance(runtime.state, protocol.RuntimeStarting):
                    self._set_runtime(
                        replace(
                            runtime,
                            state=protocol.RuntimeStarting(message=text),
                        )
                    )
            case be.Running(marimo_version=version):
                if isinstance(
                    runtime.state,
                    (protocol.RuntimeStarting, protocol.RuntimeReady),
                ):
                    self._set_runtime(
                        replace(
                            runtime,
                            state=protocol.RuntimeReady(),
                            marimo_version=version,
                        )
                    )
            case be.Stopped() | be.Exited():
                with self.sink.deferred():
                    self._observe_exited(runtime, report)

    def _observe_exited(
        self, runtime: protocol.Runtime, report: be.Stopped | be.Exited
    ) -> None:
        if isinstance(runtime.state, protocol.RuntimeEnded):
            return
        request_id = self._runtime_request
        if isinstance(report, be.Exited) and not isinstance(
            runtime.state, protocol.RuntimeStopping
        ):
            self._end_runtime(
                runtime, protocol.RuntimeFailedOutcome(message=report.reason)
            )
        else:
            self._end_runtime(runtime, protocol.RuntimeStoppedOutcome())
        if self._replacement is not None:
            replacement, self._replacement = self._replacement, None
            self._remove_runtime(request_id)
            self._runtime_request = request_id
            self._set_runtime(replacement)
            self.backend.start(replacement.id)

    def _new_runtime(self) -> protocol.Runtime:
        return protocol.Runtime(
            id=mint(protocol.RuntimeId, "rt"),
            notebook_id=self.id,
            marimo_version=None,
            created_at=utcnow(),
            state=protocol.RuntimeStarting(message=None),
        )

    def emit(
        self,
        type: str,  # noqa: A002
        data: protocol.JsonValue,
        *,
        request_id: str | None = None,
    ) -> protocol.Custom:
        """Publish a named custom event with a JSON payload."""
        self._require_open()
        if not type:
            raise ValueError("type must be a non-empty string")
        custom = protocol.Custom(type=type, data=data)
        # Validate and detach the stream's payload from the producer's data.
        published = msgspec.json.decode(
            msgspec.json.encode(custom), type=protocol.Custom
        )
        self._publish(published, request_id)
        return custom

    # ---- stream --------------------------------------------------------

    def _records(self) -> Iterator[tuple[SnapshotBody, protocol.RunId | None]]:
        """Current records in dependency order, borrowed until publication."""
        for cell in self.document:
            yield self._cell_record(cell), None
        yield self._document_record, None
        if self._analysis is not None:
            yield self._analysis, None
        if self._runtime is not None:
            yield self._runtime, None
        for attachment in self._attachments.values():
            yield attachment, None
        for retained in self._models.values():
            yield retained.record, None
        for record in self.executions._records():
            yield record, self.executions.run_id_of(record)

    def _snapshot(self) -> list[RoutedEvent]:
        """Return current state as events in dependency order."""
        return [
            snapshot_event(
                record,
                request_id=self.executions.snapshot_request(run_id),
                notebook_id=self.id,
                run_id=run_id,
            )
            for record, run_id in self._records()
        ]

    def _dispose(self, *, request_id: str | None = None) -> None:
        """Close the notebook and remove its state, children first.

        The host publishes `notebook.removed` after disposing of this state.
        """
        self._closed = True
        if self._analysis_task is not None:
            self._analysis_task.cancel()
        self._apply(self.executions.interrupt())
        self._apply(self.executions.clear())
        for attachment_id in list(self._attachments):
            self.detach(attachment_id)
        self._remove_runtime(request_id)

    def _publish(self, body: Body, request_id: str | None) -> None:
        self.sink.publish(
            body,
            notebook_id=self.id,
            request_id=request_id,
        )

    def _remove(
        self,
        record_type: type[RemovableBody],
        object_id: str,
        request_id: str | None,
    ) -> None:
        self.sink.remove(
            record_type,
            object_id,
            notebook_id=self.id,
            request_id=request_id,
        )

    def _apply(
        self, changes: Sequence[Change], *, request_id: str | None = None
    ) -> None:
        """Publish changes and release completed runs."""
        executions = self.executions
        with self.sink.deferred():
            for change in changes:
                if isinstance(change, Released):
                    executions.release(change.run_id)
                    self.backend.forget(change.run_id)
                    continue
                run_id = executions.run_id_of(change)
                originating_request = (
                    request_id
                    if isinstance(change, (protocol.Input, InputChanged))
                    and request_id is not None
                    else executions.request_id(run_id)
                )
                if isinstance(change, Removed):
                    if change.record_type is protocol.Execution:
                        for model_id, retained in list(self._models.items()):
                            if retained.execution_id == change.id:
                                self._remove_model(
                                    model_id, originating_request
                                )
                    self.sink.remove(
                        change.record_type,
                        change.id,
                        notebook_id=self.id,
                        run_id=run_id,
                        request_id=originating_request,
                    )
                else:
                    self.sink.publish(
                        change.input
                        if isinstance(change, InputChanged)
                        else change,
                        notebook_id=self.id,
                        run_id=run_id,
                        request_id=originating_request,
                    )
