# Copyright 2026 Marimo. All rights reserved.
"""Kernel commands and updates for the host API.

```python
notebook = Notebook(notebook_id, document, Executions(), backend, sink)
runtime, _ = notebook.start()  # Calls backend.start(runtime.id).

# The backend reports on that runtime through Notebook.observe.
notebook.observe(Starting(runtime.id, "Launching kernel"))
notebook.observe(Running(runtime.id))
```

marimo currently manages sessions and kernels outside the core model.
A backend lets the host API run as a sidecar, reporting activity from
both API commands and existing clients. The adapter may become
unnecessary if marimo adopts the core model directly.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal, Protocol, runtime_checkable

from marimo._core import protocol

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from marimo._core.document import Document
    from marimo._core.errors import HostError, Invalid
    from marimo._core.result import Result


class RequestInfo(Protocol):
    """The HTTP request that submitted a run, as cells read it.

    Notebook code reads the request that ran it through
    `mo.app_meta().request`, so a backend hands these fields to the kernel.
    """

    @property
    def url(self) -> Mapping[str, object]: ...
    @property
    def base_url(self) -> Mapping[str, object]: ...
    @property
    def headers(self) -> Mapping[str, str]: ...
    @property
    def query_params(self) -> Mapping[str, Sequence[str]]: ...
    @property
    def path_params(self) -> Mapping[str, object]: ...
    @property
    def cookies(self) -> Mapping[str, str]: ...
    @property
    def user(self) -> object: ...
    @property
    def meta(self) -> Mapping[str, object]: ...


class Backend(Protocol):
    """Commands for managing a notebook's kernel.

    Commands return without waiting for completion. Implementations report
    updates through `Notebook.observe` and assign execution and item IDs.
    Runtime reports name the runtime they concern, so a report from a
    kernel the notebook no longer tracks is ignored.
    """

    def start(self, runtime_id: protocol.RuntimeId) -> None:
        """Start a kernel for the given runtime.

        Report `Starting` while launching, then `Running` on success or
        `Exited` with a reason on failure.
        """

    def stop(self, runtime_id: protocol.RuntimeId) -> None:
        """Stop the runtime's kernel and report `Stopped` once it has."""

    def run(
        self,
        run_id: protocol.RunId,
        code: str,
        *,
        request: RequestInfo | None,
        allow_input: bool = False,
    ) -> None:
        """Evaluate scratch code and report the run's progress and output.

        Runs are handed over in acceptance order and reach the kernel in
        that order, however long each takes to prepare. `request` is the
        request that submitted the run, if one did, for the code to read.
        `allow_input` lets the runtime serve the run's prompts. Without it,
        a prompt fails with `EOFError`.
        """

    def run_cells(
        self,
        run_id: protocol.RunId,
        document: Document,
        cell_ids: Sequence[protocol.CellId],
        *,
        request: RequestInfo | None,
        allow_input: bool = False,
    ) -> None:
        """Run cells of `document` and report the run's progress and output.

        Handed over like `run`, with the document the run was accepted in
        and the request that submitted it.
        Requested cells and pending ancestors are registered before
        execution. Dependent cells follow the runtime's execution
        configuration. Each execution reports the fingerprint submitted
        with its cell.
        """

    def cancel(self, run_id: protocol.RunId) -> None:
        """End a run and report its `cancelled` outcome.

        A run the kernel has not started completes without running. One
        the kernel could not stop at once is stopped as it progresses.
        """

    def interrupt(self) -> None:
        """Interrupt the kernel's active work and end every unfinished run.

        Work the kernel does outside a run is interrupted too. A run the
        kernel has not started completes without running, and each run
        reports its `cancelled` outcome. An idle kernel is left alone,
        so nothing is held over for work that starts later.
        """

    def reply_input(self, input_id: protocol.ItemId, value: str) -> None:
        """Arrange delivery of `value` to the prompt `input_id` alone.

        The answer is not retained. A reply to a prompt that is no longer
        pending must not reach a later prompt.
        """

    def forget(self, run_id: protocol.RunId) -> None:
        """Release a run the host no longer retains.

        Later kernel messages for the run are dropped.
        """


@dataclass(frozen=True)
class ModelWrite:
    """A single write attempt. The client may reuse a rejected request ID."""

    id: str
    request_id: str
    model_id: protocol.ModelId
    state: dict[str, protocol.JsonValue]
    request: RequestInfo | None
    buffers: tuple[protocol.Base64Buffer, ...] = ()
    buffer_paths: tuple[tuple[str | int, ...], ...] = ()


@runtime_checkable
class ModelWriter(Protocol):
    def write_model(self, write: ModelWrite) -> None:
        """Report ModelWriteResult in acceptance order, before dependent work.

        Use the write's request_id on any Scheduled report it causes.
        """


@dataclass(frozen=True)
class ModelCall:
    """A call to a function registered on one live model."""

    id: str
    request_id: str
    model_id: protocol.ModelId
    function: str
    args: protocol.ModelCallRequest
    request: RequestInfo | None


@runtime_checkable
class ModelCaller(Protocol):
    def call_model(self, call: ModelCall) -> None:
        """Look up the registered function and report a private ModelCallResult."""


@runtime_checkable
class ModelMessenger(Protocol):
    async def enqueue_model_message(
        self,
        model_id: protocol.ModelId,
        message: protocol.ModelSendRequest,
        *,
        contract: str,
        request_id: str,
        request: RequestInfo | None,
    ) -> bool:
        """Return true only after the runtime queue accepts the message."""
        ...


# Runtime reports


@dataclass(frozen=True)
class Starting:
    """Kernel startup progress, with an optional status message."""

    runtime_id: protocol.RuntimeId
    message: str | None = None


@dataclass(frozen=True)
class Running:
    """The kernel is ready to execute code."""

    runtime_id: protocol.RuntimeId
    marimo_version: str | None = None


@dataclass(frozen=True)
class Stopped:
    """The kernel was deliberately stopped by the host or a client."""

    runtime_id: protocol.RuntimeId


@dataclass(frozen=True)
class Exited:
    """The kernel exited, with a reason if the backend knows it."""

    runtime_id: protocol.RuntimeId
    reason: str | None = None


@dataclass(frozen=True)
class ModelPublished:
    """Publish a full model before any output that refers to it.

    The optional run identifies the request that caused the report.
    The model remains available across runs until withdrawal or runtime exit.
    """

    runtime_id: protocol.RuntimeId
    model: protocol.Model
    run_id: protocol.RunId | None = None


@dataclass(frozen=True)
class ModelPatched:
    """The runtime confirmed new values for top-level model fields."""

    runtime_id: protocol.RuntimeId
    patch: protocol.ModelPatch
    run_id: protocol.RunId | None = None


@dataclass(frozen=True)
class ModelWriteResult:
    """Confirm all requested fields together, or reject the whole write."""

    runtime_id: protocol.RuntimeId
    write_id: str
    result: Result[dict[str, protocol.JsonValue], Invalid]
    buffers: tuple[protocol.Base64Buffer, ...] = ()
    buffer_paths: tuple[tuple[str | int, ...], ...] = ()
    observer_updates: tuple[protocol.ModelPatch, ...] = ()


@dataclass(frozen=True)
class ModelCallResult:
    """A private function result, matched to one invocation."""

    runtime_id: protocol.RuntimeId
    call_id: str
    result: Result[protocol.JsonValue, HostError]


@dataclass(frozen=True)
class ModelPosted:
    """A transient message from the runtime to the model's views."""

    runtime_id: protocol.RuntimeId
    message: protocol.ModelPost
    run_id: protocol.RunId | None = None


@dataclass(frozen=True)
class ModelRemoved:
    """The runtime no longer offers this model to clients."""

    runtime_id: protocol.RuntimeId
    model_id: protocol.ModelId
    run_id: protocol.RunId | None = None


ModelReport = (
    ModelPublished
    | ModelPatched
    | ModelWriteResult
    | ModelCallResult
    | ModelPosted
    | ModelRemoved
)

RuntimeReport = Starting | Running | Stopped | Exited | ModelReport


# Runs


@dataclass(frozen=True)
class Scheduled:
    """The runtime scheduled a run independently of a host API request."""

    run_id: protocol.RunId
    origin: protocol.RunCodeOrigin | protocol.RunRuntimeOrigin
    request_id: str | None = None


@dataclass(frozen=True)
class PlannedExecution:
    id: protocol.ExecutionId
    cell_id: str | None
    code_fingerprint: str
    caused_by_id: protocol.ExecutionId | None = None


@dataclass(frozen=True)
class Planned:
    """A run's planned executions, reported before any execution starts."""

    run_id: protocol.RunId
    executions: tuple[PlannedExecution, ...]


@dataclass(frozen=True)
class Started:
    """An execution started evaluating code."""

    execution_id: protocol.ExecutionId


@dataclass(frozen=True)
class Completed:
    """An execution finished with its outcome and input revisions."""

    execution_id: protocol.ExecutionId
    outcome: protocol.ExecutionOutcome
    depends_on: dict[str, protocol.Revision | None] = field(
        default_factory=dict
    )


@dataclass(frozen=True)
class ConsoleCleared:
    """Remove this execution's console and side-effect displays."""

    execution_id: protocol.ExecutionId


@dataclass(frozen=True)
class Produced:
    """An item produced by an execution.

    Reusing an item ID replaces its previous value, except for inputs:
    each prompt is produced once, and the host owns its later status changes.

    A variable update outdates the results that read the value.
    `exempt_cell` names the cell it does not outdate, which is the cell
    whose own code made the update when the runtime does not run that cell
    again for it. That cell's completed result stays current.
    """

    item: protocol.Console | protocol.Variable | protocol.Input
    exempt_cell: protocol.CellId | None = None


@dataclass(frozen=True)
class Unbound:
    """A variable removed from the namespace, identified by its producer."""

    execution_id: protocol.ExecutionId
    name: str


@dataclass(frozen=True)
class Displayed:
    """Set an execution's output while its result is retained."""

    execution_id: protocol.ExecutionId
    display: protocol.Media | None


RunEnding = Literal["succeeded", "failed", "cancelled"]


@dataclass(frozen=True)
class Done:
    """The cycle ended and will schedule no more executions.

    All planned executions must already have a final outcome and status.
    The outcome also accounts for failures or cancellation of the cycle
    itself, including termination before any execution was planned.
    `message` says why the cycle failed when no execution's error does.
    """

    run_id: protocol.RunId
    outcome: RunEnding
    message: str | None = None


Message = (
    RuntimeReport
    | Scheduled
    | Planned
    | Started
    | Completed
    | ConsoleCleared
    | Produced
    | Unbound
    | Displayed
    | Done
)
