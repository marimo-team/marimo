# Copyright 2026 Marimo. All rights reserved.
# AUTO-GENERATED FILE — DO NOT EDIT.
# Generated from packages/host-protocol.
# Regenerate with `make host-protocol-codegen`.
"""Calls, results, and handlers for each host operation."""

from __future__ import annotations

from dataclasses import dataclass
from typing import (
    TYPE_CHECKING,
    ClassVar,
    Generic,
    Literal,
    Protocol,
    TypeAlias,
    TypeVar,
    assert_never,
    final,
)

import msgspec

from marimo._core import protocol, result

if TYPE_CHECKING:
    from collections.abc import Mapping
    from types import UnionType

# What a host passes each handler besides the call, such as who sent it.
_ContextT_contra = TypeVar("_ContextT_contra", contravariant=True)

CommonProblem: TypeAlias = (
    protocol.InvalidRequestProblem
    | protocol.ForbiddenProblem
    | protocol.NotFoundProblem
    | protocol.InternalProblem
)
MutationProblem: TypeAlias = (
    CommonProblem
    | protocol.ConflictProblem
    | protocol.UnsupportedOperationProblem
)

_CallT = TypeVar("_CallT")
_ResultT = TypeVar("_ResultT")


@dataclass(frozen=True)
class Responses(Generic[_CallT, _ResultT]):
    """Success and error response types for a host operation."""

    success: Mapping[int, type[msgspec.Struct] | None]
    problems: type[msgspec.Struct] | UnionType


class Host:
    class Create:
        """Create a notebook."""

        ID: ClassVar[str] = "notebook.create"
        METHOD: ClassVar[str] = "POST"
        PATH: ClassVar[str] = "/notebooks"

        class Headers(msgspec.Struct, frozen=True):
            idempotency_key: str = msgspec.field(name="idempotency-key")

        class Call(
            msgspec.Struct,
            frozen=True,
            tag_field="operation",
            tag="notebook.create",
        ):
            headers: Host.Create.Headers
            body: protocol.CreateNotebookRequest

        Problem: TypeAlias = MutationProblem
        Result: TypeAlias = result.Result[protocol.Notebook, Problem]
        RESPONSES: ClassVar[Responses[Call, Result]] = Responses(
            {201: protocol.Notebook}, Problem
        )

    class Handlers(Protocol[_ContextT_contra]):
        async def create(
            self, call: Host.Create.Call, context: _ContextT_contra, /
        ) -> Host.Create.Result:
            """Create a notebook."""
            ...


class Notebook:
    class Delete:
        """Delete a notebook."""

        ID: ClassVar[str] = "notebook.delete"
        METHOD: ClassVar[str] = "DELETE"
        PATH: ClassVar[str] = "/notebooks/{notebook_id}"

        class Params(msgspec.Struct, frozen=True):
            notebook_id: protocol.NotebookId

        class Headers(msgspec.Struct, frozen=True):
            idempotency_key: str = msgspec.field(name="idempotency-key")

        class Call(
            msgspec.Struct,
            frozen=True,
            tag_field="operation",
            tag="notebook.delete",
        ):
            params: Notebook.Delete.Params
            headers: Notebook.Delete.Headers

        Problem: TypeAlias = MutationProblem
        Result: TypeAlias = result.Result[None, Problem]
        RESPONSES: ClassVar[Responses[Call, Result]] = Responses(
            {204: None}, Problem
        )

    class Edit:
        """Change parts of the document."""

        ID: ClassVar[str] = "notebook.edit"
        METHOD: ClassVar[str] = "POST"
        PATH: ClassVar[str] = "/notebooks/{notebook_id}/edits"

        class Params(msgspec.Struct, frozen=True):
            notebook_id: protocol.NotebookId

        class Headers(msgspec.Struct, frozen=True):
            idempotency_key: str = msgspec.field(name="idempotency-key")

        class Call(
            msgspec.Struct,
            frozen=True,
            tag_field="operation",
            tag="notebook.edit",
        ):
            params: Notebook.Edit.Params
            headers: Notebook.Edit.Headers
            body: protocol.EditRequest

        Problem: TypeAlias = (
            MutationProblem | protocol.PreconditionFailedProblem
        )
        Result: TypeAlias = result.Result[protocol.EditResponse, Problem]
        RESPONSES: ClassVar[Responses[Call, Result]] = Responses(
            {200: protocol.EditResponse}, Problem
        )

    class Open:
        """Show a notebook in the host's own interface."""

        ID: ClassVar[str] = "notebook.open"
        METHOD: ClassVar[str] = "POST"
        PATH: ClassVar[str] = "/notebooks/{notebook_id}/open"

        class Params(msgspec.Struct, frozen=True):
            notebook_id: protocol.NotebookId

        class Headers(msgspec.Struct, frozen=True):
            idempotency_key: str = msgspec.field(name="idempotency-key")

        class Call(
            msgspec.Struct,
            frozen=True,
            tag_field="operation",
            tag="notebook.open",
        ):
            params: Notebook.Open.Params
            headers: Notebook.Open.Headers

        Problem: TypeAlias = MutationProblem
        Result: TypeAlias = result.Result[
            protocol.OpenNotebookResponse, Problem
        ]
        RESPONSES: ClassVar[Responses[Call, Result]] = Responses(
            {200: protocol.OpenNotebookResponse}, Problem
        )

    class Reply:
        """Answer an execution's pending input."""

        ID: ClassVar[str] = "input.reply"
        METHOD: ClassVar[str] = "POST"
        PATH: ClassVar[str] = (
            "/notebooks/{notebook_id}/runtime/inputs/{input_id}/reply"
        )

        class Params(msgspec.Struct, frozen=True):
            notebook_id: protocol.NotebookId
            input_id: protocol.ItemId

        class Headers(msgspec.Struct, frozen=True):
            idempotency_key: str = msgspec.field(name="idempotency-key")

        class Call(
            msgspec.Struct,
            frozen=True,
            tag_field="operation",
            tag="input.reply",
        ):
            params: Notebook.Reply.Params
            headers: Notebook.Reply.Headers
            body: protocol.InputReplyRequest

        Problem: TypeAlias = MutationProblem
        Result: TypeAlias = result.Result[protocol.Input, Problem]
        RESPONSES: ClassVar[Responses[Call, Result]] = Responses(
            {200: protocol.Input}, Problem
        )

    class Interrupt:
        """Interrupt the notebook's runtime."""

        ID: ClassVar[str] = "runtime.interrupt"
        METHOD: ClassVar[str] = "POST"
        PATH: ClassVar[str] = "/notebooks/{notebook_id}/runtime/interrupt"

        class Params(msgspec.Struct, frozen=True):
            notebook_id: protocol.NotebookId

        class Headers(msgspec.Struct, frozen=True):
            idempotency_key: str = msgspec.field(name="idempotency-key")

        class Call(
            msgspec.Struct,
            frozen=True,
            tag_field="operation",
            tag="runtime.interrupt",
        ):
            params: Notebook.Interrupt.Params
            headers: Notebook.Interrupt.Headers

        Problem: TypeAlias = MutationProblem | protocol.NoRuntimeProblem
        Result: TypeAlias = result.Result[protocol.Runtime, Problem]
        RESPONSES: ClassVar[Responses[Call, Result]] = Responses(
            {202: protocol.Runtime}, Problem
        )

    class Cancel:
        """Cancel a run."""

        ID: ClassVar[str] = "runtime.cancel"
        METHOD: ClassVar[str] = "DELETE"
        PATH: ClassVar[str] = "/notebooks/{notebook_id}/runtime/runs/{run_id}"

        class Params(msgspec.Struct, frozen=True):
            notebook_id: protocol.NotebookId
            run_id: protocol.RunId

        class Headers(msgspec.Struct, frozen=True):
            idempotency_key: str = msgspec.field(name="idempotency-key")

        class Call(
            msgspec.Struct,
            frozen=True,
            tag_field="operation",
            tag="runtime.cancel",
        ):
            params: Notebook.Cancel.Params
            headers: Notebook.Cancel.Headers

        Problem: TypeAlias = MutationProblem
        Result: TypeAlias = result.Result[protocol.Run, Problem]
        RESPONSES: ClassVar[Responses[Call, Result]] = Responses(
            {202: protocol.Run}, Problem
        )

    class Restart:
        """Restart the notebook's kernel."""

        ID: ClassVar[str] = "runtime.restart"
        METHOD: ClassVar[str] = "POST"
        PATH: ClassVar[str] = "/notebooks/{notebook_id}/runtime/restart"

        class Params(msgspec.Struct, frozen=True):
            notebook_id: protocol.NotebookId

        class Headers(msgspec.Struct, frozen=True):
            idempotency_key: str = msgspec.field(name="idempotency-key")

        class Call(
            msgspec.Struct,
            frozen=True,
            tag_field="operation",
            tag="runtime.restart",
        ):
            params: Notebook.Restart.Params
            headers: Notebook.Restart.Headers

        Problem: TypeAlias = MutationProblem | protocol.NoRuntimeProblem
        Result: TypeAlias = result.Result[protocol.Runtime, Problem]
        RESPONSES: ClassVar[Responses[Call, Result]] = Responses(
            {202: protocol.Runtime}, Problem
        )

    class Run:
        """Run notebook cells."""

        ID: ClassVar[str] = "runtime.run"
        METHOD: ClassVar[str] = "POST"
        PATH: ClassVar[str] = "/notebooks/{notebook_id}/runtime/runs"

        class Params(msgspec.Struct, frozen=True):
            notebook_id: protocol.NotebookId

        class Headers(msgspec.Struct, frozen=True):
            idempotency_key: str = msgspec.field(name="idempotency-key")

        class Call(
            msgspec.Struct,
            frozen=True,
            tag_field="operation",
            tag="runtime.run",
        ):
            params: Notebook.Run.Params
            headers: Notebook.Run.Headers
            body: protocol.RunRequest

        Problem: TypeAlias = (
            MutationProblem
            | protocol.NoRuntimeProblem
            | protocol.PreconditionFailedProblem
        )
        Result: TypeAlias = result.Result[protocol.Run, Problem]
        RESPONSES: ClassVar[Responses[Call, Result]] = Responses(
            {202: protocol.Run}, Problem
        )

    class Execute:
        """Execute Python with notebook values."""

        ID: ClassVar[str] = "runtime.execute"
        METHOD: ClassVar[str] = "POST"
        PATH: ClassVar[str] = "/notebooks/{notebook_id}/runtime/execute"

        class Params(msgspec.Struct, frozen=True):
            notebook_id: protocol.NotebookId

        class Headers(msgspec.Struct, frozen=True):
            idempotency_key: str = msgspec.field(name="idempotency-key")

        class Call(
            msgspec.Struct,
            frozen=True,
            tag_field="operation",
            tag="runtime.execute",
        ):
            params: Notebook.Execute.Params
            headers: Notebook.Execute.Headers
            body: protocol.ExecuteRequest

        Problem: TypeAlias = MutationProblem | protocol.NoRuntimeProblem
        Result: TypeAlias = result.Result[protocol.Run, Problem]
        RESPONSES: ClassVar[Responses[Call, Result]] = Responses(
            {202: protocol.Run}, Problem
        )

    class Start:
        """Start the notebook's runtime, or find the one it has."""

        ID: ClassVar[str] = "runtime.start"
        METHOD: ClassVar[str] = "PUT"
        PATH: ClassVar[str] = "/notebooks/{notebook_id}/runtime"

        class Params(msgspec.Struct, frozen=True):
            notebook_id: protocol.NotebookId

        class Headers(msgspec.Struct, frozen=True):
            idempotency_key: str = msgspec.field(name="idempotency-key")

        class Call(
            msgspec.Struct,
            frozen=True,
            tag_field="operation",
            tag="runtime.start",
        ):
            params: Notebook.Start.Params
            headers: Notebook.Start.Headers
            body: protocol.StartRuntimeRequest

        Problem: TypeAlias = MutationProblem | protocol.DecisionRequiredProblem
        Result: TypeAlias = result.Result[
            tuple[Literal[200, 202], protocol.Runtime], Problem
        ]
        RESPONSES: ClassVar[Responses[Call, Result]] = Responses(
            {200: protocol.Runtime, 202: protocol.Runtime}, Problem
        )

    class Stop:
        """Stop the notebook's runtime."""

        ID: ClassVar[str] = "runtime.stop"
        METHOD: ClassVar[str] = "DELETE"
        PATH: ClassVar[str] = "/notebooks/{notebook_id}/runtime"

        class Params(msgspec.Struct, frozen=True):
            notebook_id: protocol.NotebookId

        class Headers(msgspec.Struct, frozen=True):
            idempotency_key: str = msgspec.field(name="idempotency-key")

        class Call(
            msgspec.Struct,
            frozen=True,
            tag_field="operation",
            tag="runtime.stop",
        ):
            params: Notebook.Stop.Params
            headers: Notebook.Stop.Headers

        Problem: TypeAlias = MutationProblem | protocol.NoRuntimeProblem
        Result: TypeAlias = result.Result[protocol.Runtime, Problem]
        RESPONSES: ClassVar[Responses[Call, Result]] = Responses(
            {202: protocol.Runtime}, Problem
        )

    class Save:
        """Write the document to the host's store."""

        ID: ClassVar[str] = "notebook.save"
        METHOD: ClassVar[str] = "POST"
        PATH: ClassVar[str] = "/notebooks/{notebook_id}/save"

        class Params(msgspec.Struct, frozen=True):
            notebook_id: protocol.NotebookId

        class Headers(msgspec.Struct, frozen=True):
            idempotency_key: str = msgspec.field(name="idempotency-key")
            if_match: str | None = msgspec.field(name="if-match", default=None)

        class Call(
            msgspec.Struct,
            frozen=True,
            tag_field="operation",
            tag="notebook.save",
        ):
            params: Notebook.Save.Params
            headers: Notebook.Save.Headers
            body: protocol.SaveRequest

        Problem: TypeAlias = (
            MutationProblem
            | protocol.PreconditionFailedProblem
            | protocol.DecisionRequiredProblem
        )
        Result: TypeAlias = result.Result[protocol.EditResponse, Problem]
        RESPONSES: ClassVar[Responses[Call, Result]] = Responses(
            {200: protocol.EditResponse}, Problem
        )

    class Update:
        """Rename or move a notebook."""

        ID: ClassVar[str] = "notebook.update"
        METHOD: ClassVar[str] = "PATCH"
        PATH: ClassVar[str] = "/notebooks/{notebook_id}"

        class Params(msgspec.Struct, frozen=True):
            notebook_id: protocol.NotebookId

        class Headers(msgspec.Struct, frozen=True):
            idempotency_key: str = msgspec.field(name="idempotency-key")

        class Call(
            msgspec.Struct,
            frozen=True,
            tag_field="operation",
            tag="notebook.update",
        ):
            params: Notebook.Update.Params
            headers: Notebook.Update.Headers
            body: protocol.UpdateNotebookRequest

        Problem: TypeAlias = MutationProblem
        Result: TypeAlias = result.Result[protocol.Notebook, Problem]
        RESPONSES: ClassVar[Responses[Call, Result]] = Responses(
            {200: protocol.Notebook}, Problem
        )

    class Emit:
        """Publish a custom event."""

        ID: ClassVar[str] = "notebook.emit"
        METHOD: ClassVar[str] = "POST"
        PATH: ClassVar[str] = "/notebooks/{notebook_id}/emit"

        class Params(msgspec.Struct, frozen=True):
            notebook_id: protocol.NotebookId

        class Headers(msgspec.Struct, frozen=True):
            idempotency_key: str = msgspec.field(name="idempotency-key")

        class Call(
            msgspec.Struct,
            frozen=True,
            tag_field="operation",
            tag="notebook.emit",
        ):
            params: Notebook.Emit.Params
            headers: Notebook.Emit.Headers
            body: protocol.EmitRequest

        Problem: TypeAlias = MutationProblem
        Result: TypeAlias = result.Result[None, Problem]
        RESPONSES: ClassVar[Responses[Call, Result]] = Responses(
            {204: None}, Problem
        )

    class Handlers(Protocol[_ContextT_contra]):
        async def delete(
            self, call: Notebook.Delete.Call, context: _ContextT_contra, /
        ) -> Notebook.Delete.Result:
            """Delete a notebook."""
            ...

        async def edit(
            self, call: Notebook.Edit.Call, context: _ContextT_contra, /
        ) -> Notebook.Edit.Result:
            """Change parts of the document."""
            ...

        async def open(
            self, call: Notebook.Open.Call, context: _ContextT_contra, /
        ) -> Notebook.Open.Result:
            """Show a notebook in the host's own interface."""
            ...

        async def reply(
            self, call: Notebook.Reply.Call, context: _ContextT_contra, /
        ) -> Notebook.Reply.Result:
            """Answer an execution's pending input."""
            ...

        async def interrupt(
            self, call: Notebook.Interrupt.Call, context: _ContextT_contra, /
        ) -> Notebook.Interrupt.Result:
            """Interrupt the notebook's runtime."""
            ...

        async def cancel(
            self, call: Notebook.Cancel.Call, context: _ContextT_contra, /
        ) -> Notebook.Cancel.Result:
            """Cancel a run."""
            ...

        async def restart(
            self, call: Notebook.Restart.Call, context: _ContextT_contra, /
        ) -> Notebook.Restart.Result:
            """Restart the notebook's kernel."""
            ...

        async def run(
            self, call: Notebook.Run.Call, context: _ContextT_contra, /
        ) -> Notebook.Run.Result:
            """Run notebook cells."""
            ...

        async def execute(
            self, call: Notebook.Execute.Call, context: _ContextT_contra, /
        ) -> Notebook.Execute.Result:
            """Execute Python with notebook values."""
            ...

        async def start(
            self, call: Notebook.Start.Call, context: _ContextT_contra, /
        ) -> Notebook.Start.Result:
            """Start the notebook's runtime, or find the one it has."""
            ...

        async def stop(
            self, call: Notebook.Stop.Call, context: _ContextT_contra, /
        ) -> Notebook.Stop.Result:
            """Stop the notebook's runtime."""
            ...

        async def save(
            self, call: Notebook.Save.Call, context: _ContextT_contra, /
        ) -> Notebook.Save.Result:
            """Write the document to the host's store."""
            ...

        async def update(
            self, call: Notebook.Update.Call, context: _ContextT_contra, /
        ) -> Notebook.Update.Result:
            """Rename or move a notebook."""
            ...

        async def emit(
            self, call: Notebook.Emit.Call, context: _ContextT_contra, /
        ) -> Notebook.Emit.Result:
            """Publish a custom event."""
            ...


Operation: TypeAlias = (
    type[Host.Create]
    | type[Notebook.Delete]
    | type[Notebook.Edit]
    | type[Notebook.Open]
    | type[Notebook.Reply]
    | type[Notebook.Interrupt]
    | type[Notebook.Cancel]
    | type[Notebook.Restart]
    | type[Notebook.Run]
    | type[Notebook.Execute]
    | type[Notebook.Start]
    | type[Notebook.Stop]
    | type[Notebook.Save]
    | type[Notebook.Update]
    | type[Notebook.Emit]
)

OPERATIONS: tuple[Operation, ...] = (
    Host.Create,
    Notebook.Delete,
    Notebook.Edit,
    Notebook.Open,
    Notebook.Reply,
    Notebook.Interrupt,
    Notebook.Cancel,
    Notebook.Restart,
    Notebook.Run,
    Notebook.Execute,
    Notebook.Start,
    Notebook.Stop,
    Notebook.Save,
    Notebook.Update,
    Notebook.Emit,
)

Call: TypeAlias = (
    Host.Create.Call
    | Notebook.Delete.Call
    | Notebook.Edit.Call
    | Notebook.Open.Call
    | Notebook.Reply.Call
    | Notebook.Interrupt.Call
    | Notebook.Cancel.Call
    | Notebook.Restart.Call
    | Notebook.Run.Call
    | Notebook.Execute.Call
    | Notebook.Start.Call
    | Notebook.Stop.Call
    | Notebook.Save.Call
    | Notebook.Update.Call
    | Notebook.Emit.Call
)

Result: TypeAlias = result.Result[
    tuple[int, msgspec.Struct | None], protocol.Problem
]

_T = TypeVar("_T")
_E = TypeVar("_E")


def answered(
    status: int, outcome: result.Result[_T, _E]
) -> result.Result[tuple[int, _T], _E]:
    if outcome.ok:
        return result.Ok((status, outcome.value))
    return outcome


@final
class Api(Generic[_ContextT_contra]):
    """Serves each call with its group's handler."""

    def __init__(
        self,
        *,
        host: Host.Handlers[_ContextT_contra],
        notebook: Notebook.Handlers[_ContextT_contra],
    ) -> None:
        self._host = host
        self._notebook = notebook

    async def handle(self, call: Call, context: _ContextT_contra) -> Result:
        match call:
            case Host.Create.Call():
                return answered(201, await self._host.create(call, context))
            case Notebook.Delete.Call():
                return answered(
                    204, await self._notebook.delete(call, context)
                )
            case Notebook.Edit.Call():
                return answered(200, await self._notebook.edit(call, context))
            case Notebook.Open.Call():
                return answered(200, await self._notebook.open(call, context))
            case Notebook.Reply.Call():
                return answered(200, await self._notebook.reply(call, context))
            case Notebook.Interrupt.Call():
                return answered(
                    202, await self._notebook.interrupt(call, context)
                )
            case Notebook.Cancel.Call():
                return answered(
                    202, await self._notebook.cancel(call, context)
                )
            case Notebook.Restart.Call():
                return answered(
                    202, await self._notebook.restart(call, context)
                )
            case Notebook.Run.Call():
                return answered(202, await self._notebook.run(call, context))
            case Notebook.Execute.Call():
                return answered(
                    202, await self._notebook.execute(call, context)
                )
            case Notebook.Start.Call():
                return await self._notebook.start(call, context)
            case Notebook.Stop.Call():
                return answered(202, await self._notebook.stop(call, context))
            case Notebook.Save.Call():
                return answered(200, await self._notebook.save(call, context))
            case Notebook.Update.Call():
                return answered(
                    200, await self._notebook.update(call, context)
                )
            case Notebook.Emit.Call():
                return answered(204, await self._notebook.emit(call, context))
        assert_never(call)
