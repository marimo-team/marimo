# Copyright 2026 Marimo. All rights reserved.
"""Notebook state and commands."""

from __future__ import annotations

import asyncio
import logging
from copy import deepcopy
from typing import TYPE_CHECKING, Any, overload

import msgspec
from msgspec import UNSET
from msgspec.structs import replace

from marimo._core import backend as be, protocol
from marimo._core.document import Stale
from marimo._core.errors import (
    Conflict,
    HostError,
    Invalid,
    NoRuntime,
    NotFound,
    PreconditionFailed,
    Unsupported,
)
from marimo._core.executions import Executions, InputChanged, Released, Removed
from marimo._core.ids import mint
from marimo._core.models import (
    PendingRequests,
    apply_patch,
    fields,
    validate_buffers,
)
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
        self._models: dict[protocol.ModelId, protocol.Model] = {}
        self._writes = PendingRequests[
            be.ModelWrite, protocol.ModelWriteResponse
        ]()
        self._calls = PendingRequests[be.ModelCall, protocol.JsonValue]()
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
        if isinstance(outcome, protocol.RuntimeFailedOutcome):
            self._apply(
                self.executions.interrupt(
                    failure=outcome.message or "The kernel exited."
                )
            )
        else:
            self._apply(self.executions.interrupt())
        self._clear_models(self._runtime_request)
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
        if self._closed:
            return
        if isinstance(msg, be.RuntimeReport):
            runtime = self.live_runtime
            if runtime is not None and msg.runtime_id == runtime.id:
                self._observe_runtime(runtime, msg)
        else:
            self._apply(self.executions.observe(msg, self._runtime))

    def _require_model(self, model_id: protocol.ModelId) -> None:
        self._require_open()
        runtime = self._require_runtime().unwrap()
        if not isinstance(runtime.state, protocol.RuntimeReady):
            raise Conflict(f"the runtime is {_status(runtime)}.")
        if model_id not in self._models:
            raise NotFound(f"Unknown model {model_id}")

    async def send_model_message(
        self,
        model_id: protocol.ModelId,
        message: protocol.ModelSendRequest,
        *,
        request_id: str,
        request: be.RequestInfo | None,
    ) -> None:
        """Queue a message for the runtime without publishing it."""
        self._require_model(model_id)
        if not isinstance(self.backend, be.ModelMessenger):
            raise Unsupported("This backend does not support model messages")
        if not await self.backend.enqueue_model_message(
            model_id,
            message,
            contract=self._models[model_id].contract,
            request_id=request_id,
            request=request,
        ):
            raise Conflict(f"Cannot queue a message for model {model_id}")

    async def call_model(
        self,
        model_id: protocol.ModelId,
        function: str,
        args: protocol.ModelCallRequest,
        *,
        request_id: str,
        request: be.RequestInfo | None,
    ) -> protocol.JsonValue:
        """Return a registered function's result only to its caller."""
        self._require_model(model_id)
        if not isinstance(self.backend, be.ModelCaller):
            raise Unsupported("This backend does not support model calls")
        call = be.ModelCall(
            mint(str, "call"), request_id, model_id, function, args, request
        )
        return await self._calls.send(call, self.backend.call_model)

    async def write_model(
        self,
        model_id: protocol.ModelId,
        body: protocol.ModelWriteRequest,
        *,
        request_id: str,
        request: be.RequestInfo | None,
    ) -> protocol.ModelWriteResponse:
        """Wait for the runtime to accept or reject the write."""
        self._require_model(model_id)
        if not isinstance(self.backend, be.ModelWriter):
            raise Unsupported("This backend does not support model writes")
        write = be.ModelWrite(
            mint(str, "write"),
            request_id,
            model_id,
            body.state,
            request,
            buffers=body.buffers or (),
            buffer_paths=body.buffer_paths or (),
        )
        validate_buffers(write.state, write.buffer_paths, write.buffers)
        return await self._writes.send(write, self.backend.write_model)

    def _confirm_write(
        self, write: be.ModelWrite, report: be.ModelWriteResult
    ) -> protocol.ModelWriteResponse:
        confirmed = deepcopy(report.result.unwrap())
        try:
            validate_buffers(confirmed, report.buffer_paths, report.buffers)
            for patch in report.observer_updates:
                if patch.id != write.model_id:
                    raise HostError("Unexpected observer model")
                validate_buffers(
                    patch.state, patch.buffer_paths or (), patch.buffers or ()
                )
        except Invalid as exc:
            raise HostError(str(exc)) from exc
        if fields(confirmed, report.buffer_paths) != fields(
            write.state, write.buffer_paths
        ):
            raise HostError("Incomplete model write confirmation")
        # Apply in report order, even when several replies arrive in one turn.
        patched = False
        for patch in report.observer_updates:
            patched |= self._patch_model(patch, write.request_id)
        patched |= self._patch_model(
            protocol.ModelPatch(
                id=write.model_id,
                state=confirmed,
                buffers=report.buffers or UNSET,
                buffer_paths=report.buffer_paths or UNSET,
            ),
            write.request_id,
        )
        return protocol.ModelWriteResponse(
            state=confirmed,
            patched=patched,
            version=self._models[write.model_id].version,
            buffers=report.buffers or UNSET,
            buffer_paths=report.buffer_paths or UNSET,
        )

    def _patch_model(
        self, patch: protocol.ModelPatch, request_id: str | None
    ) -> bool:
        current = self._models.get(patch.id)
        if current is None:
            return False
        change = apply_patch(current, patch)
        if change is None:
            return False
        self._models[patch.id], changed = change
        self._publish(changed, request_id)
        return True

    def _cancel_model_requests(
        self, model_id: protocol.ModelId | None = None
    ) -> None:
        self._writes.cancel(model_id)
        self._calls.cancel(model_id)

    def _clear_models(self, request_id: str | None) -> None:
        self._cancel_model_requests()
        for model_id in self._models:
            self._remove(protocol.Model, model_id, request_id)
        self._models.clear()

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
            case _:
                self._observe_model(report)

    def _observe_model(self, report: be.ModelReport) -> None:
        if isinstance(report, be.ModelWriteResult):
            self._writes.finish(
                report.write_id,
                lambda write: self._confirm_write(write, report),
            )
            return
        if isinstance(report, be.ModelCallResult):
            self._calls.finish(
                report.call_id, lambda _: deepcopy(report.result.unwrap())
            )
            return

        if isinstance(report, (be.ModelPublished, be.ModelPatched)):
            record = (
                report.model
                if isinstance(report, be.ModelPublished)
                else report.patch
            )
            try:
                msgspec.convert(record.id, type=protocol.ModelId)
                validate_buffers(
                    record.state,
                    record.buffer_paths or (),
                    record.buffers or (),
                )
            except (Invalid, msgspec.ValidationError) as exc:
                LOGGER.warning(
                    "Ignoring malformed record for model %s: %s",
                    record.id,
                    exc,
                )
                return

        request_id = self.executions.request_id(report.run_id)
        # A backend can reuse its mutable dictionaries after publication.
        match report:
            case be.ModelPublished():
                current = self._models.get(report.model.id)
                model = replace(
                    deepcopy(report.model),
                    version=current.version + 1 if current else 1,
                )
                self._models[model.id] = model
                self._publish(model, request_id)
            case be.ModelPatched(patch=patch):
                self._patch_model(patch, request_id)
            case be.ModelPosted(message=message):
                if message.id in self._models:
                    self._publish(deepcopy(message), request_id)
            case be.ModelRemoved(model_id=model_id):
                if self._models.pop(model_id, None) is not None:
                    self._cancel_model_requests(model_id)
                    self._remove(protocol.Model, model_id, request_id)

    def _observe_exited(
        self, runtime: protocol.Runtime, report: be.Stopped | be.Exited
    ) -> None:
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
        for model in self._models.values():
            yield model, None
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
        self._clear_models(request_id)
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
